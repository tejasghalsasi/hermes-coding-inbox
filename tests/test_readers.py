"""Reader and normalizer tests with small synthetic stores."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hermes_coding_inbox import readers
from hermes_coding_inbox.models import (
    STATE_ACTIVE,
    STATE_ENDED,
    STATE_IDLE,
    STATE_WAITING,
    preview_text,
)

NOW = datetime(2026, 12, 21, 20, 0, 0, tzinfo=timezone.utc)
SESSION_UUID = "11111111-2222-3333-4444-555555555555"


def _write_lines(path: Path, records: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
    return path


def _codex_meta(session_id: str = SESSION_UUID, cwd: str = "/tmp/demo") -> dict:
    return {
        "timestamp": "2026-12-21T19:55:00.000Z",
        "type": "session_meta",
        "payload": {"id": session_id, "session_id": session_id, "cwd": cwd, "cli_version": "0.50.0"},
    }


def _codex_user(text: str, stamp: str) -> dict:
    return {
        "timestamp": stamp,
        "type": "response_item",
        "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]},
    }


def test_codex_finished_session() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        path = root / "2026" / "12" / "21" / f"rollout-2026-12-21T19-55-00-{SESSION_UUID}.jsonl"
        _write_lines(
            path,
            [
                _codex_meta(),
                _codex_user("Fix the login redirect bug", "2026-12-21T19:55:01.000Z"),
                {"timestamp": "2026-12-21T19:55:02.000Z", "type": "event_msg", "payload": {"type": "task_started"}},
                {
                    "timestamp": "2026-12-21T19:55:30.000Z",
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": "Found the redirect handler and patched it."}],
                    },
                },
                {
                    "timestamp": "2026-12-21T19:55:40.000Z",
                    "type": "event_msg",
                    "payload": {
                        "type": "token_count",
                        "info": {
                            "total_token_usage": {
                                "input_tokens": 1200,
                                "cached_input_tokens": 300,
                                "output_tokens": 210,
                                "reasoning_output_tokens": 40,
                                "total_tokens": 1450,
                            }
                        },
                    },
                },
                {"timestamp": "2026-12-21T19:55:59.000Z", "type": "event_msg", "payload": {"type": "task_complete"}},
            ],
        )
        records = readers.list_sessions(roots={"codex": root}, now=NOW)
        assert len(records) == 1
        record = records[0]
        assert record.harness == "codex"
        assert record.id == SESSION_UUID
        assert record.cwd == "/tmp/demo"
        assert record.title == "Fix the login redirect bug"
        assert record.state == STATE_ENDED
        assert record.state_basis == "last event: task_complete"
        assert record.last_activity == "2026-12-21T19:55:59Z"
        assert record.last_message == "Found the redirect handler and patched it."
        assert record.tokens == {"input": 1200, "cache_read": 300, "output": 210, "reasoning": 40, "total": 1450}
        assert record.resume_cmd == f"codex resume {SESSION_UUID}"
        assert record.state_source == "inferred_from_local_store"


def test_codex_active_and_waiting() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        day = root / "2026" / "12" / "21"
        _write_lines(
            day / "rollout-2026-12-21T19-58-00-22222222-2222-3333-4444-555555555555.jsonl",
            [
                _codex_meta("22222222-2222-3333-4444-555555555555"),
                {"timestamp": "2026-12-21T19:58:10.000Z", "type": "event_msg", "payload": {"type": "task_started"}},
                {"timestamp": "2026-12-21T19:59:00.000Z", "type": "response_item", "payload": {"type": "reasoning"}},
            ],
        )
        _write_lines(
            day / "rollout-2026-12-21T19-57-00-33333333-2222-3333-4444-555555555555.jsonl",
            [
                _codex_meta("33333333-2222-3333-4444-555555555555"),
                {"timestamp": "2026-12-21T19:57:10.000Z", "type": "event_msg", "payload": {"type": "task_started"}},
                {
                    "timestamp": "2026-12-21T19:59:10.000Z",
                    "type": "response_item",
                    "payload": {"type": "function_call", "call_id": "call_1", "name": "shell", "arguments": "{}"},
                },
            ],
        )
        records = readers.list_sessions(roots={"codex": root}, now=NOW)
        by_id = {r.id: r for r in records}
        active = by_id["22222222-2222-3333-4444-555555555555"]
        waiting = by_id["33333333-2222-3333-4444-555555555555"]
        assert active.state == STATE_ACTIVE
        assert active.state_basis.startswith("last activity ")
        assert waiting.state == STATE_WAITING
        assert waiting.state_basis == "tool call without a matching output"


@pytest.mark.skipif(shutil.which("zstd") is None, reason="zstd CLI not installed")
def test_codex_zstd_rollout() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        day = root / "2026" / "12" / "21"
        day.mkdir(parents=True)
        plain = _write_lines(
            day / "rollout-2026-12-21T19-50-00-44444444-2222-3333-4444-555555555555.jsonl",
            [
                {**_codex_meta(), "timestamp": "2026-12-21T19:50:00.000Z"},
                _codex_user("Compress me", "2026-12-21T19:50:01.000Z"),
            ],
        )
        compressed = plain.with_suffix(".jsonl.zst")
        subprocess.run(["zstd", "-q", "-o", str(compressed), str(plain)], check=True)
        plain.unlink()
        records = readers.list_sessions(roots={"codex": root}, now=NOW)
        assert len(records) == 1
        assert records[0].title == "Compress me"
        assert records[0].state == STATE_IDLE


def test_claude_code_waiting_and_tokens() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        session_id = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        path = root / "-tmp-demo" / f"{session_id}.jsonl"
        _write_lines(
            path,
            [
                {
                    "type": "user",
                    "sessionId": session_id,
                    "cwd": "/tmp/demo",
                    "timestamp": "2026-12-21T19:58:00.000Z",
                    "message": {"role": "user", "content": "Refactor the cache layer"},
                },
                {
                    "type": "assistant",
                    "sessionId": session_id,
                    "timestamp": "2026-12-21T19:58:30.000Z",
                    "message": {
                        "id": "msg_1",
                        "role": "assistant",
                        "content": [{"type": "text", "text": "Reading the cache module now."}],
                        "usage": {
                            "input_tokens": 500,
                            "output_tokens": 60,
                            "cache_read_input_tokens": 100,
                            "cache_creation_input_tokens": 20,
                        },
                    },
                },
                {
                    "type": "assistant",
                    "sessionId": session_id,
                    "timestamp": "2026-12-21T19:59:30.000Z",
                    "message": {
                        "id": "msg_2",
                        "role": "assistant",
                        "content": [{"type": "tool_use", "id": "toolu_1", "name": "read_file", "input": {}}],
                    },
                },
            ],
        )
        records = readers.list_sessions(roots={"claude-code": root}, now=NOW)
        assert len(records) == 1
        record = records[0]
        assert record.harness == "claude-code"
        assert record.id == session_id
        assert record.cwd == "/tmp/demo"
        assert record.title == "Refactor the cache layer"
        assert record.state == STATE_WAITING
        assert record.last_message == "Reading the cache module now."
        assert record.tokens == {"input": 500, "output": 60, "cache_read": 100, "cache_write": 20}
        assert record.cost is None
        assert record.resume_cmd == f"claude --resume {session_id}"


def _write_opencode_db(db_path: Path) -> None:
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE session (id TEXT PRIMARY KEY, parent_id TEXT, directory TEXT, title TEXT,"
        " cost REAL, tokens_input INTEGER, tokens_output INTEGER, tokens_reasoning INTEGER,"
        " tokens_cache_read INTEGER, tokens_cache_write INTEGER, time_created INTEGER,"
        " time_updated INTEGER, time_archived INTEGER)"
    )
    conn.execute("CREATE TABLE message (id TEXT PRIMARY KEY, session_id TEXT, time_created INTEGER, time_updated INTEGER, data TEXT)")
    conn.execute(
        "CREATE TABLE part (id TEXT PRIMARY KEY, message_id TEXT, session_id TEXT,"
        " time_created INTEGER, time_updated INTEGER, data TEXT)"
    )
    base_ms = int(datetime(2026, 12, 21, 19, 59, 0, tzinfo=timezone.utc).timestamp() * 1000)
    conn.execute(
        "INSERT INTO session VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("ses_1", None, "/tmp/demo", "Tidy the build script", 0.0123, 900, 150, 20, 400, 50, base_ms - 60000, base_ms, None),
    )
    conn.execute(
        "INSERT INTO session VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("ses_child", "ses_1", "/tmp/demo", "Child task", 0.001, 10, 5, 0, 0, 0, base_ms - 50000, base_ms - 40000, None),
    )
    conn.execute(
        "INSERT INTO session VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("ses_old", None, "/tmp/old", "Old archived session", 0.0, 10, 5, 0, 0, 0, base_ms - 7200000, base_ms - 3600000, base_ms - 3500000),
    )
    conn.execute("INSERT INTO message VALUES (?,?,?,?,?)", ("msg_1", "ses_1", base_ms - 1000, base_ms - 1000, json.dumps({"role": "assistant"})))
    conn.execute(
        "INSERT INTO part VALUES (?,?,?,?,?,?)",
        ("prt_1", "msg_1", "ses_1", base_ms, base_ms, json.dumps({"type": "text", "text": "Build script cleaned up."})),
    )
    conn.commit()
    conn.close()


def test_opencode_sessions() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "opencode.db"
        _write_opencode_db(db_path)
        records = readers.list_sessions(roots={"opencode": db_path}, now=NOW)
        by_id = {r.id: r for r in records}
        assert "ses_child" not in by_id
        assert set(by_id) == {"ses_1", "ses_old"}
        current = by_id["ses_1"]
        assert current.harness == "opencode"
        assert current.cwd == "/tmp/demo"
        assert current.title == "Tidy the build script"
        assert current.state == STATE_ACTIVE
        assert current.last_message == "Build script cleaned up."
        assert current.cost == pytest.approx(0.0123)
        assert current.tokens == {"input": 900, "output": 150, "reasoning": 20, "cache_read": 400, "cache_write": 50}
        assert current.resume_cmd == "opencode --session ses_1"
        archived = by_id["ses_old"]
        assert archived.state == STATE_ENDED
        assert archived.state_basis == "session archived"


def test_missing_stores_and_sorting() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        empty = Path(tmp) / "missing"
        records, errors = readers.collect(roots={"codex": empty, "claude-code": empty, "opencode": empty}, now=NOW)
        assert records == []
        assert errors == []

        codex_root = Path(tmp) / "codex"
        day = codex_root / "2026" / "12" / "21"
        _write_lines(
            day / "rollout-2026-12-21T19-55-00-55555555-2222-3333-4444-555555555555.jsonl",
            [_codex_meta(), {"timestamp": "2026-12-21T19:55:10.000Z", "type": "event_msg", "payload": {"type": "task_started"}}],
        )
        db_path = Path(tmp) / "opencode.db"
        _write_opencode_db(db_path)
        records = readers.list_sessions(roots={"codex": codex_root, "opencode": db_path}, now=NOW)
        assert [r.id for r in records] == ["ses_1", "11111111-2222-3333-4444-555555555555", "ses_old"]
        assert [r.harness for r in records] == ["opencode", "codex", "opencode"]


def test_unknown_when_transcript_is_unparseable() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        day = root / "2026" / "12" / "21"
        day.mkdir(parents=True)
        path = day / f"rollout-2026-12-21T19-55-00-{SESSION_UUID}.jsonl"
        path.write_text("not json\n", encoding="utf-8")
        assert readers.list_sessions(roots={"codex": root}, now=NOW) == []


def test_preview_text_strips_controls_and_whitespace() -> None:
    raw = "hello\x1b[31m red\x07\nworld"
    assert preview_text(raw, 100) == "hello[31m red world"
    assert preview_text("x" * 50, 10) == "xxxxxxxxxx..."


def test_sanitize_text_strips_bidi_and_zero_width_controls() -> None:
    from hermes_coding_inbox.models import sanitize_text

    assert sanitize_text("hidden\u202egnp.exe") == "hiddengnp.exe"
    assert sanitize_text("a\u200db\u200e c\ufeff") == "ab c"
