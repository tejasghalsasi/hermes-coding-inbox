"""Codex CLI reader: rollout transcripts under ~/.codex/sessions.

Transcripts may be plain ``rollout-*.jsonl`` or zstd-compressed
``rollout-*.jsonl.zst``. A .zst file is read with the optional ``zstandard``
module when installed, otherwise with the ``zstd`` command line tool.
"""

from __future__ import annotations

from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
from typing import Iterator

from ..models import (
    ACTIVE_WINDOW_SECONDS,
    HARNESS_CODEX,
    SessionRecord,
    STATE_ACTIVE,
    STATE_ENDED,
    STATE_IDLE,
    STATE_UNKNOWN,
    STATE_WAITING,
    humanize_age,
    iso_from_value,
    parse_iso,
    preview_text,
    title_from,
)

ENV_ROOT = "HERMES_CODING_INBOX_CODEX_DIR"
MAX_FILES = 300

_UUID_RE = re.compile(r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})")
_TOKEN_KEYS = {
    "input_tokens": "input",
    "cached_input_tokens": "cache_read",
    "output_tokens": "output",
    "reasoning_output_tokens": "reasoning",
    "total_tokens": "total",
}


def default_root() -> Path:
    override = os.environ.get(ENV_ROOT)
    if override:
        return Path(override).expanduser()
    return Path.home() / ".codex" / "sessions"


def _iter_lines(path: Path) -> Iterator[str]:
    """Yield transcript lines from a plain or zstd-compressed rollout file."""
    if path.name.endswith(".zst"):
        try:
            import zstandard  # type: ignore
        except ImportError:
            zstandard = None
        if zstandard is not None:
            with open(path, "rb") as raw:
                with zstandard.ZstdDecompressor().stream_reader(raw) as reader:
                    text = io.TextIOWrapper(reader, encoding="utf-8", errors="replace")
                    try:
                        for line in text:
                            yield line
                    finally:
                        text.detach()
            return
        proc = subprocess.run(
            ["zstd", "-dc", str(path)],
            capture_output=True,
            text=True,
            errors="replace",
        )
        if proc.returncode != 0:
            raise OSError("zstd decompression failed")
        for line in proc.stdout.splitlines():
            yield line
        return
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            yield line


def _session_files(root: Path) -> list[Path]:
    files: list[Path] = []
    files.extend(root.rglob("rollout-*.jsonl"))
    files.extend(root.rglob("rollout-*.jsonl.zst"))
    unique = sorted(set(files), key=lambda p: p.stat().st_mtime, reverse=True)
    return unique[:MAX_FILES]


