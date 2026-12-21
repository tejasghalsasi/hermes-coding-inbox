"""Codex CLI adapter for the Track A external CLI worker lane.

Flag reference: the bundled codex skill in hermes-agent documents
`codex exec --sandbox workspace-write <prompt>` as the headless build mode.
`--json` is the documented machine-readable event stream. No codex binary is
installed on the development machine, so the event shapes below are parsed
tolerantly (newer `type`/`item` events, older `msg` events, plain text
fallback) and tested against synthetic output only.
"""

from __future__ import annotations

import json
from typing import Any, Mapping

from . import base
from .base import HARNESS_CODEX

CONFIG: dict[str, Any] = {
    "harness": HARNESS_CODEX,
    "binary": "codex",
    "display_name": "Codex CLI",
    "version_args": ("--version",),
    "run_args": ("exec",),
    "permission_args": ("--sandbox", "workspace-write"),
    "output_args": ("--json",),
    "model_flag": "-m",
    "resume_template": "codex resume {session_id}",
    "auth_paths": ("~/.codex/auth.json",),
    "auth_env_vars": ("OPENAI_API_KEY",),
    "platforms": ("linux", "macos"),
    "docs": "codex exec --sandbox workspace-write",
}


def _auth_state() -> tuple[bool | None, str]:
    return base.auth_hint(CONFIG["auth_paths"], CONFIG["auth_env_vars"], "Codex CLI")


def detect(binary: str | None = None) -> base.Detection:
    """Resolve the codex binary, its version and its login state presence."""
    return base.build_detection(CONFIG["harness"], CONFIG, _auth_state(), binary)


def build_argv(prompt: str, workspace: str, options: Mapping[str, Any] | None = None) -> list[str]:
    """Build the non-interactive argv for one card run."""
    prompt = base.validate_prompt(prompt)
    base.validate_workspace(workspace)
    opts = base.normalize_options(options)
    argv = [CONFIG["binary"], *CONFIG["run_args"], *CONFIG["permission_args"]]
    if opts["structured_output"]:
        argv.extend(CONFIG["output_args"])
    if opts["model"]:
        argv.extend([CONFIG["model_flag"], opts["model"]])
    argv.extend(opts["extra_args"])
    argv.append(prompt)
    return argv


def _tokens_from_usage(usage: Mapping[str, Any]) -> dict[str, int] | None:
    mapping = {
        "input": usage.get("input_tokens"),
        "output": usage.get("output_tokens"),
        "cache_read": usage.get("cached_input_tokens"),
        "reasoning": usage.get("reasoning_output_tokens"),
    }
    tokens: dict[str, int] = {}
    for key, value in mapping.items():
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
            tokens[key] = int(value)
    return tokens or None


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
    messages: list[str] = []
    error_texts: list[str] = []
    for event in events:
        etype = event.get("type")
        if etype == "thread.started":
            session_id = event.get("thread_id")
            if isinstance(session_id, str) and session_id:
                result.session_id = session_id
        elif etype == "item.completed":
            item = event.get("item")
            if isinstance(item, dict):
                item_type = item.get("type")
                if item_type == "agent_message" and isinstance(item.get("text"), str):
                    if item["text"].strip():
                        messages.append(item["text"])
                elif item_type == "error" and isinstance(item.get("message"), str):
                    error_texts.append(item["message"])
        elif etype == "turn.completed":
            usage = event.get("usage")
            if isinstance(usage, dict):
                result.tokens = _tokens_from_usage(usage)
        elif etype == "error":
            message = event.get("message")
            if isinstance(message, str) and message.strip():
                error_texts.append(message)
        elif etype == "turn.failed":
            err = event.get("error")
            if isinstance(err, dict) and isinstance(err.get("message"), str):
                error_texts.append(err["message"])
        msg = event.get("msg")
        if isinstance(msg, dict):
            mtype = msg.get("type")
            if mtype == "agent_message" and isinstance(msg.get("message"), str):
                if msg["message"].strip():
                    messages.append(msg["message"])
            elif mtype == "session_configured":
                session_id = msg.get("session_id")
                if isinstance(session_id, str) and session_id:
                    result.session_id = session_id

    if events:
        summary_text = messages[-1] if messages else ""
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
