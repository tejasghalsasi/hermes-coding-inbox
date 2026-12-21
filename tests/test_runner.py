"""Unit tests for the Track A generic runner (adapters/runner.py).

The kanban kernel is not needed here: apply_terminator is tested against a
fake kanban_db module, and the subprocess helpers use tiny shell commands.
"""

from __future__ import annotations

from pathlib import Path
import sys
import types

import pytest

from adapters import base, runner


def test_compose_prompt_carries_card_workspace_and_marker_rule() -> None:
    prompt = runner.compose_prompt("t_abc", "Fix the README", "Body text here.", "/tmp/ws")
    assert "Card: t_abc" in prompt
    assert "Title: Fix the README" in prompt
    assert "Body text here." in prompt
    assert "/tmp/ws" in prompt
    assert "KANBAN_BLOCK:" in prompt
    assert "Do not ask questions" in prompt
    assert "\u2014" not in prompt


def test_compose_prompt_without_body() -> None:
    prompt = runner.compose_prompt("t_abc", "Title", None, "/tmp/ws")
    assert "Task details:" not in prompt
    assert "/tmp/ws" in prompt


def test_build_child_env_allowlist_and_kanban_vars() -> None:
    base_env = {
        "PATH": "/usr/bin",
        "HOME": "/home/example",
        "LANG": "C.UTF-8",
        "SECRET_TOKEN": "do-not-leak",
        "ANTHROPIC_API_KEY": "do-not-leak-either",
    }
    child = runner.build_child_env(base_env, {"HERMES_KANBAN_TASK": "t_1", "IGNORED": "x"})
    assert child["PATH"] == "/usr/bin"
    assert child["HOME"] == "/home/example"
    assert child["HERMES_KANBAN_TASK"] == "t_1"
    assert "SECRET_TOKEN" not in child
    assert "ANTHROPIC_API_KEY" not in child
    assert "IGNORED" not in child


def test_kanban_env_for_task_maps_claim_fields() -> None:
    task = types.SimpleNamespace(id="t_9", current_run_id=42, claim_lock="host:123:abc")
    env = runner.kanban_env_for_task(task, "/tmp/ws", board="default", db_path="/tmp/k.db")
    assert env["HERMES_KANBAN_TASK"] == "t_9"
    assert env["HERMES_KANBAN_RUN_ID"] == "42"
    assert env["HERMES_KANBAN_CLAIM_LOCK"] == "host:123:abc"
    assert env["HERMES_KANBAN_WORKSPACE"] == "/tmp/ws"
    assert env["HERMES_KANBAN_BOARD"] == "default"
    assert env["HERMES_KANBAN_DB"] == "/tmp/k.db"


def test_write_log_caps_size_and_keeps_marker(tmp_path: Path) -> None:
    path = runner.write_log(tmp_path, "t_big", "a" * 5000, limit=1000)
    data = path.read_bytes()
    assert path.name == "t_big.log"
    assert len(data) <= 1000 + len(b"\n...[truncated]\n")
    assert b"[truncated]" in data


def test_run_cli_success() -> None:
    run = runner.run_cli(["/bin/sh", "-c", "echo hi; echo err >&2"], cwd="/", env={"PATH": "/bin:/usr/bin"}, timeout=5)
    assert run.exit_code == 0
    assert "hi" in run.stdout
    assert "err" in run.stderr
    assert run.timed_out is False
    assert run.duration >= 0


def test_run_cli_timeout_kills_process_group() -> None:
    run = runner.run_cli(["/bin/sh", "-c", "sleep 20"], cwd="/", env={"PATH": "/bin:/usr/bin"}, timeout=0.3)
    assert run.timed_out is True
    assert run.exit_code != 0
    assert run.duration < 10


def test_run_cli_missing_binary_reports_start_failure() -> None:
    run = runner.run_cli(["definitely-not-a-binary-xyz"], cwd="/", env={"PATH": "/usr/bin:/bin"}, timeout=5)
    assert run.exit_code == 127
    assert "could not start the CLI" in run.stderr


def test_build_metadata_shape() -> None:
    parsed = base.ParsedResult(session_id="s1", tokens={"input": 5}, cost=0.01, changed_files=["a.txt"])
    terminator = base.Terminator(kind=base.TERMINATOR_COMPLETE, summary="ok")
    run = runner.CliRun(stdout="ok", exit_code=0, duration=1.2345)
    meta = runner.build_metadata("codex", run, parsed, terminator)
    assert meta == {
        "cli": "codex",
        "exit_code": 0,
        "session_id": "s1",
        "duration_seconds": 1.234,
        "terminator": "complete",
        "tokens": {"input": 5},
        "cost": 0.01,
        "changed_files": ["a.txt"],
    }


