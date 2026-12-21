"""OpenCode CLI adapter for the Track A external CLI worker lane.

Flag reference: `opencode run --help` on OpenCode 1.18.31 (checked on the
VPS on 2026-12-21) lists `--format json` (raw JSON events), `-m/--model`,
`-s/--session`, `-c/--continue` and `--auto` (auto-approve permissions,
dangerous, never a lane default). The event names `step_start`,
`step_finish` and `tool_use` are present in that installed binary; the
exact event payload shape is parsed tolerantly and tested against synthetic
output only.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Mapping

from . import base
from .base import HARNESS_OPENCODE

CONFIG: dict[str, Any] = {
    "harness": HARNESS_OPENCODE,
    "binary": "opencode",
    "display_name": "OpenCode CLI",
    "version_args": ("--version",),
    "run_args": ("run",),
    "permission_args": (),
    "output_args": ("--format", "json"),
    "model_flag": "-m",
    "resume_template": "opencode --session {session_id}",
    "auth_paths": ("~/.local/share/opencode/auth.json",),
    "auth_env_vars": ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY"),
    "platforms": ("linux", "macos"),
    "docs": "opencode run --format json",
}


def _auth_paths() -> tuple[str, ...]:
    xdg = os.environ.get("XDG_DATA_HOME")
    if xdg:
        return (str(Path(xdg) / "opencode" / "auth.json"), "~/.local/share/opencode/auth.json")
    return ("~/.local/share/opencode/auth.json",)


def _auth_state() -> tuple[bool | None, str]:
    return base.auth_hint(_auth_paths(), CONFIG["auth_env_vars"], "OpenCode")


def detect(binary: str | None = None) -> base.Detection:
    """Resolve the opencode binary, its version and its login state presence."""
    return base.build_detection(CONFIG["harness"], CONFIG, _auth_state(), binary)


def build_argv(prompt: str, workspace: str, options: Mapping[str, Any] | None = None) -> list[str]:
    """Build the non-interactive argv for one card run."""
    prompt = base.validate_prompt(prompt)
    base.validate_workspace(workspace)
    opts = base.normalize_options(options)
    argv = [CONFIG["binary"], *CONFIG["run_args"]]
    if opts["structured_output"]:
        argv.extend(CONFIG["output_args"])
    if opts["model"]:
        argv.extend([CONFIG["model_flag"], opts["model"]])
    argv.extend(opts["extra_args"])
    argv.append(prompt)
    return argv


def _add_tokens(total: dict[str, int], usage: Mapping[str, Any]) -> None:
    cache = usage.get("cache")
    pairs = [
        ("input", usage.get("input")),
        ("output", usage.get("output")),
        ("reasoning", usage.get("reasoning")),
        ("cache_read", cache.get("read") if isinstance(cache, dict) else None),
        ("cache_write", cache.get("write") if isinstance(cache, dict) else None),
    ]
    for key, value in pairs:
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
            total[key] = total.get(key, 0) + int(value)


def _error_message(event: Mapping[str, Any]) -> str:
    err = event.get("error")
    if isinstance(err, dict):
        data = err.get("data")
        if isinstance(data, dict) and isinstance(data.get("message"), str) and data["message"].strip():
            return data["message"]
        for key in ("message", "name"):
            if isinstance(err.get(key), str) and err[key].strip():
                return err[key]
    if isinstance(err, str) and err.strip():
        return err
    message = event.get("message")
    if isinstance(message, str) and message.strip():
        return message
    return ""


def parse(
    stdout: str,
    stderr: str,
    exit_code: int,
    duration: float,
    workspace: str | None = None,
) -> base.ParsedResult:
    """Extract the final message, session id, usage and error hints."""
    result = base.ParsedResult()
    events = base.iter_json_events(stdout or "")
    tokens_total: dict[str, int] = {}
    cost_total = 0.0
    saw_cost = False
    last_step_text = ""
    current_parts: list[str] = []
    all_text: list[str] = []
    error_texts: list[str] = []
    for event in events:
        etype = event.get("type")
        raw_part = event.get("part")
        part: Mapping[str, Any] = raw_part if isinstance(raw_part, dict) else {}
        session_id = event.get("sessionID") or event.get("session_id")
        if not session_id:
            session_id = part.get("sessionID") or part.get("session_id")
        if isinstance(session_id, str) and session_id and result.session_id is None:
            result.session_id = session_id
        if etype == "step_start":
            current_parts = []
        elif etype == "text":
            text = part.get("text") if isinstance(part.get("text"), str) else event.get("text")
            if isinstance(text, str) and text.strip():
                current_parts.append(text)
                all_text.append(text)
        elif etype == "step_finish":
            if current_parts:
                last_step_text = "\n".join(current_parts)
            usage = part.get("tokens")
            if isinstance(usage, dict):
                _add_tokens(tokens_total, usage)
            cost = part.get("cost")
            if isinstance(cost, (int, float)) and not isinstance(cost, bool):
                cost_total += float(cost)
                saw_cost = True
        elif etype == "error":
            message = _error_message(event)
            if message:
                error_texts.append(message)

    if events:
        if last_step_text:
            summary_text = last_step_text
        elif current_parts:
            summary_text = "\n".join(current_parts)
        elif all_text:
            summary_text = "\n".join(all_text)
        else:
            summary_text = ""
        if tokens_total:
            result.tokens = tokens_total
        if saw_cost:
            result.cost = cost_total
    else:
        summary_text = stdout or ""
        result.warnings.append("stdout was not JSON event output; treated as plain text")

    summary, block_reason = base.extract_block_marker(summary_text)
    result.summary = base.cap_text(summary)
    result.block_reason = block_reason

    error_blob = "\n".join(part for part in [*error_texts, (stderr or "").strip()] if part)
    if exit_code != 0 and not error_blob:
        error_blob = (stdout or "").strip()
    result.error_kind = base.classify_error(error_blob)
    result.error_detail = base.tail_text(error_blob)
    result.changed_files = base.git_changed_files(workspace)
    return result


def map_exit(code: int, parsed: base.ParsedResult, timed_out: bool, request_review: bool = False) -> base.Terminator:
    """Map the run outcome to exactly one kanban terminator."""
    return base.apply_exit_map(code, parsed, timed_out, request_review)
