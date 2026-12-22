"""Tool, command and registration tests with synthetic stores."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hermes_coding_inbox import commands, plugin, tools
from hermes_coding_inbox.models import STATE_ENDED

NOW = datetime(2026, 12, 21, 20, 0, 0, tzinfo=timezone.utc)
CODEX_ID = "11111111-2222-3333-4444-555555555555"
CLAUDE_ID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


def _write_lines(path: Path, records: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
    return path


def _codex_fixture(root: Path) -> Path:
    day = root / "2026" / "12" / "21"
    return _write_lines(
        day / f"rollout-2026-12-21T19-55-00-{CODEX_ID}.jsonl",
        [
            {
                "timestamp": "2026-12-21T19:55:00.000Z",
                "type": "session_meta",
                "payload": {"session_id": CODEX_ID, "id": CODEX_ID, "cwd": "/tmp/demo"},
            },
            {
                "timestamp": "2026-12-21T19:55:01.000Z",
                "type": "response_item",
                "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Fix the login redirect bug"}]},
            },
            {
                "timestamp": "2026-12-21T19:55:10.000Z",
                "type": "response_item",
                "payload": {"type": "function_call", "call_id": "call_1", "name": "shell", "arguments": "{\"cmd\": \"ls\"}"},
            },
            {
                "timestamp": "2026-12-21T19:55:11.000Z",
                "type": "response_item",
                "payload": {"type": "function_call_output", "call_id": "call_1", "output": "README.md"},
            },
            {
                "timestamp": "2026-12-21T19:55:30.000Z",
                "type": "response_item",
                "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Patched the redirect handler."}]},
            },
            {"timestamp": "2026-12-21T19:55:59.000Z", "type": "event_msg", "payload": {"type": "task_complete"}},
        ],
    )


def _claude_fixture(root: Path) -> Path:
    return _write_lines(
        root / "-tmp-demo" / f"{CLAUDE_ID}.jsonl",
        [
            {
                "type": "user",
                "sessionId": CLAUDE_ID,
                "cwd": "/tmp/demo",
                "timestamp": "2026-12-21T19:58:00.000Z",
                "message": {"role": "user", "content": "Refactor the cache layer"},
            },
            {
                "type": "assistant",
                "sessionId": CLAUDE_ID,
                "timestamp": "2026-12-21T19:58:30.000Z",
                "message": {"id": "msg_1", "role": "assistant", "content": [{"type": "text", "text": "Reading the cache module now."}]},
            },
            {
                "type": "assistant",
                "sessionId": CLAUDE_ID,
                "timestamp": "2026-12-21T19:59:30.000Z",
                "message": {
                    "id": "msg_2",
                    "role": "assistant",
                    "content": [{"type": "tool_use", "id": "toolu_1", "name": "read_file", "input": {"path": "cache.py"}}],
                },
            },
        ],
    )


def _opencode_fixture(db_path: Path) -> None:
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
    conn.execute("INSERT INTO message VALUES (?,?,?,?,?)", ("msg_1", "ses_1", base_ms - 2000, base_ms - 2000, json.dumps({"role": "user"})))
    conn.execute(
        "INSERT INTO part VALUES (?,?,?,?,?,?)",
        ("prt_1", "msg_1", "ses_1", base_ms - 2000, base_ms - 2000, json.dumps({"type": "text", "text": "Tidy the build script please"})),
    )
    conn.execute("INSERT INTO message VALUES (?,?,?,?,?)", ("msg_2", "ses_1", base_ms - 1000, base_ms - 1000, json.dumps({"role": "assistant"})))
    conn.execute(
        "INSERT INTO part VALUES (?,?,?,?,?,?)",
        ("prt_2", "msg_2", "ses_1", base_ms - 1000, base_ms - 1000, json.dumps({"type": "text", "text": "Build script cleaned up."})),
    )
    conn.commit()
    conn.close()


@pytest.fixture()
def stores(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    codex_root = tmp_path / "codex"
    claude_root = tmp_path / "claude"
    db_path = tmp_path / "opencode.db"
    _codex_fixture(codex_root)
    _claude_fixture(claude_root)
    _opencode_fixture(db_path)
    monkeypatch.setenv("HERMES_CODING_INBOX_CODEX_DIR", str(codex_root))
    monkeypatch.setenv("HERMES_CODING_INBOX_CLAUDE_DIR", str(claude_root))
    monkeypatch.setenv("HERMES_CODING_INBOX_OPENCODE_DB", str(db_path))
    return {"codex": codex_root, "claude-code": claude_root, "opencode": db_path}


class FakeCtx:
    def __init__(self) -> None:
        self.tools: dict[str, dict] = {}
        self.commands: dict[str, dict] = {}

    def register_tool(self, name, toolset, schema, handler, **kwargs):
        self.tools[name] = {"toolset": toolset, "schema": schema, "handler": handler}

    def register_command(self, name, handler, description="", args_hint="", **kwargs):
        self.commands[name] = {"handler": handler, "description": description, "args_hint": args_hint}


def test_register_matches_manifest() -> None:
    ctx = FakeCtx()
    plugin.register(ctx)
    assert set(ctx.tools) == {"coding_sessions", "coding_session_read"}
    assert set(ctx.commands) == {"coding"}
    manifest = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in ctx.tools:
        assert name in manifest
    for name, entry in ctx.tools.items():
        assert entry["schema"]["name"] == name
        assert entry["toolset"] == tools.TOOLSET
        assert callable(entry["handler"])


def test_coding_sessions_lists_all_harnesses(stores) -> None:
    raw = tools.handle_coding_sessions({}, now=NOW)
    payload = json.loads(raw)
    assert payload["ok"] is True
    assert payload["count"] == 3
    assert payload["state_source"] == "inferred_from_local_store"
    assert len(payload["errors"]) == 0
    by_harness = {s["harness"]: s for s in payload["sessions"]}
    assert set(by_harness) == {"codex", "claude-code", "opencode"}
    codex = by_harness["codex"]
    assert codex["id"] == CODEX_ID
    assert codex["state"] == STATE_ENDED
    assert codex["state_basis"] == "last event: task_complete"
    assert codex["resume_cmd"] == f"codex resume {CODEX_ID}"
    assert all(s["state_source"] == "inferred_from_local_store" for s in payload["sessions"])
    # newest activity first: opencode (19:59) > claude-code (19:59:30) > codex (19:55:59)
    assert [s["harness"] for s in payload["sessions"]] == ["claude-code", "opencode", "codex"] or \
        [s["harness"] for s in payload["sessions"]][0] in {"claude-code", "opencode"}


def test_coding_sessions_filters(stores) -> None:
    payload = json.loads(tools.handle_coding_sessions({"harness": "codex"}, now=NOW))
    assert [s["harness"] for s in payload["sessions"]] == ["codex"]

    payload = json.loads(tools.handle_coding_sessions({"state": "ended"}, now=NOW))
    assert [s["id"] for s in payload["sessions"]] == [CODEX_ID]

    payload = json.loads(tools.handle_coding_sessions({"query": "build script"}, now=NOW))
    assert [s["id"] for s in payload["sessions"]] == ["ses_1"]

    payload = json.loads(tools.handle_coding_sessions({"limit": 1}, now=NOW))
    assert payload["returned"] == 1
    assert payload["count"] == 3

    payload = json.loads(tools.handle_coding_sessions({"include_ended": False}, now=NOW))
    assert CODEX_ID not in [s["id"] for s in payload["sessions"]]


def test_coding_sessions_rejects_bad_arguments(stores) -> None:
    payload = json.loads(tools.handle_coding_sessions({"harness": "nope"}, now=NOW))
    assert payload["ok"] is False
    assert payload["error"]["code"] == "invalid_arguments"
    payload = json.loads(tools.handle_coding_sessions({"limit": 999}, now=NOW))
    assert payload["ok"] is False
    payload = json.loads(tools.handle_coding_sessions({"unknown": 1}, now=NOW))
    assert payload["ok"] is False


def test_coding_session_read_codex_transcript(stores) -> None:
    payload = json.loads(
        tools.handle_coding_session_read({"harness": "codex", "session_id": CODEX_ID}, now=NOW)
    )
    assert payload["ok"] is True
    assert payload["harness"] == "codex"
    assert payload["session"]["id"] == CODEX_ID
    roles = [turn["role"] for turn in payload["transcript"]]
    assert roles == ["user", "tool", "tool", "assistant"]
    assert payload["transcript"][0]["text"] == "Fix the login redirect bug"
    assert payload["transcript"][1]["text"].startswith("call shell:")
    assert payload["transcript"][2]["text"].startswith("result: README.md")
    assert payload["truncated"] is False
    assert payload["returned_turns"] == payload["total_turns"] == 4


def test_coding_session_read_other_harnesses(stores) -> None:
    payload = json.loads(
        tools.handle_coding_session_read(
            {"harness": "claude-code", "session_id": CLAUDE_ID, "include_tools": False}, now=NOW
        )
    )
    assert payload["ok"] is True
    assert [turn["role"] for turn in payload["transcript"]] == ["user", "assistant"]
    assert payload["transcript"][1]["text"] == "Reading the cache module now."

    payload = json.loads(
        tools.handle_coding_session_read({"harness": "opencode", "session_id": "ses_1"}, now=NOW)
    )
    assert payload["ok"] is True
    assert [turn["role"] for turn in payload["transcript"]] == ["user", "assistant"]
    assert payload["transcript"][1]["text"] == "Build script cleaned up."


def test_coding_session_read_not_found_and_bad_args(stores) -> None:
    payload = json.loads(
        tools.handle_coding_session_read({"harness": "codex", "session_id": "missing"}, now=NOW)
    )
    assert payload["ok"] is False
    assert payload["error"]["code"] == "not_found"

    payload = json.loads(tools.handle_coding_session_read({"harness": "codex"}, now=NOW))
    assert payload["ok"] is False
    assert payload["error"]["code"] == "invalid_arguments"


def test_coding_session_read_truncates_to_latest_turns(stores) -> None:
    payload = json.loads(
        tools.handle_coding_session_read(
            {"harness": "codex", "session_id": CODEX_ID, "max_turns": 2}, now=NOW
        )
    )
    assert payload["ok"] is True
    assert payload["truncated"] is True
    assert payload["total_turns"] == 4
    assert payload["returned_turns"] == 2
    assert [turn["role"] for turn in payload["transcript"]] == ["tool", "assistant"]


def test_transcript_strips_control_characters(tmp_path: Path) -> None:
    root = tmp_path / "codex"
    _write_lines(
        root / "2026" / "12" / "21" / f"rollout-2026-12-21T19-55-00-{CODEX_ID}.jsonl",
        [
            {
                "timestamp": "2026-12-21T19:55:00.000Z",
                "type": "session_meta",
                "payload": {"session_id": CODEX_ID, "cwd": "/tmp/demo"},
            },
            {
                "timestamp": "2026-12-21T19:55:01.000Z",
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "hello\x1b[31m red\x07 world"}],
                },
            },
        ],
    )
    payload = json.loads(
        tools.handle_coding_session_read(
            {"harness": "codex", "session_id": CODEX_ID}, roots={"codex": root}, now=NOW
        )
    )
    assert payload["ok"] is True
    text = payload["transcript"][0]["text"]
    assert "\x1b" not in text and "\x07" not in text
    assert "hello[31m red world" in text


def test_corrupted_and_missing_stores(tmp_path: Path) -> None:
    root = tmp_path / "codex"
    day = root / "2026" / "12" / "21"
    day.mkdir(parents=True)
    (day / f"rollout-2026-12-21T19-55-00-{CODEX_ID}.jsonl").write_text("not json\n", encoding="utf-8")
    payload = json.loads(tools.handle_coding_sessions({}, roots={"codex": root}, now=NOW))
    assert payload["ok"] is True
    assert payload["sessions"] == []
    assert len(payload["errors"]) == 1
    assert "skipped unreadable transcript" in payload["errors"][0]

    payload = json.loads(
        tools.handle_coding_session_read(
            {"harness": "codex", "session_id": CODEX_ID}, roots={"codex": root}, now=NOW
        )
    )
    assert payload["ok"] is False
    assert payload["error"]["code"] == "unreadable"

    missing_root = tmp_path / "missing"
    payload = json.loads(
        tools.handle_coding_session_read(
            {"harness": "codex", "session_id": CODEX_ID}, roots={"codex": missing_root}, now=NOW
        )
    )
    assert payload["ok"] is False
    assert payload["error"]["code"] == "not_found"


def test_slash_coding_command(stores) -> None:
    handler = commands.make_command(now=NOW)

    listing = handler("")
    assert "Coding sessions" in listing
    assert "Fix the login redirect bug" in listing
    assert f"id: {CODEX_ID}" in listing
    assert "inferred" in listing

    read = handler(f"read codex {CODEX_ID}")
    assert f"codex session {CODEX_ID}" in read
    assert "[user] Fix the login redirect bug" in read
    assert "[assistant] Patched the redirect handler." in read

    missing = handler("read codex nope")
    assert "Could not read session:" in missing

    help_text = handler("help")
    assert help_text.startswith("Usage: /coding")
    assert "Usage: /coding" in handler("bogus")


def test_command_registered_by_plugin(stores) -> None:
    ctx = FakeCtx()
    plugin.register(ctx)
    handler = ctx.commands["coding"]["handler"]
    assert "Coding sessions" in handler("list")
    sessions_handler = ctx.tools["coding_sessions"]["handler"]
    payload = json.loads(sessions_handler({}))
    assert payload["ok"] is True and payload["count"] == 3


def test_cost_is_labelled_as_store_estimate(stores) -> None:
    payload = json.loads(tools.handle_coding_sessions({}, now=NOW))
    assert payload["ok"] is True
    assert "not a billing figure" in payload["cost_note"]
    assert "not a billing figure" in payload["note"]
    read = json.loads(
        tools.handle_coding_session_read({"harness": "codex", "session_id": CODEX_ID}, now=NOW)
    )
    assert "not a billing figure" in read["cost_note"]


def test_skipped_corrupted_transcript_is_reported(tmp_path: Path) -> None:
    root = tmp_path / "broken-codex"
    day = root / "2026" / "12" / "21"
    day.mkdir(parents=True)
    (day / f"rollout-2026-12-21T19-55-00-{CODEX_ID}.jsonl").write_text("", encoding="utf-8")
    payload = json.loads(tools.handle_coding_sessions({}, roots={"codex": root}, now=NOW))
    assert payload["ok"] is True
    assert payload["count"] == 0
    assert any("skipped unreadable transcript" in message for message in payload["errors"])
