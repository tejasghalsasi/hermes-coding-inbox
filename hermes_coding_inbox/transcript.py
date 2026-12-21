"""Read one session transcript from a local harness store.

The transcript is untrusted text. Every turn returned here has been through
``sanitize_text`` and is capped, so a surface can render it as plain text.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any

from .models import HARNESS_CLAUDE_CODE, HARNESS_CODEX, HARNESS_OPENCODE, iso_from_value, sanitize_text
from .readers import claude_code, codex, opencode

MAX_TURN_CHARS = 4000
TOOL_CALL_CHARS = 600
TOOL_RESULT_CHARS = 800


def _cap(text: str, limit: int) -> str:
    clean = sanitize_text(text).strip()
    if len(clean) <= limit:
        return clean
    return clean[:limit].rstrip() + "... [truncated]"


def _turn(role: str, text: str, timestamp: str | None, limit: int = MAX_TURN_CHARS) -> dict[str, Any] | None:
    clean = _cap(text, limit)
    if not clean:
        return None
    return {"role": role, "text": clean, "timestamp": timestamp}


def _codex_source(session_id: str, root: Any) -> Path | None:
    base = Path(root).expanduser() if root else codex.default_root()
    if not base.is_dir():
        return None
    candidates = codex._session_files(base)
    for path in candidates:
        if session_id in path.name:
            return path
    for path in candidates:
        try:
            for line in codex._iter_lines(path):
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if isinstance(record, dict) and record.get("type") == "session_meta":
                    payload = record.get("payload")
                    if isinstance(payload, dict):
                        sid = payload.get("session_id") or payload.get("id")
                        if str(sid) == session_id:
                            return path
                    break
        except (OSError, ValueError):
            continue
    return None


def _claude_source(session_id: str, root: Any) -> Path | None:
    base = Path(root).expanduser() if root else claude_code.default_root()
    if not base.is_dir():
        return None
    for path in claude_code._session_files(base):
        if path.stem == session_id or session_id in path.name:
            return path
    for path in claude_code._session_files(base):
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(record, dict) and str(record.get("sessionId") or "") == session_id:
                        return path
                    break
        except OSError:
            continue
    return None


def _codex_turns(path: Path, include_tools: bool) -> list[dict[str, Any]]:
    turns: list[dict[str, Any]] = []
    parsed = 0
    for line in codex._iter_lines(path):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict):
            continue
        parsed += 1
        if record.get("type") != "response_item":
            continue
        payload = record.get("payload")
        if not isinstance(payload, dict):
            continue
        stamp = iso_from_value(record.get("timestamp"))
        kind = payload.get("type")
        if kind == "message":
            role = payload.get("role")
            if role not in ("user", "assistant", "system"):
                role = "assistant"
            turn = _turn(str(role), codex._message_text(payload), stamp)
            if turn:
                turns.append(turn)
        elif include_tools and kind in ("function_call", "custom_tool_call"):
            name = str(payload.get("name") or "tool")
            raw_args = payload.get("arguments") or payload.get("input") or ""
            if not isinstance(raw_args, str):
                raw_args = json.dumps(raw_args)
            turn = _turn("tool", f"call {name}: {raw_args}", stamp, TOOL_CALL_CHARS)
            if turn:
                turns.append(turn)
        elif include_tools and kind in ("function_call_output", "custom_tool_call_output"):
            output = payload.get("output")
            if isinstance(output, dict):
                output = json.dumps(output)
            if isinstance(output, str):
                turn = _turn("tool", f"result: {output}", stamp, TOOL_RESULT_CHARS)
                if turn:
                    turns.append(turn)
    if parsed == 0:
        raise ValueError("transcript has no parseable records")
    return turns


def _claude_turns(path: Path, include_tools: bool) -> list[dict[str, Any]]:
    turns: list[dict[str, Any]] = []
    parsed = 0
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if not isinstance(record, dict):
                continue
            parsed += 1
            message = record.get("message")
            if not isinstance(message, dict):
                continue
            stamp = iso_from_value(record.get("timestamp"))
            role = message.get("role") or record.get("type")
            if role not in ("user", "assistant", "system"):
                role = "assistant"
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
                    elif include_tools and item_type == "tool_use":
                        name = str(item.get("name") or "tool")
                        raw_input = json.dumps(item.get("input") or {})
                        turn = _turn("tool", f"call {name}: {raw_input}", stamp, TOOL_CALL_CHARS)
                        if turn:
                            turns.append(turn)
                    elif include_tools and item_type == "tool_result":
                        result = item.get("content")
                        if isinstance(result, list):
                            parts = [p.get("text") for p in result if isinstance(p, dict) and isinstance(p.get("text"), str)]
                            result = "\n".join(parts)
                        if isinstance(result, str):
                            turn = _turn("tool", f"result: {result}", stamp, TOOL_RESULT_CHARS)
                            if turn:
                                turns.append(turn)
            text = "\n".join(piece for piece in pieces if piece.strip())
            if text:
                turn = _turn(str(role), text, stamp)
                if turn:
                    turns.append(turn)
    if parsed == 0:
        raise ValueError("transcript has no parseable records")
    return turns


def _opencode_turns(db_path: Path, session_id: str, include_tools: bool) -> list[dict[str, Any]] | None:
    """Return turns for an OpenCode session, or None when the store has no such row."""
    if not db_path.is_file():
        return None
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        session_cols = opencode._columns(conn, "session")
        if "id" not in session_cols:
            return None
        exists = conn.execute("SELECT id FROM session WHERE id = ?", (session_id,)).fetchone()
        if exists is None:
            return None
        message_cols = opencode._columns(conn, "message")
        if "session_id" not in message_cols or "data" not in message_cols:
            return []
        select = ["data"]
        if "time_created" in message_cols:
            select.append("time_created")
        if "id" in message_cols:
            select.append("id")
        order = "time_created" if "time_created" in message_cols else "rowid"
        rows = conn.execute(
            f"SELECT {', '.join(select)} FROM message WHERE session_id = ? ORDER BY {order}",
            (session_id,),
        ).fetchall()
        part_cols = opencode._columns(conn, "part")
        turns: list[dict[str, Any]] = []
        for row in rows:
            data = dict(row)
            try:
                meta = json.loads(data.get("data") or "{}")
            except ValueError:
                meta = {}
            if not isinstance(meta, dict):
                meta = {}
            role = meta.get("role") if meta.get("role") in ("user", "assistant", "system") else "assistant"
            stamp = iso_from_value(data.get("time_created"))
            message_id = data.get("id")
            texts: list[str] = []
            if message_id and "message_id" in part_cols and "data" in part_cols:
                part_order = "time_created" if "time_created" in part_cols else "rowid"
                for part in conn.execute(
                    f"SELECT data FROM part WHERE message_id = ? ORDER BY {part_order}",
                    (message_id,),
                ).fetchall():
                    try:
                        obj = json.loads(part["data"] or "{}")
                    except ValueError:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    if obj.get("type") == "text" and isinstance(obj.get("text"), str):
                        texts.append(obj["text"])
                    elif include_tools and obj.get("type") == "tool":
                        tool_name = str(obj.get("tool") or "tool")
                        turn = _turn("tool", f"call {tool_name}", stamp, TOOL_CALL_CHARS)
                        if turn:
                            turns.append(turn)
            text = "\n".join(piece for piece in texts if piece.strip())
            if text:
                turn = _turn(str(role), text, stamp)
                if turn:
                    turns.append(turn)
        return turns
    except sqlite3.Error:
        return None
    finally:
        if conn is not None:
            conn.close()


def _fit(turns: list[dict[str, Any]], max_turns: int, max_chars: int) -> tuple[list[dict[str, Any]], int, bool]:
    total = len(turns)
    kept = turns[-max_turns:] if total > max_turns else list(turns)
    truncated = len(kept) < total
    while len(kept) > 1 and sum(len(turn["text"]) for turn in kept) > max_chars:
        kept = kept[1:]
        truncated = True
    return kept, total, truncated


class TranscriptUnreadable(Exception):
    """The session exists but its transcript could not be parsed."""


def read_session(
    harness: str,
    session_id: str,
    roots: dict[str, Any] | None = None,
    max_turns: int = 60,
    max_chars: int = 20000,
    include_tools: bool = True,
) -> dict[str, Any] | None:
    """Read a normalized transcript, or None when the session is not in the store."""
    roots = roots or {}
    turns: list[dict[str, Any]] | None = None
    if harness == HARNESS_CODEX:
        path = _codex_source(session_id, roots.get("codex"))
        if path is None:
            return None
        try:
            turns = _codex_turns(path, include_tools)
        except (OSError, ValueError) as exc:
            raise TranscriptUnreadable(str(exc)) from exc
    elif harness == HARNESS_CLAUDE_CODE:
        path = _claude_source(session_id, roots.get("claude-code"))
        if path is None:
            return None
        try:
            turns = _claude_turns(path, include_tools)
        except (OSError, ValueError) as exc:
            raise TranscriptUnreadable(str(exc)) from exc
    elif harness == HARNESS_OPENCODE:
        opencode_root = roots.get("opencode")
        db_path = Path(opencode_root).expanduser() if opencode_root else opencode.default_db_path()
        turns = _opencode_turns(db_path, session_id, include_tools)
        if turns is None:
            return None
    else:
        return None

    kept, total, truncated = _fit(turns, max_turns=max(1, int(max_turns)), max_chars=max(200, int(max_chars)))
    return {
        "harness": harness,
        "session_id": session_id,
        "turns": kept,
        "total_turns": total,
        "returned_turns": len(kept),
        "truncated": truncated,
    }
