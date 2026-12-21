"""Claude Code CLI adapter for the Track A external CLI worker lane.

Flag reference: the bundled claude-code skill in hermes-agent documents
`claude -p --output-format json --permission-mode acceptEdits <prompt>` as
the narrow headless opt-in; `--dangerously-skip-permissions` is never a lane
default. No real Claude Code transcript sample exists on the development
machine, so the result-object parser is written from the documented layout
and tested against synthetic output only.
"""

from __future__ import annotations

import json
import sys
from typing import Any, Mapping

from . import base
from .base import HARNESS_CLAUDE_CODE

CONFIG: dict[str, Any] = {
    "harness": HARNESS_CLAUDE_CODE,
    "binary": "claude",
    "display_name": "Claude Code CLI",
    "version_args": ("--version",),
    "run_args": ("-p",),
    "permission_args": ("--permission-mode", "acceptEdits"),
    "output_args": ("--output-format", "json"),
    "model_flag": "--model",
    "resume_template": "claude --resume {session_id}",
    "auth_paths": ("~/.claude/.credentials.json",),
    "auth_env_vars": ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"),
    "platforms": ("linux", "macos"),
    "docs": "claude -p --output-format json --permission-mode acceptEdits",
}


def _auth_state() -> tuple[bool | None, str]:
    present, hint = base.auth_hint(CONFIG["auth_paths"], CONFIG["auth_env_vars"], "Claude Code")
    if present:
        return True, hint
    if sys.platform == "darwin":
        return None, "macOS stores the Claude Code login in Keychain; this adapter does not check Keychain"
    return False, hint


def detect(binary: str | None = None) -> base.Detection:
    """Resolve the claude binary, its version and its login state presence."""
    return base.build_detection(CONFIG["harness"], CONFIG, _auth_state(), binary)


def build_argv(prompt: str, workspace: str, options: Mapping[str, Any] | None = None) -> list[str]:
    """Build the non-interactive argv for one card run."""
    prompt = base.validate_prompt(prompt)
    base.validate_workspace(workspace)
    opts = base.normalize_options(options)
    argv = [CONFIG["binary"], *CONFIG["run_args"]]
    if opts["structured_output"]:
        argv.extend(CONFIG["output_args"])
    argv.extend(CONFIG["permission_args"])
    if opts["model"]:
        argv.extend([CONFIG["model_flag"], opts["model"]])
    argv.extend(opts["extra_args"])
    argv.append(prompt)
    return argv


def _tokens_from_usage(usage: Mapping[str, Any]) -> dict[str, int] | None:
    mapping = {
        "input": usage.get("input_tokens"),
        "output": usage.get("output_tokens"),
        "cache_read": usage.get("cache_read_input_tokens"),
        "cache_write": usage.get("cache_creation_input_tokens"),
    }
    tokens: dict[str, int] = {}
    for key, value in mapping.items():
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
            tokens[key] = int(value)
    return tokens or None


def _find_result_object(stdout: str) -> dict[str, Any] | None:
    """Find the single result object in stdout or in stream-json lines."""
    text = (stdout or "").strip()
    if not text:
        return None
    try:
        document = json.loads(text)
    except ValueError:
        document = None
    if isinstance(document, dict):
        if document.get("type") == "result" or "result" in document or "session_id" in document:
            return document
        return None
    best: dict[str, Any] | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        if obj.get("type") == "result":
            return obj
        if best is None and ("result" in obj or "session_id" in obj):
            best = obj
    return best


def parse(
    stdout: str,
    stderr: str,
    exit_code: int,
    duration: float,
    workspace: str | None = None,
) -> base.ParsedResult:
    """Extract the final message, session id, usage and error hints."""
    result = base.ParsedResult()
    data = _find_result_object(stdout or "")
    summary_text = ""
    extra_error_text = ""
    if data is not None:
        session_id = data.get("session_id")
        if isinstance(session_id, str) and session_id:
            result.session_id = session_id
        cost = data.get("total_cost_usd")
        if isinstance(cost, (int, float)) and not isinstance(cost, bool):
            result.cost = float(cost)
        usage = data.get("usage")
        if isinstance(usage, dict):
            result.tokens = _tokens_from_usage(usage)
        text = data.get("result")
        if isinstance(text, str):
            if data.get("is_error"):
                extra_error_text = text
            else:
                summary_text = text
    else:
        summary_text = stdout or ""
        warning = "stdout did not contain a JSON result object; treated as plain text"
        result.warnings.append(warning)

    summary, block_reason = base.extract_block_marker(summary_text)
    result.summary = base.cap_text(summary)
    result.block_reason = block_reason

    error_blob = "\n".join(part for part in [(stderr or "").strip(), extra_error_text.strip()] if part)
    if exit_code != 0 and not error_blob:
        error_blob = (stdout or "").strip()
    result.error_kind = base.classify_error(error_blob)
    result.error_detail = base.tail_text(error_blob)
    result.changed_files = base.git_changed_files(workspace)
    return result


def map_exit(code: int, parsed: base.ParsedResult, timed_out: bool, request_review: bool = False) -> base.Terminator:
    """Map the run outcome to exactly one kanban terminator."""
    return base.apply_exit_map(code, parsed, timed_out, request_review)
