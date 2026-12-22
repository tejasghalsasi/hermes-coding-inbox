"""Claude Code CLI reader: transcripts under ~/.claude/projects.

The Claude Code transcript layout is documented but the exact record set
changes between releases, so this reader is best-effort: it looks for the
documented fields, skips anything it does not recognize, and marks status as
inferred with a basis string like every other reader.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shlex
from typing import Any

from ..models import (
    ACTIVE_WINDOW_SECONDS,
    HARNESS_CLAUDE_CODE,
    SessionRecord,
    STATE_ACTIVE,
    STATE_IDLE,
    STATE_UNKNOWN,
    STATE_WAITING,
    humanize_age,
    iso_from_value,
    parse_iso,
    preview_text,
    title_from,
)

ENV_ROOT = "HERMES_CODING_INBOX_CLAUDE_DIR"
MAX_FILES = 300


def default_root() -> Path:
    override = os.environ.get(ENV_ROOT)
    if override:
        return Path(override).expanduser()
    return Path.home() / ".claude" / "projects"


def _session_files(root: Path) -> list[Path]:
    files = [p for p in root.rglob("*.jsonl") if p.is_file()]
    unique = sorted(set(files), key=lambda p: p.stat().st_mtime, reverse=True)
    return unique[:MAX_FILES]


def _usage_totals(usage_by_message: dict[str, dict[str, Any]]) -> dict[str, int] | None:
    totals: dict[str, int] = {}
    mapping = (
        ("input_tokens", "input"),
        ("output_tokens", "output"),
        ("cache_read_input_tokens", "cache_read"),
        ("cache_creation_input_tokens", "cache_write"),
    )
    for usage in usage_by_message.values():
        if not isinstance(usage, dict):
            continue
        for source_key, target_key in mapping:
            value = usage.get(source_key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                totals[target_key] = totals.get(target_key, 0) + int(value)
    return totals or None


def _read_file(path: Path, now: datetime) -> SessionRecord | None:
    session_id: str | None = None
    cwd: str | None = None
    last_activity: str | None = None
    summary_title: str | None = None
    first_user: str | None = None
    last_assistant: str | None = None
    pending_uses: dict[str, bool] = {}
    usage_by_message: dict[str, dict[str, Any]] = {}
    cost_by_message: dict[str, float] = {}
    parsed = 0

    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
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

            if isinstance(record.get("sessionId"), str) and record["sessionId"]:
                session_id = record["sessionId"]
            if isinstance(record.get("cwd"), str) and record["cwd"]:
                cwd = record["cwd"]
            stamp = iso_from_value(record.get("timestamp"))
            if stamp:
                last_activity = stamp

            record_type = record.get("type")
            if record_type == "summary":
                summary = record.get("summary")
                if isinstance(summary, str) and summary.strip():
                    summary_title = preview_text(summary, 80)
                continue

            message = record.get("message")
            if not isinstance(message, dict):
                continue
            role = message.get("role") or record_type
            content = message.get("content")
            pieces: list[str] = []

            if isinstance(content, str):
                pieces.append(content)
            elif isinstance(content, list):
                for item in content:
                    if not isinstance(item, dict):
                        continue
                    item_type = item.get("type")
                    if item_type == "text" and isinstance(item.get("text"), str):
                        pieces.append(item["text"])
                    elif item_type == "tool_use":
                        tool_id = item.get("id") or f"tool-{parsed}"
                        pending_uses[str(tool_id)] = True
                    elif item_type == "tool_result":
                        tool_id = item.get("tool_use_id")
                        if tool_id is not None:
                            pending_uses.pop(str(tool_id), None)

            text = "\n".join(piece for piece in pieces if piece.strip())
            if text:
                if role == "assistant":
                    last_assistant = preview_text(text, 600)
                elif role == "user" and first_user is None:
                    first_user = preview_text(text, 200)

            message_key = str(message.get("id") or record.get("uuid") or f"line-{parsed}")
            usage = message.get("usage")
            if isinstance(usage, dict):
                usage_by_message[message_key] = usage
            cost = record.get("costUSD")
            if isinstance(cost, (int, float)) and not isinstance(cost, bool):
                cost_by_message[message_key] = float(cost)

    if parsed == 0:
        return None

    if last_activity is None:
        try:
            last_activity = iso_from_value(path.stat().st_mtime)
        except OSError:
            last_activity = None

    resolved_id = session_id or path.stem
    cost = sum(cost_by_message.values()) if cost_by_message else None
    title = summary_title or preview_text(first_user, 80) or title_from(None, cwd, "Untitled session")

    dt = parse_iso(last_activity)
    age = max(0.0, (now - dt).total_seconds()) if dt else None
    if dt is None:
        state, basis = STATE_UNKNOWN, "no timestamp in transcript"
    elif pending_uses and age is not None and age <= ACTIVE_WINDOW_SECONDS:
        state, basis = STATE_WAITING, "tool call without a matching result"
    elif age is not None and age <= ACTIVE_WINDOW_SECONDS:
        state, basis = STATE_ACTIVE, f"last activity {int(age)}s ago"
    elif pending_uses:
        state, basis = STATE_IDLE, f"unmatched tool call, no activity for {humanize_age(age)}"
    else:
        state, basis = STATE_IDLE, f"no activity for {humanize_age(age)}"

    return SessionRecord(
        id=resolved_id,
        harness=HARNESS_CLAUDE_CODE,
        cwd=cwd,
        title=title,
        state=state,
        state_basis=basis,
        last_activity=last_activity,
        last_message=last_assistant,
        cost=cost,
        tokens=_usage_totals(usage_by_message),
        resume_cmd=f"claude --resume {shlex.quote(resolved_id)}",
        source=str(path),
    )


def list_sessions(
    root: str | os.PathLike[str] | None = None,
    now: datetime | None = None,
    skipped: list[str] | None = None,
) -> list[SessionRecord]:
    """List Claude Code CLI sessions, newest file first.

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
        except OSError:
            if skipped is not None:
                skipped.append(f"claude-code: skipped unreadable transcript {path.name}")
            continue
        if record is not None:
            records.append(record)
        elif skipped is not None:
            skipped.append(f"claude-code: skipped unreadable transcript {path.name}")
    return records
