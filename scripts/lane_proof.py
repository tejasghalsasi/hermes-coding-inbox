#!/usr/bin/env python3
"""Proof harness for the Track A external CLI worker lane (docs/LANE.md).

Creates a throwaway kanban board in a temporary HERMES_HOME, a scratch git
workspace and stub `codex` CLI scripts on PATH, then drives the real
dispatcher (`hermes_cli.kanban_db_dispatch.dispatch_once`) with the spawn_fn
built by `adapters/runner.py`. It asserts the board state after each tick:

- exit 0 with a final message: task done, run row carries summary, metadata
  (cli, exit_code, session_id, tokens, changed_files) and the log file exists;
- KANBAN_BLOCK marker: blocked kind needs_input;
- auth failure, rate limit, empty output and timeout: blocked with the
  matching block kind;
- a second tick does not spawn anything for the finished or blocked cards;
- a wrapper that dies without a terminator (dead worker pid) is reaped by
  the kernel: the run row is crashed and the card is re-queued;
- a live claim is never double-spawned.

This is not a live model run: the stub CLI proves the lane contract and the
runner wiring, not the intelligence of any CLI. The terminator is applied
through the same kanban DB functions the `hermes kanban` verbs call
(complete_task, request_review, block_task with expected_run_id); the
separate `hermes kanban` subprocess hop is not exercised here.

Run with a Python that can import hermes-agent (the Hermes runtime python),
for example:

    /home/tg/.hermes/tools/python-*-linux-x64/bin/python3 scripts/lane_proof.py

or pass --hermes-agent to point at a hermes-agent checkout.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
CANDIDATE_AGENT_DIRS = (
    Path.home() / ".hermes" / "hermes-agent",
    Path("/opt/hermes-agent"),
)
KANBAN_ENV_PREFIX = "HERMES_KANBAN_"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--hermes-agent", default=os.environ.get("HERMES_AGENT_REPO", ""),
                        help="path to a hermes-agent checkout (default: HERMES_AGENT_REPO or ~/.hermes/hermes-agent)")
    parser.add_argument("--keep", action="store_true", help="keep the temporary directory for inspection")
    return parser.parse_args()


def resolve_agent_dir(raw: str) -> Path:
    candidates = [Path(raw).expanduser()] if raw else list(CANDIDATE_AGENT_DIRS)
    for candidate in candidates:
        if (candidate / "hermes_cli" / "kanban_db.py").is_file():
            return candidate.resolve()
    raise SystemExit("could not find a hermes-agent checkout; pass --hermes-agent")


class Proof:
    def __init__(self) -> None:
        self.passed = 0
        self.failures: list[str] = []

    def check(self, name: str, condition: bool, detail: str = "") -> bool:
        if condition:
            self.passed += 1
            print(f"PASS {name}")
            return True
        message = name + (f": {detail}" if detail else "")
        self.failures.append(message)
        print(f"FAIL {message}")
        return False

    def equal(self, name: str, actual: Any, expected: Any) -> bool:
        return self.check(name, actual == expected, f"expected {expected!r}, got {actual!r}")


def write_stub(bin_dir: Path, body: str) -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    path = bin_dir / "codex"
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(0o755)
    return path


def init_workspace(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main", str(path)], check=True, capture_output=True, text=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "proof@example.invalid"], check=True, capture_output=True, text=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "Lane Proof"], check=True, capture_output=True, text=True)
    (path / "README.md").write_text("proof workspace\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(path), "add", "README.md"], check=True, capture_output=True, text=True)
    subprocess.run(["git", "-C", str(path), "commit", "-m", "init"], check=True, capture_output=True, text=True)


def main() -> int:
    args = parse_args()
    agent_dir = resolve_agent_dir(args.hermes_agent)
    sys.path.insert(0, str(REPO_ROOT))
    sys.path.insert(0, str(agent_dir))

    tmp = Path(tempfile.mkdtemp(prefix="lane-proof-"))
    hermes_home = tmp / "hermes-home"
    hermes_home.mkdir()
    for key in list(os.environ):
        if key.startswith(KANBAN_ENV_PREFIX) or key == "HERMES_HOME":
            os.environ.pop(key, None)
    os.environ["HERMES_HOME"] = str(hermes_home)
    os.environ["HERMES_KANBAN_HOME"] = str(hermes_home)
    os.environ["HERMES_KANBAN_CRASH_GRACE_SECONDS"] = "0"
    os.environ["HERMES_KANBAN_RATE_LIMIT_COOLDOWN_SECONDS"] = "0"
    base_path = os.environ.get("PATH", "")

    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_dispatch as kbd
    from adapters import runner

    kbc.init_db()
    conn = kbc.connect()
    # Test seam: `cli:codex` is a lane assignee, not a Hermes profile. The
    # production host would not have a profile for it either, so the
    # dispatcher's profile gate is set aside for the proof board.
    setattr(kbd, "_profile_exists_fn", lambda: None)

    workspace = tmp / "workspace"
    init_workspace(workspace)
    logs = tmp / "logs"
    proof = Proof()

    def use_stub(case: str, body: str) -> None:
        bin_dir = tmp / "bin" / case
        write_stub(bin_dir, body)
        os.environ["PATH"] = str(bin_dir) + os.pathsep + base_path

    def new_task(title: str) -> str:
        return kb.create_task(
            conn,
            title=title,
            body="Proof harness card body. No real work is expected.",
            assignee="cli:codex",
            workspace_kind="dir",
            workspace_path=str(workspace),
        )

    def tick(spawn_fn, **kwargs: Any):
        return kbd.dispatch_once(conn, spawn_fn=spawn_fn, ttl_seconds=600, **kwargs)

    def task_row(task_id: str):
        return conn.execute(
            "SELECT status, block_kind, block_recurrences, current_run_id FROM tasks WHERE id = ?",
            (task_id,),
        ).fetchone()

    def run_rows(task_id: str):
        return conn.execute(
            "SELECT id, outcome, summary, metadata, error FROM task_runs WHERE task_id = ? ORDER BY id",
            (task_id,),
        ).fetchall()

    def metadata_of(row) -> dict:
        raw = row["metadata"]
        return json.loads(raw) if raw else {}

    try:
        # --- exit 0, final message, changed file, tokens ---------------
        use_stub(
            "ok",
            "printf '%s\\n' \\\n"
            "'{\"type\":\"thread.started\",\"thread_id\":\"sess-ok-1\"}' \\\n"
            "'{\"type\":\"item.completed\",\"item\":{\"type\":\"agent_message\",\"text\":\"Wrote hello.txt and verified its contents.\"}}' \\\n"
            "'{\"type\":\"turn.completed\",\"usage\":{\"input_tokens\":120,\"output_tokens\":30}}'\n"
            "printf 'demo\\n' > hello.txt\n"
            "exit 0\n",
        )
        tid = new_task("Proof: ok")
        seen: list[dict] = []
        spawn = runner.make_spawn_fn(conn, "codex", log_dir=logs, on_result=seen.append)
        res = tick(spawn)
        row = task_row(tid)
        runs = run_rows(tid)
        proof.equal("ok: dispatcher spawned the card", [s[0] for s in res.spawned], [tid])
        proof.equal("ok: task status done", row["status"], "done")
        proof.equal("ok: one run row", len(runs), 1)
        if runs:
            proof.equal("ok: run outcome completed", runs[0]["outcome"], "completed")
            proof.equal("ok: run summary", runs[0]["summary"], "Wrote hello.txt and verified its contents.")
            meta = metadata_of(runs[0])
            proof.equal("ok: metadata cli", meta.get("cli"), "codex")
            proof.equal("ok: metadata exit_code", meta.get("exit_code"), 0)
            proof.equal("ok: metadata session_id", meta.get("session_id"), "sess-ok-1")
            proof.equal("ok: metadata tokens", meta.get("tokens"), {"input": 120, "output": 30})
            proof.check("ok: metadata changed_files lists hello.txt", "hello.txt" in (meta.get("changed_files") or []),
                        f"changed_files={meta.get('changed_files')!r}")
            proof.equal("ok: metadata terminator", meta.get("terminator"), "complete")
        log_path = logs / f"{tid}.log"
        proof.check("ok: log file written", log_path.is_file())
        proof.check("ok: log holds the CLI stdout", "thread.started" in log_path.read_text(encoding="utf-8") if log_path.is_file() else False)
        if seen:
            argv = seen[0]["argv"]
            proof.equal("ok: argv head", argv[:5], ["codex", "exec", "--sandbox", "workspace-write", "--json"])
            proof.check("ok: prompt envelope carries the KANBAN_BLOCK rule", "KANBAN_BLOCK:" in argv[-1])
            proof.check("ok: prompt envelope names the workspace", str(workspace) in argv[-1])

        # --- KANBAN_BLOCK marker -> blocked needs_input ----------------
        use_stub(
            "block",
            "printf '%s\\n' \\\n"
            "'{\"type\":\"thread.started\",\"thread_id\":\"sess-block-1\"}' \\\n"
            "'{\"type\":\"item.completed\",\"item\":{\"type\":\"agent_message\",\"text\":\"Need the schema doc first.\\nKANBAN_BLOCK: missing schema doc\"}}'\n"
            "exit 0\n",
        )
        tid = new_task("Proof: block marker")
        res = tick(runner.make_spawn_fn(conn, "codex", log_dir=logs))
        row = task_row(tid)
        runs = run_rows(tid)
        proof.equal("block: task status blocked", row["status"], "blocked")
        proof.equal("block: block_kind needs_input", row["block_kind"], "needs_input")
        proof.equal("block: run outcome blocked", runs[0]["outcome"] if runs else None, "blocked")
        proof.equal("block: run summary is the reason", runs[0]["summary"] if runs else None, "missing schema doc")

        # --- auth failure -> blocked capability ------------------------
        use_stub(
            "auth",
            "printf '%s\\n' 'Error: not logged in. Run codex login.' >&2\n"
            "exit 1\n",
        )
        tid = new_task("Proof: auth failure")
        tick(runner.make_spawn_fn(conn, "codex", log_dir=logs))
        row = task_row(tid)
        runs = run_rows(tid)
        proof.equal("auth: task status blocked", row["status"], "blocked")
        proof.equal("auth: block_kind capability", row["block_kind"], "capability")
        proof.check("auth: run summary mentions authentication",
                    "authentication required" in ((runs[0]["summary"] or "") if runs else ""),
                    f"summary={(runs[0]['summary'] if runs else None)!r}")

        # --- rate limit -> blocked transient ---------------------------
        use_stub(
            "ratelimit",
            "printf '%s\\n' 'HTTP 429 Too Many Requests' >&2\n"
            "exit 1\n",
        )
        tid = new_task("Proof: rate limit")
        tick(runner.make_spawn_fn(conn, "codex", log_dir=logs))
        row = task_row(tid)
        runs = run_rows(tid)
        proof.equal("rate limit: task status blocked", row["status"], "blocked")
        proof.equal("rate limit: block_kind transient", row["block_kind"], "transient")
        proof.check("rate limit: run summary mentions rate limited",
                    "rate limited" in ((runs[0]["summary"] or "") if runs else ""),
                    f"summary={(runs[0]['summary'] if runs else None)!r}")

        # --- exit 0 with no output -> blocked transient ----------------
        use_stub("empty", "exit 0\n")
        tid = new_task("Proof: empty output")
        tick(runner.make_spawn_fn(conn, "codex", log_dir=logs))
        row = task_row(tid)
        runs = run_rows(tid)
        proof.equal("empty: task status blocked", row["status"], "blocked")
        proof.equal("empty: block_kind transient", row["block_kind"], "transient")
        proof.check("empty: never completed on empty output",
                    "no parseable final message" in ((runs[0]["summary"] or "") if runs else ""),
                    f"summary={(runs[0]['summary'] if runs else None)!r}")

        # --- timeout -> blocked transient ------------------------------
        use_stub("timeout", "sleep 30\n")
        tid = new_task("Proof: timeout")
        tick(runner.make_spawn_fn(conn, "codex", log_dir=logs, timeout=0.5))
        row = task_row(tid)
        runs = run_rows(tid)
        proof.equal("timeout: task status blocked", row["status"], "blocked")
        proof.equal("timeout: block_kind transient", row["block_kind"], "transient")
        proof.check("timeout: run summary mentions the timeout",
                    "timeout" in ((runs[0]["summary"] or "") if runs else ""),
                    f"summary={(runs[0]['summary'] if runs else None)!r}")

        # --- second tick with nothing to do: no spawns, no new runs -----
        run_count_before = conn.execute("SELECT COUNT(*) FROM task_runs").fetchone()[0]
        calls: list[str] = []

        def spy_spawn(task, workspace_arg, board=None):
            calls.append(task.id)
            return None

        res = tick(spy_spawn)
        proof.equal("idle: dispatcher spawned nothing on the second tick", res.spawned, [])
        proof.equal("idle: spawn_fn was not called", calls, [])
        proof.equal("idle: no new run rows", conn.execute("SELECT COUNT(*) FROM task_runs").fetchone()[0], run_count_before)

        # --- wrapper dies without a terminator -> kernel reaps crashed --
        tid = new_task("Proof: crash backstop")

        def dead_pid_spawn(task, workspace_arg, board=None):
            proc = subprocess.Popen(["/bin/true"])
            proc.wait()
            return proc.pid

        res = tick(dead_pid_spawn)
        row = task_row(tid)
        proof.equal("crash: first tick spawned the card", [s[0] for s in res.spawned], [tid])
        proof.equal("crash: task is running after spawn", row["status"], "running")

        calls = []

        def silent_spawn(task, workspace_arg, board=None):
            calls.append(task.id)
            return None

        res = tick(silent_spawn)
        runs = run_rows(tid)
        outcomes = [r["outcome"] for r in runs]
        proof.check("crash: kernel reported the card crashed", tid in (res.crashed or []), f"crashed={res.crashed}")
        proof.equal("crash: first run row outcome crashed", outcomes[0] if outcomes else None, "crashed")
        proof.equal("crash: card was re-claimed by the tick", calls, [tid])
        proof.equal("crash: re-queued card has a second run", len(runs), 2)

        # A live claim (no pid yet) is never double-spawned on the next tick.
        res = tick(silent_spawn)
        proof.equal("crash: held claim is not double-spawned", calls, [tid])
        proof.equal("crash: third tick spawned nothing", res.spawned, [])
    finally:
        try:
            conn.close()
        except Exception:
            pass
        if args.keep:
            print(f"kept temporary directory: {tmp}")
        else:
            shutil.rmtree(tmp, ignore_errors=True)

    total = proof.passed + len(proof.failures)
    print(f"lane_proof: {proof.passed}/{total} checks passed")
    if proof.failures:
        for failure in proof.failures:
            print("  FAILED: " + failure)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