class _FakeKanbanDb(types.ModuleType):
    def __init__(self) -> None:
        super().__init__("hermes_cli.kanban_db")
        self.calls: list[tuple[str, tuple, dict]] = []

    def complete_task(self, conn, task_id, **kwargs):
        self.calls.append(("complete", (conn, task_id), kwargs))
        return True

    def request_review(self, conn, task_id, **kwargs):
        self.calls.append(("request_review", (conn, task_id), kwargs))
        return True

    def block_task(self, conn, task_id, **kwargs):
        self.calls.append(("block", (conn, task_id), kwargs))
        return True


def _install_fake_kb(monkeypatch) -> _FakeKanbanDb:
    fake = _FakeKanbanDb()
    pkg = types.ModuleType("hermes_cli")
    setattr(pkg, "kanban_db", fake)
    monkeypatch.setitem(sys.modules, "hermes_cli", pkg)
    monkeypatch.setitem(sys.modules, "hermes_cli.kanban_db", fake)
    return fake


def test_apply_terminator_uses_expected_run_id(monkeypatch) -> None:
    fake = _install_fake_kb(monkeypatch)
    conn = object()

    ok = runner.apply_terminator(
        conn, "t_1", base.Terminator(kind=base.TERMINATOR_COMPLETE, summary="done"), run_id=7, metadata={"cli": "codex"}
    )
    assert ok is True
    assert fake.calls[-1][0] == "complete"
    assert fake.calls[-1][2]["expected_run_id"] == 7
    assert fake.calls[-1][2]["summary"] == "done"
    assert fake.calls[-1][2]["metadata"] == {"cli": "codex"}

    ok = runner.apply_terminator(
        conn, "t_1", base.Terminator(kind=base.TERMINATOR_REQUEST_REVIEW, summary="look"), run_id=7
    )
    assert ok is True
    assert fake.calls[-1][0] == "request_review"

    ok = runner.apply_terminator(
        conn,
        "t_1",
        base.Terminator(kind=base.TERMINATOR_BLOCK, block_kind=base.BLOCK_NEEDS_INPUT, reason="need input"),
        run_id=7,
    )
    assert ok is True
    assert fake.calls[-1][0] == "block"
    assert fake.calls[-1][2]["kind"] == "needs_input"
    assert fake.calls[-1][2]["expected_run_id"] == 7


def test_apply_terminator_rejects_unknown_kind(monkeypatch) -> None:
    _install_fake_kb(monkeypatch)
    with pytest.raises(ValueError):
        runner.apply_terminator(object(), "t_1", base.Terminator(kind="bogus"), run_id=1)


def test_make_spawn_fn_with_fake_adapter(monkeypatch, tmp_path: Path) -> None:
    """The spawn_fn composes the prompt, runs the CLI and applies the terminator."""
    fake_kb = _install_fake_kb(monkeypatch)

    calls: list[list[str]] = []

    def fake_build_argv(prompt, workspace, options=None):
        calls.append([prompt, workspace])
        return ["/bin/sh", "-c", "echo all-good"]

    def fake_parse(stdout, stderr, exit_code, duration, workspace=None):
        return base.ParsedResult(summary=stdout.strip())

    fake_adapter = types.SimpleNamespace(
        CONFIG={"harness": "codex"},
        build_argv=fake_build_argv,
        parse=fake_parse,
        map_exit=lambda code, parsed, timed_out, request_review=False: base.apply_exit_map(
            code, parsed, timed_out, request_review
        ),
    )
    seen: list[dict] = []
    spawn = runner.make_spawn_fn(
        object(), "codex", adapter=fake_adapter, log_dir=tmp_path, on_result=seen.append
    )
    task = types.SimpleNamespace(id="t_spawn", title="Title", body="Body", current_run_id=3, claim_lock="host:1:x")
    ws = tmp_path / "ws"
    ws.mkdir()
    assert spawn(task, str(ws)) is None
    assert calls and calls[0][1] == str(ws)
    assert fake_kb.calls[-1][0] == "complete"
    assert fake_kb.calls[-1][2]["expected_run_id"] == 3
    assert fake_kb.calls[-1][2]["summary"] == "all-good"
    assert fake_kb.calls[-1][2]["metadata"]["cli"] == "codex"
    assert seen and seen[0]["log_path"] == str(tmp_path / "t_spawn.log")
    assert (tmp_path / "t_spawn.log").is_file()
