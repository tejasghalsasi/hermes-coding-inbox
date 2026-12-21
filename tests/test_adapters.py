"""Adapter tests for the Track A external CLI worker lane.

detect() is exercised against stub CLI executables (small shell scripts in
tmp_path placed first on PATH), so the tests run a real PATH lookup and a
real --version subprocess without Codex CLI, Claude Code CLI or OpenCode
installed. parse() and map_exit() are tested against synthetic output shapes
and synthetic JSON events. No live model run is claimed here.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import adapters
from adapters import claude_code, codex, opencode
from adapters.base import ParsedResult

ENV_KEYS = (
    "OPENAI_API_KEY",
    "CODEX_API_KEY",
    "ANTHROPIC_API_KEY",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "GEMINI_API_KEY",
    "OPENROUTER_API_KEY",
    "XDG_DATA_HOME",
)
ALL_ADAPTERS = (codex, claude_code, opencode)


@pytest.fixture
def stub_env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HOME", str(home))
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    monkeypatch.setenv("PATH", str(stubs) + os.pathsep + os.environ.get("PATH", ""))
    return SimpleNamespace(home=home, stubs=stubs, tmp=tmp_path)


def make_stub(directory: Path, name: str, version_line: str, version_exit: int = 0) -> Path:
    path = directory / name
    script = (
        "#!/bin/sh\n"
        'if [ "$1" = "--version" ]; then\n'
        f"  echo '{version_line}'\n"
        f"  exit {version_exit}\n"
        "fi\n"
        "exit 0\n"
    )
    path.write_text(script, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def test_registry_exposes_three_adapters() -> None:
    assert adapters.list_adapters() == ["codex", "claude-code", "opencode"]
    for name, adapter in adapters.ADAPTERS.items():
        assert adapter.CONFIG["harness"] == name
        for function in adapters.ADAPTER_FUNCTIONS:
            assert callable(getattr(adapter, function))
        assert "{session_id}" in adapter.CONFIG["resume_template"]
        assert adapter.CONFIG["binary"]
        assert adapter.CONFIG["display_name"]
    assert adapters.get_adapter("codex") is codex
    with pytest.raises(KeyError):
        adapters.get_adapter("no-such-cli")


def test_codex_detect_with_stub_binary(stub_env) -> None:
    auth_file = stub_env.home / ".codex" / "auth.json"
    auth_file.parent.mkdir(parents=True)
    auth_file.write_text("token-sentinel-never-read", encoding="utf-8")
    stub = make_stub(stub_env.stubs, "codex", "codex-cli 9.9.9-stub")
    detection = codex.detect()
    assert detection.harness == "codex"
    assert detection.found is True
    assert detection.binary is not None
    assert Path(detection.binary) == stub
    assert detection.version == "codex-cli 9.9.9-stub"
    assert detection.auth_present is True
    assert "auth.json" in detection.auth_hint
    assert "token-sentinel-never-read" not in detection.auth_hint
    assert "token-sentinel-never-read" not in json.dumps(detection.to_dict())
    assert detection.usable is True
    assert detection.platform_note.startswith("platform ")


def test_detect_missing_binary(stub_env, monkeypatch) -> None:
    monkeypatch.setenv("PATH", str(stub_env.tmp / "empty"))
    detection = codex.detect()
    assert detection.found is False
    assert detection.binary is None
    assert detection.usable is False
    assert "not found on PATH" in detection.detail


def test_detect_version_failure_is_not_usable(stub_env) -> None:
    make_stub(stub_env.stubs, "codex", "broken", version_exit=1)
    detection = codex.detect()
    assert detection.found is True
    assert detection.version is None
    assert detection.usable is False
    assert "version check failed" in detection.detail


def test_detect_auth_absent_blocks_usability(stub_env) -> None:
    make_stub(stub_env.stubs, "codex", "codex-cli 9.9.9-stub")
    detection = codex.detect()
    assert detection.found is True
    assert detection.auth_present is False
    assert detection.usable is False
    assert "login" in detection.auth_hint


def test_detect_env_var_counts_as_auth_without_reading_value(stub_env, monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "placeholder-sentinel-value")
    make_stub(stub_env.stubs, "codex", "codex-cli 9.9.9-stub")
    detection = codex.detect()
    assert detection.auth_present is True
    assert "OPENAI_API_KEY" in detection.auth_hint
    assert "placeholder-sentinel-value" not in json.dumps(detection.to_dict())
    assert detection.usable is True


def test_claude_detect_credentials_file(stub_env) -> None:
    credentials = stub_env.home / ".claude" / ".credentials.json"
    credentials.parent.mkdir(parents=True)
    credentials.write_text("claude-sentinel-never-read", encoding="utf-8")
    stub = make_stub(stub_env.stubs, "claude", "2.0.0 (Claude Code)")
    detection = claude_code.detect()
    assert detection.found is True
    assert detection.binary is not None
    assert Path(detection.binary) == stub
    assert detection.version == "2.0.0 (Claude Code)"
    assert detection.auth_present is True
    assert "credentials.json" in detection.auth_hint
    assert "claude-sentinel-never-read" not in json.dumps(detection.to_dict())
    assert detection.usable is True


def test_claude_darwin_without_credentials_is_unknown(stub_env, monkeypatch) -> None:
    make_stub(stub_env.stubs, "claude", "2.0.0 (Claude Code)")
    monkeypatch.setattr(sys, "platform", "darwin")
    detection = claude_code.detect()
    assert detection.auth_present is None
    assert "Keychain" in detection.auth_hint
    assert detection.usable is True


def test_opencode_detect_xdg_auth_file(stub_env, monkeypatch) -> None:
    xdg = stub_env.tmp / "xdg"
    auth_file = xdg / "opencode" / "auth.json"
    auth_file.parent.mkdir(parents=True)
    auth_file.write_text("opencode-sentinel-never-read", encoding="utf-8")
    monkeypatch.setenv("XDG_DATA_HOME", str(xdg))
    stub = make_stub(stub_env.stubs, "opencode", "1.18.31")
    detection = opencode.detect()
    assert detection.found is True
    assert detection.binary is not None
    assert Path(detection.binary) == stub
    assert detection.version == "1.18.31"
    assert detection.auth_present is True
    assert "opencode-sentinel-never-read" not in json.dumps(detection.to_dict())
    assert detection.usable is True


def test_opencode_detect_default_auth_file(stub_env) -> None:
    auth_file = stub_env.home / ".local" / "share" / "opencode" / "auth.json"
    auth_file.parent.mkdir(parents=True)
    auth_file.write_text("{}", encoding="utf-8")
    make_stub(stub_env.stubs, "opencode", "1.18.31")
    detection = opencode.detect()
    assert detection.auth_present is True
    assert "auth.json" in detection.auth_hint


def test_default_argv_is_exact() -> None:
    codex_argv = codex.build_argv("Do the card", "/tmp/demo")
    assert codex_argv == ["codex", "exec", "--sandbox", "workspace-write", "--json", "Do the card"]
    claude_argv = claude_code.build_argv("Do the card", "/tmp/demo")
    assert claude_argv == [
        "claude",
        "-p",
        "--output-format",
        "json",
        "--permission-mode",
        "acceptEdits",
        "Do the card",
    ]
    opencode_argv = opencode.build_argv("Do the card", "/tmp/demo")
    assert opencode_argv == ["opencode", "run", "--format", "json", "Do the card"]


def test_permission_defaults_stay_confined() -> None:
    forbidden = ("--dangerously-skip-permissions", "bypassPermissions", "danger-full-access", "--auto", "--yolo")
    for adapter in ALL_ADAPTERS:
        argv = adapter.build_argv("Do the card", "/tmp/demo")
        for token in forbidden:
            assert token not in argv, (adapter.CONFIG["harness"], token)
    assert "--sandbox" in codex.build_argv("p", "/tmp/demo")
    assert "acceptEdits" in claude_code.build_argv("p", "/tmp/demo")


def test_build_argv_options() -> None:
    argv = codex.build_argv(
        "Do the card",
        "/tmp/demo",
        {"model": "test-model", "extra_args": ["--skip-flag-check"], "structured_output": False},
    )
    assert argv == [
        "codex",
        "exec",
        "--sandbox",
        "workspace-write",
        "-m",
        "test-model",
        "--skip-flag-check",
        "Do the card",
    ]
    assert "--json" not in argv
    claude_argv = claude_code.build_argv("p", "/tmp/demo", {"model": "test-model"})
    assert "--model" in claude_argv and "test-model" in claude_argv
    opencode_argv = opencode.build_argv("p", "/tmp/demo", {"model": "provider/test-model"})
    assert opencode_argv == ["opencode", "run", "--format", "json", "-m", "provider/test-model", "p"]


def test_build_argv_rejects_bad_input() -> None:
    with pytest.raises(ValueError):
        codex.build_argv("p", "/tmp/demo", {"permission": "yolo"})
    with pytest.raises(ValueError):
        codex.build_argv("p", "/tmp/demo", {"model": ""})
    with pytest.raises(ValueError):
        codex.build_argv("p", "/tmp/demo", {"extra_args": "not-a-list"})
    with pytest.raises(ValueError):
        codex.build_argv("-p looks-like-a-flag", "/tmp/demo")
    with pytest.raises(ValueError):
        codex.build_argv("", "/tmp/demo")
    with pytest.raises(ValueError):
        codex.build_argv("p", "")


def test_codex_parse_json_events() -> None:
    stdout = "\n".join(
        [
            json.dumps({"type": "thread.started", "thread_id": "thread-stub-1"}),
            json.dumps({"type": "turn.started"}),
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {"id": "item_1", "type": "agent_message", "text": "Fixed the widget and ran the tests."},
                }
            ),
            json.dumps(
                {
                    "type": "turn.completed",
                    "usage": {"input_tokens": 1200, "cached_input_tokens": 800, "output_tokens": 340},
                }
            ),
        ]
    )
    parsed = codex.parse(stdout, "", 0, 4.2)
    assert parsed.summary == "Fixed the widget and ran the tests."
    assert parsed.session_id == "thread-stub-1"
    assert parsed.tokens == {"input": 1200, "output": 340, "cache_read": 800}
    assert parsed.cost is None
    assert parsed.block_reason is None
    assert parsed.error_kind is None
    assert parsed.changed_files is None


def test_codex_parse_legacy_msg_events() -> None:
    stdout = "\n".join(
        [
            json.dumps({"id": "0", "msg": {"type": "session_configured", "session_id": "legacy-session-1"}}),
            json.dumps({"id": "1", "msg": {"type": "agent_message", "message": "Done with the legacy shape."}}),
        ]
    )
    parsed = codex.parse(stdout, "", 0, 1.0)
    assert parsed.session_id == "legacy-session-1"
    assert parsed.summary == "Done with the legacy shape."


def test_codex_parse_plain_text_fallback() -> None:
    parsed = codex.parse("Plain final message.\n", "", 0, 1.0)
    assert parsed.summary == "Plain final message."
    assert parsed.session_id is None
    assert parsed.warnings


def test_codex_parse_error_event_is_classified() -> None:
    stdout = json.dumps({"type": "error", "message": "Not logged in. Run codex login."}) + "\n"
    parsed = codex.parse(stdout, "", 1, 0.5)
    assert parsed.summary == ""
    assert parsed.error_kind == "auth"
    term = codex.map_exit(1, parsed, False)
    assert term.kind == "block"
    assert term.block_kind == "capability"


def test_claude_parse_result_object() -> None:
    obj = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "duration_ms": 4200,
        "num_turns": 3,
        "result": "Refactored the parser.",
        "session_id": "claude-stub-1",
        "total_cost_usd": 0.0123,
        "usage": {
            "input_tokens": 1000,
            "output_tokens": 250,
            "cache_read_input_tokens": 400,
            "cache_creation_input_tokens": 50,
        },
    }
    parsed = claude_code.parse(json.dumps(obj), "", 0, 4.2)
    assert parsed.summary == "Refactored the parser."
    assert parsed.session_id == "claude-stub-1"
    assert parsed.cost == pytest.approx(0.0123)
    assert parsed.tokens == {"input": 1000, "output": 250, "cache_read": 400, "cache_write": 50}
    assert parsed.error_kind is None


def test_claude_parse_error_result() -> None:
    obj = {
        "type": "result",
        "subtype": "error_during_execution",
        "is_error": True,
        "result": "API Error: 401 invalid api key",
        "session_id": "claude-stub-2",
    }
    parsed = claude_code.parse(json.dumps(obj), "", 1, 0.2)
    assert parsed.summary == ""
    assert parsed.session_id == "claude-stub-2"
    assert parsed.error_kind == "auth"
    term = claude_code.map_exit(1, parsed, False)
    assert term.kind == "block"
    assert term.block_kind == "capability"


def test_claude_parse_stream_json_lines() -> None:
    lines = [
        json.dumps({"type": "system", "subtype": "init", "session_id": "claude-stub-4"}),
        json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "working"}]}}),
        json.dumps(
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "result": "All done.",
                "session_id": "claude-stub-4",
                "total_cost_usd": 0.001,
            }
        ),
    ]
    parsed = claude_code.parse("\n".join(lines), "", 0, 2.0)
    assert parsed.summary == "All done."
    assert parsed.session_id == "claude-stub-4"
    assert parsed.cost == pytest.approx(0.001)


def test_claude_parse_plain_text_fallback() -> None:
    parsed = claude_code.parse("Finished from text output.", "", 0, 1.0)
    assert parsed.summary == "Finished from text output."
    assert parsed.warnings


def test_opencode_parse_json_events() -> None:
    events = [
        {"type": "step_start", "sessionID": "ses_stub_1", "part": {"type": "step-start"}},
        {"type": "text", "sessionID": "ses_stub_1", "part": {"type": "text", "text": "Looking at the router."}},
        {"type": "tool_use", "sessionID": "ses_stub_1", "part": {"type": "tool", "tool": "read"}},
        {
            "type": "step_finish",
            "sessionID": "ses_stub_1",
            "part": {
                "type": "step-finish",
                "reason": "tool-calls",
                "tokens": {"input": 300, "output": 80, "reasoning": 20, "cache": {"read": 100, "write": 10}},
                "cost": 0.0011,
            },
        },
        {"type": "step_start", "sessionID": "ses_stub_1", "part": {"type": "step-start"}},
        {
            "type": "text",
            "sessionID": "ses_stub_1",
            "part": {"type": "text", "text": "Updated the route and ran the tests."},
        },
        {
            "type": "step_finish",
            "sessionID": "ses_stub_1",
            "part": {
                "type": "step-finish",
                "reason": "stop",
                "tokens": {"input": 500, "output": 120, "reasoning": 0, "cache": {"read": 200, "write": 0}},
                "cost": 0.0022,
            },
        },
    ]
    parsed = opencode.parse("\n".join(json.dumps(event) for event in events), "", 0, 7.5)
    assert parsed.summary == "Updated the route and ran the tests."
    assert parsed.session_id == "ses_stub_1"
    assert parsed.tokens == {"input": 800, "output": 200, "reasoning": 20, "cache_read": 300, "cache_write": 10}
    assert parsed.cost == pytest.approx(0.0033)
    assert parsed.error_kind is None


def test_opencode_parse_error_event() -> None:
    events = [
        {"type": "step_start", "sessionID": "ses_stub_2", "part": {"type": "step-start"}},
        {
            "type": "error",
            "sessionID": "ses_stub_2",
            "error": {"name": "APIError", "data": {"message": "Too many requests, rate limit reached"}},
        },
    ]
    parsed = opencode.parse("\n".join(json.dumps(event) for event in events), "", 1, 0.3)
    assert parsed.error_kind == "rate_limit"
    term = opencode.map_exit(1, parsed, False)
    assert term.kind == "block"
    assert term.block_kind == "transient"
    assert "rate limit" in term.reason.lower()


def test_opencode_parse_plain_text_fallback() -> None:
    parsed = opencode.parse("Finished the migration.", "", 0, 1.0)
    assert parsed.summary == "Finished the migration."
    assert parsed.warnings


def test_block_marker_is_stripped_and_maps_to_needs_input() -> None:
    obj = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "result": "Started the refactor.\nKANBAN_BLOCK: need the schema for the export endpoint",
        "session_id": "claude-stub-3",
    }
    parsed = claude_code.parse(json.dumps(obj), "", 0, 1.0)
    assert parsed.summary == "Started the refactor."
    assert parsed.block_reason == "need the schema for the export endpoint"
    term = claude_code.map_exit(0, parsed, False, request_review=True)
    assert term.kind == "block"
    assert term.block_kind == "needs_input"
    assert term.reason == "need the schema for the export endpoint"


def test_block_marker_requires_last_line() -> None:
    parsed = codex.parse("KANBAN_BLOCK: mentioned early\nThen the real final message.", "", 0, 1.0)
    assert parsed.block_reason is None
    assert "KANBAN_BLOCK: mentioned early" in parsed.summary


@pytest.mark.parametrize("adapter", ALL_ADAPTERS)
def test_map_exit_paths(adapter) -> None:
    ok = ParsedResult(summary="All good.")
    done = adapter.map_exit(0, ok, False)
    assert done.kind == "complete"
    assert done.summary == "All good."
    assert adapter.map_exit(0, ok, False, request_review=True).kind == "request_review"

    empty = adapter.map_exit(0, ParsedResult(), False)
    assert empty.kind == "block"
    assert empty.block_kind == "transient"

    timeout = adapter.map_exit(0, ok, True)
    assert timeout.kind == "block"
    assert timeout.block_kind == "transient"
    assert "timeout" in timeout.reason

    auth = adapter.map_exit(1, ParsedResult(error_kind="auth", error_detail="401"), False)
    assert auth.block_kind == "capability"

    rate = adapter.map_exit(1, ParsedResult(error_kind="rate_limit", error_detail="429"), False)
    assert rate.block_kind == "transient"
    assert "rate" in rate.reason.lower()

    failed = adapter.map_exit(2, ParsedResult(error_detail="boom line one\nboom line two"), False)
    assert failed.kind == "block"
    assert failed.block_kind == "transient"
    assert "exit code 2" in failed.reason
    assert "boom line two" in failed.reason

    marker = adapter.map_exit(0, ParsedResult(block_reason="need a key"), False)
    assert marker.kind == "block"
    assert marker.block_kind == "needs_input"
    assert marker.reason == "need a key"


def test_parse_reports_changed_files_in_git_workspace(tmp_path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    git = ["git", "-C", str(repo)]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run(
        [*git, "-c", "user.email=stub@example.invalid", "-c", "user.name=Stub", "commit", "--allow-empty", "-q", "-m", "init"],
        check=True,
    )
    tracked = repo / "tracked.txt"
    tracked.write_text("one\n", encoding="utf-8")
    subprocess.run([*git, "add", "tracked.txt"], check=True)
    subprocess.run(
        [*git, "-c", "user.email=stub@example.invalid", "-c", "user.name=Stub", "commit", "-q", "-m", "add"],
        check=True,
    )
    tracked.write_text("two\n", encoding="utf-8")
    (repo / "new-file.txt").write_text("new\n", encoding="utf-8")
    stdout = json.dumps(
        {"type": "item.completed", "item": {"type": "agent_message", "text": "changed files"}}
    )
    parsed = codex.parse(stdout, "", 0, 1.0, workspace=str(repo))
    assert parsed.changed_files is not None
    assert sorted(parsed.changed_files) == ["new-file.txt", "tracked.txt"]


def test_parse_with_non_git_workspace_has_no_changed_files(tmp_path) -> None:
    parsed = codex.parse("done", "", 0, 1.0, workspace=str(tmp_path))
    assert parsed.changed_files is None


def test_parse_strips_control_characters() -> None:
    obj = {"type": "result", "result": "ok\x1b[31m red\x07 bell", "session_id": "s"}
    parsed = claude_code.parse(json.dumps(obj), "", 0, 1.0)
    assert "\x1b" not in parsed.summary
    assert "\x07" not in parsed.summary
    assert "red" in parsed.summary


def test_parse_caps_long_summary() -> None:
    parsed = codex.parse("x" * 20000, "", 0, 1.0)
    assert len(parsed.summary) < 20000
    assert parsed.summary.endswith("...[truncated]")
