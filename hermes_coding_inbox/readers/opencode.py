"""OpenCode reader: sqlite store at ~/.local/share/opencode/opencode.db."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shlex
import sqlite3
from typing import Any

from ..models import (
    ACTIVE_WINDOW_SECONDS,
    HARNESS_OPENCODE,
    SessionRecord,
    STATE_ACTIVE,
    STATE_ENDED,
    STATE_IDLE,
    STATE_UNKNOWN,
    epoch_to_iso,
    humanize_age,
    parse_iso,
    preview_text,
    title_from,
)

ENV_DB = "HERMES_CODING_INBOX_OPENCODE_DB"
MAX_SESSIONS = 500


def default_db_path() -> Path:
    override = os.environ.get(ENV_DB)
    if override:
        return Path(override).expanduser()
    return Path.home() / ".local" / "share" / "opencode" / "opencode.db"


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    try:
        rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    except sqlite3.Error:
        return []
    return [str(row[1]) for row in rows]


def _latest_text(conn: sqlite3.Connection, session_id: str, part_columns: list[str]) -> str | None:
    """Return the newest text part for a session, as a plain-text preview."""
    if "data" not in part_columns or "session_id" not in part_columns:
        return None
    order_columns = [c for c in ("time_updated", "time_created") if c in part_columns]
    order = ", ".join(f"{c} DESC" for c in order_columns) or "rowid DESC"
    try:
        rows = conn.execute(
            f"SELECT data FROM part WHERE session_id = ? ORDER BY {order} LIMIT 50",
            (session_id,),
        ).fetchall()
    except sqlite3.Error:
        return None
    for row in rows:
        data = row[0]
        if not isinstance(data, str):
            continue
        try:
            obj = json.loads(data)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        if obj.get("type") == "text" and isinstance(obj.get("text"), str):
            text = preview_text(obj["text"], 600)
            if text:
                return text
    return None


def _infer_state(
    last_activity: str | None,
    archived: Any,
    now: datetime,
) -> tuple[str, str]:
    if archived:
        return STATE_ENDED, "session archived"
    dt = parse_iso(last_activity)
    if dt is None:
        return STATE_UNKNOWN, "no activity timestamp"
    age = max(0.0, (now - dt).total_seconds())
    if age <= ACTIVE_WINDOW_SECONDS:
        return STATE_ACTIVE, f"store updated {int(age)}s ago"
    return STATE_IDLE, f"no update for {humanize_age(age)}"


def _row_to_record(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    db_path: Path,
    part_columns: list[str],
    now: datetime,
) -> SessionRecord | None:
    data = dict(row)
    session_id = data.get("id")
    if not session_id:
        return None
    session_id = str(session_id)

    last_activity = epoch_to_iso(data.get("time_updated")) or epoch_to_iso(data.get("time_created"))
    cwd = data.get("directory") if isinstance(data.get("directory"), str) else None

    tokens: dict[str, int] = {}
    for source_key, target_key in (
        ("tokens_input", "input"),
        ("tokens_output", "output"),
        ("tokens_reasoning", "reasoning"),
        ("tokens_cache_read", "cache_read"),
        ("tokens_cache_write", "cache_write"),
    ):
        value = data.get(source_key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            tokens[target_key] = int(value)

    cost_value = data.get("cost")
    cost = float(cost_value) if isinstance(cost_value, (int, float)) and not isinstance(cost_value, bool) else None

    last_message = _latest_text(conn, session_id, part_columns)
    title = preview_text(data.get("title") or "", 80) or title_from(last_message, cwd, "Untitled session")
    state, basis = _infer_state(last_activity, data.get("time_archived"), now)

    return SessionRecord(
        id=session_id,
        harness=HARNESS_OPENCODE,
        cwd=cwd,
        title=title,
        state=state,
        state_basis=basis,
        last_activity=last_activity,
        last_message=last_message,
        cost=cost,
        tokens=tokens or None,
        resume_cmd=f"opencode --session {shlex.quote(session_id)}",
        source=str(db_path),
    )


def list_sessions(
    root: str | os.PathLike[str] | None = None,
    now: datetime | None = None,
    skipped: list[str] | None = None,
) -> list[SessionRecord]:
    """List top-level OpenCode sessions from the sqlite store, read-only.

    Sub-sessions (rows with a parent_id) are child agent runs; the inbox lists
    the top-level sessions a person can resume. Rows that cannot be converted
    are recorded in ``skipped`` (when given) instead of disappearing silently.
    """
    db_path = Path(root).expanduser() if root else default_db_path()
    if not db_path.is_file():
        return []
    now = now or datetime.now(timezone.utc)

    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        columns = _columns(conn, "session")
        if "id" not in columns:
            if skipped is not None:
                try:
                    conn.execute("select 1 from sqlite_master limit 1").fetchall()
                except sqlite3.Error as exc:
                    skipped.append(f"opencode: could not read the sqlite store ({exc})")
            return []
        wanted = [
            "id",
            "parent_id",
            "directory",
            "title",
            "cost",
            "tokens_input",
            "tokens_output",
            "tokens_reasoning",
            "tokens_cache_read",
            "tokens_cache_write",
            "time_created",
            "time_updated",
            "time_archived",
        ]
        present = [c for c in wanted if c in columns]
        order = "time_updated" if "time_updated" in columns else ("time_created" if "time_created" in columns else "id")
        sql = f"SELECT {', '.join(present)} FROM session"
        if "parent_id" in columns:
            sql += " WHERE parent_id IS NULL"
        sql += f" ORDER BY {order} DESC LIMIT {MAX_SESSIONS}"
        rows = conn.execute(sql).fetchall()
        part_columns = _columns(conn, "part")

        records: list[SessionRecord] = []
        for row in rows:
            record = _row_to_record(conn, row, db_path, part_columns, now)
            if record is not None:
                records.append(record)
            elif skipped is not None:
                skipped.append(f"opencode: skipped unreadable session row {row['id']}")
        return records
    except sqlite3.Error as exc:
        if skipped is not None:
            skipped.append(f"opencode: could not read the sqlite store ({exc})")
        return []
    finally:
        if conn is not None:
            conn.close()