def _id_from_filename(path: Path) -> str:
    match = _UUID_RE.search(path.name)
    if match:
        return match.group(1)
    name = path.name
    for suffix in (".jsonl.zst", ".jsonl"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
            break
    return name or "unknown"


def _message_text(payload: dict) -> str:
    content = payload.get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    pieces: list[str] = []
    for item in content:
        if not isinstance(item, dict):
            continue
        if item.get("type") in ("output_text", "input_text", "text"):
            text = item.get("text")
            if isinstance(text, str) and text.strip():
                pieces.append(text)
    return "\n".join(pieces)


def _extract_tokens(payload: dict) -> dict[str, int] | None:
    candidates: list[dict] = []
    info = payload.get("info")
    if isinstance(info, dict) and isinstance(info.get("total_token_usage"), dict):
        candidates.append(info["total_token_usage"])
    for key in ("total_token_usage", "usage", "token_usage"):
        value = payload.get(key)
        if isinstance(value, dict):
            candidates.append(value)
    for raw in candidates:
        tokens: dict[str, int] = {}
        for source_key, target_key in _TOKEN_KEYS.items():
            value = raw.get(source_key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                tokens[target_key] = int(value)
        if tokens:
            return tokens
    return None


def _read_file(path: Path, now: datetime) -> SessionRecord | None:
    meta: dict = {}
    last_activity: str | None = None
    boundary: str | None = None
    pending_calls: dict[str, bool] = {}
    last_assistant: str | None = None
    first_user: str | None = None
    tokens: dict[str, int] | None = None
    parsed = 0

    for line in _iter_lines(path):
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict):
            continue
        parsed += 1

        stamp = iso_from_value(record.get("timestamp"))
        if stamp:
            last_activity = stamp

        record_type = record.get("type")
        payload = record.get("payload")
        if not isinstance(payload, dict):
            payload = {}

        if record_type == "session_meta":
            if not meta:
                meta = payload
        elif record_type == "event_msg":
            event_type = payload.get("type")
            if event_type in ("task_started", "task_complete"):
                boundary = str(event_type)
                if event_type == "task_complete":
                    pending_calls.clear()
            elif event_type == "token_count":
                found = _extract_tokens(payload)
                if found:
                    tokens = found
            elif event_type == "agent_message":
                text = payload.get("message")
                if isinstance(text, str) and text.strip():
                    last_assistant = preview_text(text, 600)
        elif record_type == "token_usage_record":
            found = _extract_tokens(payload) or _extract_tokens(record)
            if found:
                tokens = found
        elif record_type == "response_item":
            item_type = payload.get("type")
            if item_type in ("function_call", "custom_tool_call"):
                call_id = payload.get("call_id") or payload.get("id") or f"call-{parsed}"
                pending_calls[str(call_id)] = True
            elif item_type in ("function_call_output", "custom_tool_call_output"):
                call_id = payload.get("call_id") or payload.get("id")
                if call_id is not None:
                    pending_calls.pop(str(call_id), None)
                elif pending_calls:
                    pending_calls.pop(next(iter(pending_calls)))
            elif item_type == "message":
                role = payload.get("role")
                text = _message_text(payload)
                if text:
                    if role == "assistant":
                        last_assistant = preview_text(text, 600)
                    elif role == "user" and first_user is None:
                        first_user = preview_text(text, 200)

    if parsed == 0:
        return None

    if last_activity is None:
        try:
            last_activity = iso_from_value(path.stat().st_mtime)
        except OSError:
            last_activity = None

    session_id = str(meta.get("session_id") or meta.get("id") or _id_from_filename(path))
    cwd = meta.get("cwd") if isinstance(meta.get("cwd"), str) else None
    title = preview_text(first_user, 80) or title_from(None, cwd, "Untitled session")

    dt = parse_iso(last_activity)
    age = max(0.0, (now - dt).total_seconds()) if dt else None

    if dt is None:
        state, basis = STATE_UNKNOWN, "no timestamp in transcript"
    elif boundary == "task_complete" and not pending_calls:
        state, basis = STATE_ENDED, "last event: task_complete"
    elif pending_calls and age is not None and age <= ACTIVE_WINDOW_SECONDS:
        state, basis = STATE_WAITING, "tool call without a matching output"
    elif age is not None and age <= ACTIVE_WINDOW_SECONDS:
        state, basis = STATE_ACTIVE, f"last activity {int(age)}s ago"
    elif pending_calls:
        state, basis = STATE_IDLE, f"unmatched tool call, no activity for {humanize_age(age)}"
    else:
        state, basis = STATE_IDLE, f"no activity for {humanize_age(age)}"

    return SessionRecord(
        id=session_id,
        harness=HARNESS_CODEX,
        cwd=cwd,
        title=title,
        state=state,
        state_basis=basis,
        last_activity=last_activity,
        last_message=last_assistant,
        cost=None,
        tokens=tokens,
        resume_cmd=f"codex resume {shlex.quote(session_id)}",
        source=str(path),
    )


def list_sessions(
    root: str | os.PathLike[str] | None = None,
    now: datetime | None = None,
    skipped: list[str] | None = None,
) -> list[SessionRecord]:
    """List Codex CLI rollout sessions, newest file first.

    A transcript that cannot be read or has no parseable records is recorded
    in ``skipped`` (when given) instead of disappearing silently.
    """
    base = Path(root).expanduser() if root else default_root()
    if not base.is_dir():
        return []
    now = now or datetime.now(timezone.utc)
    records: list[SessionRecord] = []
    for path in _session_files(base):
        try:
            record = _read_file(path, now)
        except (OSError, subprocess.SubprocessError):
            if skipped is not None:
                skipped.append(f"codex: skipped unreadable transcript {path.name}")
            continue
        if record is not None:
            records.append(record)
        elif skipped is not None:
            skipped.append(f"codex: skipped unreadable transcript {path.name}")
    return records
