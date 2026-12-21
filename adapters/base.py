"""Shared types and helpers for the Track A external CLI worker lane adapters.

Each adapter module (codex.py, claude_code.py, opencode.py) exposes the same
surface:

    CONFIG                     per-CLI table: binary, flags, resume syntax
    detect()                   binary, version, auth presence, usability
    build_argv(prompt, workspace, options=None) -> list[str]
    parse(stdout, stderr, exit_code, duration, workspace=None) -> ParsedResult
    map_exit(code, parsed, timed_out, request_review=False) -> Terminator

detect() never reads a credential value. It checks whether the CLI's own
login state exists (file presence) and whether a known environment variable
name is present in the environment.

Exit codes are classified as 0 vs non-zero only. Classification also reads
stderr and error output for auth and rate-limit patterns, and reads the
KANBAN_BLOCK marker at the end of the final message.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any, Mapping

from hermes_coding_inbox.models import (
    HARNESS_CLAUDE_CODE,
    HARNESS_CODEX,
    HARNESS_OPENCODE,
    preview_text,
    sanitize_text,
)

KANBAN_BLOCK_MARKER = "KANBAN_BLOCK:"

HARNESSES = (HARNESS_CODEX, HARNESS_CLAUDE_CODE, HARNESS_OPENCODE)

TERMINATOR_COMPLETE = "complete"
TERMINATOR_REQUEST_REVIEW = "request_review"
TERMINATOR_BLOCK = "block"

BLOCK_NEEDS_INPUT = "needs_input"
BLOCK_CAPABILITY = "capability"
BLOCK_TRANSIENT = "transient"
BLOCK_KINDS = (BLOCK_NEEDS_INPUT, BLOCK_CAPABILITY, BLOCK_TRANSIENT)

ERROR_AUTH = "auth"
ERROR_RATE_LIMIT = "rate_limit"
ERROR_KINDS = (ERROR_AUTH, ERROR_RATE_LIMIT)

MAX_SUMMARY_CHARS = 6000
MAX_ERROR_CHARS = 600
MAX_CHANGED_FILES = 200

AUTH_PATTERNS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"not logged in",
        r"login required",
        r"please (?:run )?/?login",
        r"no api key",
        r"missing api key",
        r"invalid api key",
        r"api key (?:is )?not set",
        r"api key required",
        r"invalid x-api-key",
        r"unauthori[sz]ed",
        r"authentication (?:failed|error|required)",
        r"credentials? (?:expired|invalid|missing)",
        r"\b401\b",
    )
)

RATE_LIMIT_PATTERNS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"rate limit",
        r"rate_limit",
        r"too many requests",
        r"quota (?:exceeded|exhausted)",
        r"insufficient_quota",
        r"usage limit (?:reached|exceeded)",
        r"overloaded",
        r"\b429\b",
    )
)

_BLOCK_LINE = re.compile(r"(?i)^\s*KANBAN_BLOCK\s*:\s*(.*?)\s*$")


@dataclass
class Detection:
    """Result of probing one CLI for lane usability."""

    harness: str
    binary_name: str
    binary: str | None = None
    found: bool = False
    version: str | None = None
    auth_present: bool | None = None
    auth_hint: str = ""
    platform_note: str = ""
    usable: bool = False
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ParsedResult:
    """What parse() extracted from one CLI run."""

    summary: str = ""
    session_id: str | None = None
    tokens: dict[str, int] | None = None
    cost: float | None = None
    changed_files: list[str] | None = None
    error_kind: str | None = None
    error_detail: str = ""
    block_reason: str | None = None
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Terminator:
    """Exactly one lifecycle terminator to apply for a claim."""

    kind: str
    summary: str = ""
    reason: str = ""
    block_kind: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def cap_text(text: str, limit: int = MAX_SUMMARY_CHARS) -> str:
    """Sanitize untrusted text and cap its length with an ASCII marker."""
    clean = sanitize_text(text).strip()
    if len(clean) <= limit:
        return clean
    return clean[:limit].rstrip() + "\n...[truncated]"


def tail_text(text: str, limit: int = MAX_ERROR_CHARS, max_lines: int = 8) -> str:
    """Sanitize untrusted text and keep a bounded tail for a reason string."""
    clean = sanitize_text(text).strip()
    if not clean:
        return ""
    lines = [line for line in clean.splitlines() if line.strip()]
    tail = "\n".join(lines[-max_lines:])
    if len(tail) > limit:
        tail = tail[-limit:]
    return tail.strip()


def extract_block_marker(text: str) -> tuple[str, str | None]:
    """Split a trailing KANBAN_BLOCK line off a final message.

    The marker is only recognised as the last non-empty line, matching the
    prompt envelope in docs/LANE.md. The marker line is removed from the
    returned summary.
    """
    clean = sanitize_text(text).strip()
    if not clean:
        return "", None
    lines = clean.splitlines()
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines:
        return "", None
    match = _BLOCK_LINE.match(lines[-1])
    if not match:
        return clean, None
    reason = match.group(1).strip() or "no reason given"
    body = "\n".join(lines[:-1]).strip()
    return body, reason


def classify_error(text: str) -> str | None:
    """Classify error output as an auth or rate-limit hint, else None."""
    clean = sanitize_text(text or "")
    if not clean.strip():
        return None
    for pattern in AUTH_PATTERNS:
        if pattern.search(clean):
            return ERROR_AUTH
    for pattern in RATE_LIMIT_PATTERNS:
        if pattern.search(clean):
            return ERROR_RATE_LIMIT
    return None


def iter_json_events(stdout: str) -> list[dict[str, Any]]:
    """Parse stdout as a JSON document, a JSON array, or JSONL events."""
    text = sanitize_text(stdout or "").strip()
    if not text:
        return []
    try:
        document = json.loads(text)
    except ValueError:
        document = None
    if isinstance(document, dict) and "type" in document:
        return [document]
    if isinstance(document, list):
        return [item for item in document if isinstance(item, dict)]
    events: list[dict[str, Any]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            events.append(obj)
    return events


def validate_prompt(prompt: str) -> str:
    """Prompt must be a non-empty string that is not option-like."""
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("prompt must be a non-empty string")
    if prompt.lstrip().startswith("-"):
        raise ValueError("prompt must not start with '-' (it is passed as a positional argv entry)")
    return prompt


def validate_workspace(workspace: str) -> str:
    if not isinstance(workspace, str) or not workspace.strip():
        raise ValueError("workspace must be a non-empty path string")
    return workspace


ALLOWED_OPTION_KEYS = ("model", "extra_args", "structured_output")


def normalize_options(options: Mapping[str, Any] | None) -> dict[str, Any]:
    """Validate and fill defaults for build_argv options."""
    if options is None:
        return {"model": None, "extra_args": [], "structured_output": True}
    if not isinstance(options, Mapping):
        raise ValueError("options must be a mapping")
    unknown = sorted(set(options) - set(ALLOWED_OPTION_KEYS))
    if unknown:
        raise ValueError("unknown option(s): " + ", ".join(unknown))
    model = options.get("model")
    if model is not None and (not isinstance(model, str) or not model.strip()):
        raise ValueError("options['model'] must be a non-empty string")
    extra = options.get("extra_args") or []
    if not isinstance(extra, (list, tuple)) or any(not isinstance(item, str) or not item for item in extra):
        raise ValueError("options['extra_args'] must be a list of non-empty strings")
    structured = options.get("structured_output", True)
    if not isinstance(structured, bool):
        raise ValueError("options['structured_output'] must be a bool")
    return {"model": model, "extra_args": list(extra), "structured_output": structured}


def resolve_binary(name: str) -> str | None:
    """Resolve an executable name or path via PATH, else None."""
    if not name:
        return None
    path = shutil.which(name)
    if not path:
        return None
    return os.path.abspath(path)


def run_version(binary: str, args: tuple[str, ...] = ("--version",), timeout: float = 10.0) -> tuple[str | None, str]:
    """Run the CLI's version flag and return (version string or None, note)."""
    try:
        proc = subprocess.run(
            [binary, *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return None, "version check timed out"
    except OSError as exc:
        return None, f"could not run the binary: {exc.__class__.__name__}"
    if proc.returncode != 0:
        return None, f"version check exited with code {proc.returncode}"
    output = (proc.stdout or "").strip() or (proc.stderr or "").strip()
    if not output:
        return None, "version check printed nothing"
    first = preview_text(output.splitlines()[0], 120)
    if not first:
        return None, "version check printed nothing"
    return first, "ok"


def env_var_present(names: tuple[str, ...]) -> str | None:
    """Return the name of the first set environment variable, never its value."""
    for name in names:
        if os.environ.get(name):
            return name
    return None


def auth_hint(paths: tuple[str, ...], env_vars: tuple[str, ...], label: str) -> tuple[bool, str]:
    """Check login state by file presence and env var name only."""
    for raw in paths:
        path = Path(raw).expanduser()
        if path.exists():
            return True, f"{label} login file present at {raw} (presence checked, contents not read)"
    hit = env_var_present(env_vars)
    if hit:
        return True, f"environment variable {hit} is set (name checked, value not read)"
    first = paths[0] if paths else "(no path)"
    return False, "no " + label + " login file at " + first + " and no " + ", ".join(env_vars) + " environment variable"


def platform_name() -> str:
    if sys.platform.startswith("linux"):
        return "linux"
    if sys.platform == "darwin":
        return "macos"
    return sys.platform


def build_detection(harness: str, config: Mapping[str, Any], auth: tuple[bool | None, str], binary: str | None = None) -> Detection:
    """Assemble a Detection from CONFIG plus the adapter's auth probe."""
    name = binary or str(config["binary"])
    resolved = resolve_binary(name)
    plt = platform_name()
    supported = plt in tuple(config.get("platforms", ("linux", "macos")))
    note = f"platform {plt}"
    if not supported:
        note = f"platform {plt} is not supported by this adapter"
    auth_present, hint = auth
    detection = Detection(
        harness=harness,
        binary_name=name,
        binary=resolved,
        found=resolved is not None,
        auth_present=auth_present,
        auth_hint=hint,
        platform_note=note,
    )
    if not resolved:
        detection.detail = f"{name} was not found on PATH"
        return detection
    version, version_note = run_version(resolved, tuple(config.get("version_args", ("--version",))))
    detection.version = version
    if version is None:
        detection.detail = f"{resolved} found but the version check failed: {version_note}"
        return detection
    if auth_present is False:
        detection.detail = f"{resolved} version {version} found, but login state was not detected: {hint}"
        return detection
    if not supported:
        detection.detail = f"{resolved} version {version} found, but {note}"
        return detection
    detection.usable = True
    detection.detail = f"{resolved} version {version} usable; {hint}"
    return detection


def git_changed_files(workspace: str | None, timeout: float = 10.0) -> list[str] | None:
    """List changed and untracked files when workspace is a git repository."""
    if not workspace:
        return None
    root = Path(workspace)
    if not root.is_dir():
        return None
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain", "--untracked-files=all"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    files: list[str] = []
    for raw in proc.stdout.splitlines():
        if len(raw) < 4:
            continue
        path = raw[3:]
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        path = sanitize_text(path.strip().strip('"'))
        if path and path not in files:
            files.append(path)
        if len(files) >= MAX_CHANGED_FILES:
            break
    return files


def apply_exit_map(code: int, parsed: ParsedResult, timed_out: bool, request_review: bool = False) -> Terminator:
    """Default exit-code mapping from docs/LANE.md.

    Returns exactly one Terminator. Exit codes are read as 0 vs non-zero;
    stderr patterns and the parsed block marker refine the classification.
    """
    if timed_out:
        return Terminator(
            kind=TERMINATOR_BLOCK,
            block_kind=BLOCK_TRANSIENT,
            reason="runner timeout: the CLI process group was killed after the deadline",
        )
    if code == 0:
        if parsed.block_reason:
            return Terminator(kind=TERMINATOR_BLOCK, block_kind=BLOCK_NEEDS_INPUT, reason=parsed.block_reason)
        if not parsed.summary.strip():
            reason = "exit 0 but the CLI produced no parseable final message"
            detail = tail_text(parsed.error_detail, 300)
            if detail:
                reason += ": " + detail
            return Terminator(kind=TERMINATOR_BLOCK, block_kind=BLOCK_TRANSIENT, reason=reason)
        if request_review:
            return Terminator(kind=TERMINATOR_REQUEST_REVIEW, summary=parsed.summary)
        return Terminator(kind=TERMINATOR_COMPLETE, summary=parsed.summary)
    detail = tail_text(parsed.error_detail, 400)
    if parsed.error_kind == ERROR_AUTH:
        reason = "authentication required: the CLI is not logged in or its API key was rejected"
        if detail:
            reason += ": " + detail
        return Terminator(kind=TERMINATOR_BLOCK, block_kind=BLOCK_CAPABILITY, reason=reason)
    if parsed.error_kind == ERROR_RATE_LIMIT:
        reason = "rate limited: the CLI reported a rate limit or quota error"
        if detail:
            reason += ": " + detail
        return Terminator(kind=TERMINATOR_BLOCK, block_kind=BLOCK_TRANSIENT, reason=reason)
    reason = f"exit code {code}"
    reason += ": " + detail if detail else ": no stderr output"
    return Terminator(kind=TERMINATOR_BLOCK, block_kind=BLOCK_TRANSIENT, reason=reason)
