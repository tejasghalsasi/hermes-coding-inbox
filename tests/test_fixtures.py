"""Fixture transcript tests: corrupted, large and stale sessions.

Static synthetic fixtures live under ``tests/fixtures``; the large, stale and
boundary stores are generated in temporary directories so the repository stays
small. All ids, paths and messages are invented for testing.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import shutil
import sqlite3
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hermes_coding_inbox import readers, tools
from hermes_coding_inbox.models import (
    STATE_ACTIVE,
    STATE_ENDED,
    STATE_IDLE,
    STATE_UNKNOWN,
    STATE_WAITING,
)

FIXTURES = ROOT / "tests" / "fixtures"
NOW = datetime(2026, 12, 21, 20, 0, 0, tzinfo=timezone.utc)
NOW_MS = int(NOW.timestamp() * 1000)
CODEX_ID = "11111111-2222-3333-4444-555555555555"
CLAUDE_ID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
CORRUPT_CODEX_ID = "66666666-7777-8888-9999-000000000000"
CORRUPT_CLAUDE_ID = "cccccccc-dddd-eeee-ffff-000000000000"


def _copy_fixture(tmp_path: Path, name: str) -> Path:
    target = tmp_path / name
    shutil.copytree(FIXTURES / name, target)
    return target


def _lines(records: list[dict]) -> str:
    return "\n".join(json.dumps(record) for record in records) + "\n"


def _stamp(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _codex_meta(stamp: str, session_id: str = CODEX_ID) -> dict:
    return {
        "timestamp": stamp,
        "type": "session_meta",
        "payload": {"session_id": session_id, "id": session_id, "cwd": "/tmp/demo"},
    }


def _codex_message(stamp: str, role: str, text: str) -> dict:
    kind = "input_text" if role == "user" else "output_text"
    return {
        "timestamp": stamp,
        "type": "response_item",
        "payload": {"type": "message", "role": role, "content": [{"type": kind, "text": text}]},
    }


def _write_codex(root: Path, session_id: str, records: list[dict]) -> Path:
    path = root / "2026" / "12" / "21" / f"rollout-2026-12-21T17-00-00-{session_id}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_lines(records), encoding="utf-8")
    return path


def _write_claude(root: Path, session_id: str, records: list[dict]) -> Path:
    path = root / "-tmp-demo" / f"{session_id}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_lines(records), encoding="utf-8")
    return path


def _opencode_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE session (id TEXT PRIMARY KEY, parent_id TEXT, directory TEXT, title TEXT,"
        " cost REAL, tokens_input INTEGER, tokens_output INTEGER, tokens_reasoning INTEGER,"
        " tokens_cache_read INTEGER, tokens_cache_write INTEGER, time_created INTEGER,"
        " time_updated INTEGER, time_archived INTEGER)"
    )
    conn.execute(
        "CREATE TABLE message (id TEXT PRIMARY KEY, session_id TEXT, time_created INTEGER,"
        " time_updated INTEGER, data TEXT)"
    )
    conn.execute(
        "CREATE TABLE part (id TEXT PRIMARY KEY, message_id TEXT, session_id TEXT,"
        " time_created INTEGER, time_updated INTEGER, data TEXT)"
    )


def _insert_opencode_session(conn: sqlite3.Connection, row: tuple) -> None:
    conn.execute(
        "INSERT INTO session VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        row,
    )


def test_static_fixture_transcripts_are_listed(tmp_path: Path) -> None:
    codex_root = _copy_fixture(tmp_path, "codex")
    claude_root = _copy_fixture(tmp_path, "claude-code")
    roots = {"codex": codex_root, "claude-code": claude_root}

    records = readers.list_sessions(roots=roots, now=NOW)
    by_harness = {record.harness: record for record in records}
    assert set(by_harness) == {"codex", "claude-code"}
    # Claude fixture has the newer activity, so it sorts first.
    assert [record.harness for record in records] == ["claude-code", "codex"]

    codex = by_harness["codex"]
    assert codex.id == CODEX_ID
    assert codex.cwd == "/tmp/demo"
    assert codex.title == "Add a health check endpoint"
    assert codex.last_message == "Added the /health route and a test."
    assert codex.state == STATE_ENDED
    assert codex.state_basis == "last event: task_complete"
    assert codex.resume_cmd == f"codex resume {CODEX_ID}"
    assert codex.cost is None
    assert codex.tokens is None
    assert codex.state_source == "inferred_from_local_store"

    claude = by_harness["claude-code"]
    assert claude.id == CLAUDE_ID
    assert claude.title == "Refactor the cache layer"
    assert claude.last_message == "Reading the cache module now."
    assert claude.state == STATE_IDLE
    assert claude.state_basis == "unmatched tool call, no activity for 9m"
    assert claude.tokens == {"input": 200, "output": 65, "cache_read": 30}
    assert claude.cost == pytest.approx(0.0012)
    assert claude.resume_cmd == f"claude --resume {CLAUDE_ID}"


def test_static_fixture_transcripts_read(tmp_path: Path) -> None:
    codex_root = _copy_fixture(tmp_path, "codex")
    claude_root = _copy_fixture(tmp_path, "claude-code")

    payload = json.loads(
        tools.handle_coding_session_read(
            {"harness": "codex", "session_id": CODEX_ID},
            roots={"codex": codex_root},
            now=NOW,
        )
    )
    assert payload["ok"] is True
    assert [turn["role"] for turn in payload["transcript"]] == ["user", "tool", "tool", "assistant"]
    assert payload["transcript"][0]["text"] == "Add a health check endpoint"
    assert payload["transcript"][1]["text"] == 'call shell: {"cmd": "pytest -q"}'
    assert payload["transcript"][2]["text"] == "result: 1 passed"
    assert payload["total_turns"] == 4 and payload["truncated"] is False

    payload = json.loads(
        tools.handle_coding_session_read(
            {"harness": "claude-code", "session_id": CLAUDE_ID},
            roots={"claude-code": claude_root},
            now=NOW,
        )
    )
    assert payload["ok"] is True
    assert [turn["role"] for turn in payload["transcript"]] == ["user", "assistant", "tool"]
    assert payload["transcript"][2]["text"] == 'call read_file: {"path": "cache.py"}'

    payload = json.loads(
        tools.handle_coding_session_read(
            {"harness": "claude-code", "session_id": CLAUDE_ID, "include_tools": False},
            roots={"claude-code": claude_root},
            now=NOW,
        )
    )
    assert [turn["role"] for turn in payload["transcript"]] == ["user", "assistant"]


def test_corrupted_lines_are_skipped(tmp_path: Path) -> None:
    codex_root = _copy_fixture(tmp_path, "corrupted/codex")
    claude_root = _copy_fixture(tmp_path, "corrupted/claude-code")
    roots = {"codex": codex_root, "claude-code": claude_root}

    records = readers.list_sessions(roots=roots, now=NOW)
    by_harness = {record.harness: record for record in records}
    assert set(by_harness) == {"codex", "claude-code"}

    codex = by_harness["codex"]
    assert codex.id == CORRUPT_CODEX_ID
    assert codex.title == "Recovered from a partially written transcript"
    assert codex.state == STATE_IDLE

    claude = by_harness["claude-code"]
    assert claude.id == CORRUPT_CLAUDE_ID
    assert claude.title == "Recovered Claude Code turn"
    assert claude.state == STATE_IDLE

    payload = json.loads(
        tools.handle_coding_session_read(
            {"harness": "codex", "session_id": CORRUPT_CODEX_ID},
            roots={"codex": codex_root},
            now=NOW,
        )
    )
    assert payload["ok"] is True
    assert [turn["text"] for turn in payload["transcript"]] == [
        "Recovered from a partially written transcript"
    ]

    payload = json.loads(
        tools.handle_coding_session_read(
            {"harness": "claude-code", "session_id": CORRUPT_CLAUDE_ID},
            roots={"claude-code": claude_root},
            now=NOW,
        )
    )
    assert payload["ok"] is True
    assert [turn["text"] for turn in payload["transcript"]] == ["Recovered Claude Code turn"]


def test_fully_corrupted_stores_degrade_cleanly(tmp_path: Path) -> None:
    # An empty Codex rollout is not a session, and reading it reports unreadable.
    empty_root = tmp_path / "empty-codex"
    empty_path = empty_root / "2026" / "12" / "21" / f"rollout-2026-12-21T17-00-00-{CODEX_ID}.jsonl"
    empty_path.parent.mkdir(parents=True, exist_ok=True)
    empty_path.write_text("", encoding="utf-8")
    assert readers.list_sessions(roots={"codex": empty_root}, now=NOW) == []
    payload = json.loads(
        tools.handle_coding_session_read(
            {"harness": "codex", "session_id": CODEX_ID}, roots={"codex": empty_root}, now=NOW
        )
    )
    assert payload["ok"] is False and payload["error"]["code"] == "unreadable"

    # Invalid UTF-8 before a valid record: the reader replaces bytes and keeps the record.
    binary_root = tmp_path / "binary-codex"
    binary_path = binary_root / "2026" / "12" / "21" / empty_path.name
    binary_path.parent.mkdir(parents=True, exist_ok=True)
    good_line = json.dumps(_codex_message(_stamp(NOW - timedelta(seconds=60)), "user", "Still readable"))
    binary_path.write_bytes(b"\xff\xfe\x00not json\n" + good_line.encode("utf-8") + b"\n")
    records = readers.list_sessions(roots={"codex": binary_root}, now=NOW)
    assert [record.id for record in records] == [CODEX_ID]
    payload = json.loads(
        tools.handle_coding_session_read(
            {"harness": "codex", "session_id": CODEX_ID}, roots={"codex": binary_root}, now=NOW
        )
    )
    assert payload["ok"] is True
    assert payload["transcript"][0]["text"] == "Still readable"

    # A Claude Code file with only garbage has no parseable records.
    claude_garbage = tmp_path / "garbage-claude"
    _write_claude(claude_garbage, CLAUDE_ID, [])  # empty file
    (claude_garbage / "-tmp-demo" / f"{CLAUDE_ID}.jsonl").write_text("garbage\n{\"broken\"\n", encoding="utf-8")
    assert readers.list_sessions(roots={"claude-code": claude_garbage}, now=NOW) == []
    payload = json.loads(
        tools.handle_coding_session_read(
            {"harness": "claude-code", "session_id": CLAUDE_ID},
            roots={"claude-code": claude_garbage},
            now=NOW,
        )
    )
    assert payload["ok"] is False and payload["error"]["code"] == "unreadable"

    # A non-sqlite file and an empty sqlite database both list nothing and read as not found.
    garbage_db = tmp_path / "garbage.db"
    garbage_db.write_bytes(b"this is not a sqlite database")
    assert readers.list_sessions(roots={"opencode": garbage_db}, now=NOW) == []
    payload = json.loads(
        tools.handle_coding_session_read(
            {"harness": "opencode", "session_id": "ses_1"}, roots={"opencode": garbage_db}, now=NOW
        )
    )
    assert payload["ok"] is False and payload["error"]["code"] == "not_found"

    empty_db = tmp_path / "empty.db"
    conn = sqlite3.connect(empty_db)
    conn.close()
    assert readers.list_sessions(roots={"opencode": empty_db}, now=NOW) == []
    payload = json.loads(
        tools.handle_coding_session_read(
            {"harness": "opencode", "session_id": "ses_1"}, roots={"opencode": empty_db}, now=NOW
        )
    )
    assert payload["ok"] is False and payload["error"]["code"] == "not_found"

    # One broken store must not hide a healthy one.
    good_codex = _copy_fixture(tmp_path, "codex")
    payload = json.loads(
        tools.handle_coding_sessions({}, roots={"codex": good_codex, "opencode": garbage_db}, now=NOW)
    )
    assert payload["ok"] is True
    assert payload["count"] == 1
    assert len(payload["errors"]) == 1
    assert "opencode" in payload["errors"][0]


def test_large_codex_transcript_truncates_to_latest(tmp_path: Path) -> None:
    root = tmp_path / "large-codex"
    records = [_codex_meta(_stamp(NOW - timedelta(hours=2)))]
    base = NOW - timedelta(minutes=30)
    for index in range(600):
        stamp = _stamp(base + timedelta(seconds=index * 2))
        records.append(_codex_message(stamp, "user", f"user turn {index} " + "x" * 160))
        records.append(_codex_message(stamp, "assistant", f"assistant turn {index} " + "y" * 160))
    _write_codex(root, CODEX_ID, records)

    payload = json.loads(
        tools.handle_coding_session_read(
            {"harness": "codex", "session_id": CODEX_ID}, roots={"codex": root}, now=NOW
        )
    )
    assert payload["ok"] is True
    assert payload["total_turns"] == 1200
    assert payload["returned_turns"] == 60
    assert payload["truncated"] is True
    turns = payload["transcript"]
    assert turns[0]["text"].startswith("user turn 570 ")
    assert turns[-1]["text"].startswith("assistant turn 599 ")
    assert len(turns) == 60

    # A smaller character budget keeps fewer of the latest turns and never exceeds the budget.
    payload = json.loads(
        tools.handle_coding_session_read(
            {"harness": "codex", "session_id": CODEX_ID, "max_chars": 1000},
            roots={"codex": root},
            now=NOW,
        )
    )
    assert payload["ok"] is True
    assert payload["truncated"] is True
    assert 1 <= payload["returned_turns"] < 60
    assert sum(len(turn["text"]) for turn in payload["transcript"]) <= 1000
    assert payload["transcript"][-1]["text"] == turns[-1]["text"]
    assert payload["transcript"][0]["text"] == turns[-payload["returned_turns"]]["text"]


def test_oversized_single_turn_is_capped(tmp_path: Path) -> None:
    root = tmp_path / "big-message"
    _write_codex(
        root,
        CODEX_ID,
        [
            _codex_meta(_stamp(NOW - timedelta(minutes=5))),
            _codex_message(_stamp(NOW - timedelta(minutes=4)), "user", "z" * 12000),
        ],
    )
    payload = json.loads(
        tools.handle_coding_session_read(
            {"harness": "codex", "session_id": CODEX_ID}, roots={"codex": root}, now=NOW
        )
    )
    assert payload["ok"] is True
    assert payload["returned_turns"] == 1
    text = payload["transcript"][0]["text"]
    assert text == "z" * 4000 + "... [truncated]"
    assert len(text) == 4015


def test_large_opencode_transcript(tmp_path: Path) -> None:
    db_path = tmp_path / "opencode.db"
    conn = sqlite3.connect(db_path)
    _opencode_schema(conn)
    _insert_opencode_session(
        conn,
        (
            "ses_large",
            None,
            "/tmp/demo",
            "Large session",
            0.5,
            1000,
            500,
            0,
            0,
            0,
            NOW_MS - 600000,
            NOW_MS - 120000,
            None,
        ),
    )
    for index in range(400):
        stamp = NOW_MS - 600000 + index * 1000
        role = "user" if index % 2 == 0 else "assistant"
        message_id = f"msg_{index}"
        conn.execute(
            "INSERT INTO message VALUES (?,?,?,?,?)",
            (message_id, "ses_large", stamp, stamp, json.dumps({"role": role})),
        )
        conn.execute(
            "INSERT INTO part VALUES (?,?,?,?,?,?)",
            (
                f"prt_{index}",
                message_id,
                "ses_large",
                stamp,
                stamp,
                json.dumps({"type": "text", "text": f"message {index} " + "q" * 80}),
            ),
        )
    conn.commit()
    conn.close()

    payload = json.loads(
        tools.handle_coding_session_read(
            {"harness": "opencode", "session_id": "ses_large", "max_turns": 100},
            roots={"opencode": db_path},
            now=NOW,
        )
    )
    assert payload["ok"] is True
    assert payload["total_turns"] == 400
    assert payload["returned_turns"] == 100
    assert payload["truncated"] is True
    assert payload["transcript"][0]["text"].startswith("message 300 ")
    assert payload["transcript"][-1]["text"].startswith("message 399 ")

    records = readers.list_sessions(roots={"opencode": db_path}, now=NOW)
    assert [record.id for record in records] == ["ses_large"]
    assert (records[0].last_message or "").startswith("message 399 ")
    # The store was updated two minutes before NOW, so the session is inferred active.
    assert records[0].state == STATE_ACTIVE


def test_large_claude_transcript(tmp_path: Path) -> None:
    root = tmp_path / "large-claude"
    base = NOW - timedelta(minutes=20)
    records = []
    for index in range(500):
        role = "user" if index % 2 == 0 else "assistant"
        records.append(
            {
                "type": role,
                "sessionId": CLAUDE_ID,
                "cwd": "/tmp/demo",
                "timestamp": _stamp(base + timedelta(seconds=index)),
                "message": {
                    "id": f"msg_{index}",
                    "role": role,
                    "content": [{"type": "text", "text": f"claude turn {index} " + "w" * 90}],
                },
            }
        )
    _write_claude(root, CLAUDE_ID, records)

    payload = json.loads(
        tools.handle_coding_session_read(
            {"harness": "claude-code", "session_id": CLAUDE_ID, "max_turns": 50},
            roots={"claude-code": root},
            now=NOW,
        )
    )
    assert payload["ok"] is True
    assert payload["total_turns"] == 500
    assert payload["returned_turns"] == 50
    assert payload["truncated"] is True
    assert payload["transcript"][0]["text"].startswith("claude turn 450 ")
    assert payload["transcript"][-1]["text"].startswith("claude turn 499 ")


def test_stale_sessions_are_idle_not_active(tmp_path: Path) -> None:
    stale = NOW - timedelta(hours=3)
    root = tmp_path / "stale-codex"
    _write_codex(
        root,
        CODEX_ID,
        [
            _codex_meta(_stamp(stale - timedelta(seconds=5))),
            _codex_message(_stamp(stale), "user", "Left this running a while ago"),
            {"timestamp": _stamp(stale), "type": "event_msg", "payload": {"type": "task_started"}},
        ],
    )
    records = readers.list_sessions(roots={"codex": root}, now=NOW)
    assert len(records) == 1
    assert records[0].state == STATE_IDLE
    assert records[0].state_basis == "no activity for 3h"

    # A stale unmatched tool call is not "waiting": waiting requires recent activity.
    pending_root = tmp_path / "stale-pending"
    _write_codex(
        pending_root,
        CODEX_ID,
        [
            _codex_meta(_stamp(stale - timedelta(seconds=1))),
            {
                "timestamp": _stamp(stale),
                "type": "response_item",
                "payload": {"type": "function_call", "call_id": "call_1", "name": "shell", "arguments": "{}"},
            },
        ],
    )
    records = readers.list_sessions(roots={"codex": pending_root}, now=NOW)
    assert records[0].state == STATE_IDLE
    assert records[0].state_basis == "unmatched tool call, no activity for 3h"

    # The same unmatched call within the active window is waiting.
    fresh = NOW - timedelta(seconds=30)
    fresh_root = tmp_path / "fresh-pending"
    _write_codex(
        fresh_root,
        CODEX_ID,
        [
            _codex_meta(_stamp(fresh - timedelta(seconds=1))),
            {
                "timestamp": _stamp(fresh),
                "type": "response_item",
                "payload": {"type": "function_call", "call_id": "call_1", "name": "shell", "arguments": "{}"},
            },
        ],
    )
    records = readers.list_sessions(roots={"codex": fresh_root}, now=NOW)
    assert records[0].state == STATE_WAITING
    assert records[0].state_basis == "tool call without a matching output"


def test_active_window_boundary(tmp_path: Path) -> None:
    edge = tmp_path / "edge-active"
    _write_codex(
        edge,
        CODEX_ID,
        [
            _codex_meta(_stamp(NOW - timedelta(seconds=310))),
            _codex_message(_stamp(NOW - timedelta(seconds=300)), "user", "Exactly at the window edge"),
        ],
    )
    records = readers.list_sessions(roots={"codex": edge}, now=NOW)
    assert records[0].state == STATE_ACTIVE
    assert records[0].state_basis == "last activity 300s ago"

    past = tmp_path / "past-active"
    _write_codex(
        past,
        CODEX_ID,
        [
            _codex_meta(_stamp(NOW - timedelta(seconds=320))),
            _codex_message(_stamp(NOW - timedelta(seconds=301)), "user", "Just past the window"),
        ],
    )
    records = readers.list_sessions(roots={"codex": past}, now=NOW)
    assert records[0].state == STATE_IDLE
    assert records[0].state_basis == "no activity for 5m"


def test_stale_claude_and_opencode_sessions(tmp_path: Path) -> None:
    claude_root = tmp_path / "stale-claude"
    _write_claude(
        claude_root,
        CLAUDE_ID,
        [
            {
                "type": "user",
                "sessionId": CLAUDE_ID,
                "cwd": "/tmp/demo",
                "timestamp": _stamp(NOW - timedelta(hours=2)),
                "message": {"role": "user", "content": "Old Claude Code session"},
            }
        ],
    )
    records = readers.list_sessions(roots={"claude-code": claude_root}, now=NOW)
    assert records[0].state == STATE_IDLE
    assert records[0].state_basis == "no activity for 2h"

    db_path = tmp_path / "stale-opencode.db"
    conn = sqlite3.connect(db_path)
    _opencode_schema(conn)
    _insert_opencode_session(
        conn,
        (
            "ses_stale",
            None,
            "/tmp/demo",
            "Stale session",
            None,
            None,
            None,
            None,
            None,
            None,
            NOW_MS - 7200 * 1000,
            NOW_MS - 7200 * 1000,
            None,
        ),
    )
    _insert_opencode_session(
        conn,
        (
            "ses_archived",
            None,
            "/tmp/demo",
            "Archived session",
            None,
            None,
            None,
            None,
            None,
            None,
            NOW_MS - 60000,
            NOW_MS - 1000,
            NOW_MS - 1000,
        ),
    )
    _insert_opencode_session(
        conn,
        ("ses_undated", None, "/tmp/demo", "Undated session", None, None, None, None, None, None, None, None, None),
    )
    conn.commit()
    conn.close()

    records = readers.list_sessions(roots={"opencode": db_path}, now=NOW)
    by_id = {record.id: record for record in records}
    assert by_id["ses_stale"].state == STATE_IDLE
    assert by_id["ses_stale"].state_basis == "no update for 2h"
    assert by_id["ses_archived"].state == STATE_ENDED
    assert by_id["ses_archived"].state_basis == "session archived"
    assert by_id["ses_undated"].state == STATE_UNKNOWN
    assert by_id["ses_undated"].state_basis == "no activity timestamp"
    assert all(record.state_source == "inferred_from_local_store" for record in records)
