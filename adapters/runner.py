"""Generic runner for the Track A external CLI worker lane (docs/LANE.md).

One adapter per CLI, one runner for the lifecycle: compose the prompt
envelope, run the CLI in its own process group with a minimal environment,
parse the output with the adapter, map the outcome to exactly one terminator
and apply it to the task board with the claim-scoped run id.

The kanban kernel is imported lazily so this module stays importable without
hermes-agent installed (the adapter unit tests do not need it).
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import signal
import subprocess
import time
from typing import Any, Callable, Mapping

from . import base, get_adapter

DEFAULT_TIMEOUT_SECONDS = 900
MAX_LOG_BYTES = 512 * 1024

# Environment copied from the caller to the CLI child. Everything else,
# including any credentials in the caller's environment, is dropped: the CLI
# uses its own login store.
CHILD_ENV_ALLOWLIST = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "LANG",
    "LC_ALL",
    "TMPDIR",
    "TERM",
    "SHELL",
)

# The dispatcher variables named in docs/LANE.md that the runner passes to
# the CLI (and that the terminator call needs for the live-claim check).
KANBAN_ENV_VARS = (
    "HERMES_KANBAN_TASK",
    "HERMES_KANBAN_RUN_ID",
    "HERMES_KANBAN_CLAIM_LOCK",
    "HERMES_KANBAN_DB",
    "HERMES_KANBAN_BOARD",
    "HERMES_KANBAN_WORKSPACE",
    "HERMES_KANBAN_WORKSPACES_ROOT",
    "HERMES_PROFILE",
    "HERMES_TENANT",
)


@dataclass
class CliRun:
    """Raw outcome of one CLI subprocess."""

    stdout: str = ""
    stderr: str = ""
    exit_code: int = 0
    duration: float = 0.0
    timed_out: bool = False


def compose_prompt(task_id: str, title: str, body: str | None, workspace: str) -> str:
    """Build the prompt envelope described in docs/LANE.md.

    The external CLI receives no injected KANBAN_GUIDANCE, so the envelope
    carries the card, the workspace boundary, the no-questions rule and the
    KANBAN_BLOCK marker convention.
    """
    lines = [
        "You are working one card in a shared task board, in a non-interactive run.",
        f"Card: {task_id}",
        f"Title: {title}",
        "",
        "Work only inside this workspace; the directory is yours for this run:",
        workspace,
    ]
    if body and body.strip():
        lines += ["", "Task details:", body.strip()]
    lines += [
        "",
        "Do not ask questions; there is no human watching. If the task is blocked,",
        "end your final message with a line: KANBAN_BLOCK: <reason>",
        "Finish your final message with a short summary of what changed and what you verified.",
    ]
    return "\n".join(lines)


def build_child_env(base_env: Mapping[str, str], kanban_env: Mapping[str, str]) -> dict[str, str]:
    """Return the minimal environment for the CLI child process.

    Only the allowlisted names from the caller environment are copied, plus
    the explicit kanban variables. No other variable (and no secret) leaks.
    """
    env: dict[str, str] = {}
    for name in CHILD_ENV_ALLOWLIST:
        value = base_env.get(name)
        if value is not None:
            env[name] = value
    for name in KANBAN_ENV_VARS:
        value = kanban_env.get(name)
        if value is not None:
            env[name] = str(value)
    return env


def kanban_env_for_task(task: Any, workspace: str, board: str | None = None, db_path: str | None = None) -> dict[str, str]:
    """Map a claimed kanban task to the dispatcher env table in docs/LANE.md."""
    env = {
        "HERMES_KANBAN_TASK": task.id,
        "HERMES_KANBAN_WORKSPACE": workspace,
    }
    run_id = getattr(task, "current_run_id", None)
    if run_id is not None:
        env["HERMES_KANBAN_RUN_ID"] = str(run_id)
    claim_lock = getattr(task, "claim_lock", None)
    if claim_lock:
        env["HERMES_KANBAN_CLAIM_LOCK"] = claim_lock
    if board:
        env["HERMES_KANBAN_BOARD"] = board
    if db_path:
        env["HERMES_KANBAN_DB"] = db_path
    return env


def write_log(log_dir: str | os.PathLike[str], task_id: str, text: str, limit: int = MAX_LOG_BYTES) -> Path:
    """Write the CLI output for one run to <log_dir>/<task_id>.log with a byte cap."""
    root = Path(log_dir)
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{task_id}.log"
    data = text.encode("utf-8", errors="replace")
    if len(data) > limit:
        marker = b"\n...[truncated]\n"
        data = data[: max(limit - len(marker), 0)] + marker
    path.write_bytes(data)
    return path


def run_cli(
    argv: list[str],
    *,
    cwd: str,
    env: Mapping[str, str],
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> CliRun:
    """Run one CLI invocation in its own process group with a hard timeout.

    On timeout the whole process group is killed so child processes do not
    outlive the card. Output is decoded as text with replacement characters.
    """
    started = time.monotonic()
    try:
        proc = subprocess.Popen(
            argv,
            cwd=cwd,
            env=dict(env),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            start_new_session=True,
        )
    except OSError as exc:
        return CliRun(
            stderr=f"could not start the CLI: {exc.__class__.__name__}: {exc}",
            exit_code=127,
            duration=time.monotonic() - started,
        )
    timed_out = False
    try:
        stdout, stderr = proc.communicate(timeout=max(timeout, 0.01))
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            proc.kill()
        try:
            stdout, stderr = proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            stdout, stderr = "", ""
    return CliRun(
        stdout=stdout or "",
        stderr=stderr or "",
        exit_code=proc.returncode if proc.returncode is not None else -1,
        duration=time.monotonic() - started,
        timed_out=timed_out,
    )


def build_metadata(harness: str, run: CliRun, parsed: base.ParsedResult, terminator: base.Terminator) -> dict[str, Any]:
    """Structured handoff metadata from docs/LANE.md."""
    metadata: dict[str, Any] = {
        "cli": harness,
        "exit_code": int(run.exit_code),
        "session_id": parsed.session_id,
        "duration_seconds": round(run.duration, 3),
        "terminator": terminator.kind,
    }
    if run.timed_out:
        metadata["timed_out"] = True
    if parsed.tokens:
        metadata["tokens"] = dict(parsed.tokens)
    if parsed.cost is not None:
        metadata["cost"] = parsed.cost
    if parsed.changed_files is not None:
        metadata["changed_files"] = list(parsed.changed_files)
    return metadata


def apply_terminator(
    conn: Any,
    task_id: str,
    terminator: base.Terminator,
    *,
    run_id: int | None,
    metadata: Mapping[str, Any] | None = None,
) -> bool:
    """Apply exactly one terminator through the kanban DB layer.

    These are the same functions the `hermes kanban complete`,
    `request-review` and `block` CLI verbs call. The claim-scoped run id is
    passed as ``expected_run_id`` so the live-claim ownership check passes
    without --force.
    """
    from hermes_cli import kanban_db as kb

    if terminator.kind == base.TERMINATOR_COMPLETE:
        return bool(
            kb.complete_task(
                conn,
                task_id,
                summary=terminator.summary,
                metadata=dict(metadata) if metadata is not None else None,
                expected_run_id=run_id,
            )
        )
    if terminator.kind == base.TERMINATOR_REQUEST_REVIEW:
        return bool(
            kb.request_review(
                conn,
                task_id,
                summary=terminator.summary,
                metadata=dict(metadata) if metadata is not None else None,
                expected_run_id=run_id,
            )
        )
    if terminator.kind == base.TERMINATOR_BLOCK:
        return bool(
            kb.block_task(
                conn,
                task_id,
                reason=terminator.reason,
                kind=terminator.block_kind,
                expected_run_id=run_id,
            )
        )
    raise ValueError(f"unknown terminator kind: {terminator.kind!r}")


def make_spawn_fn(
    conn: Any,
    harness: str,
    *,
    binary: str | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    options: Mapping[str, Any] | None = None,
    request_review: bool = False,
    log_dir: str | os.PathLike[str] | None = None,
    adapter: Any = None,
    on_result: Callable[[dict[str, Any]], None] | None = None,
) -> Callable[..., None]:
    """Build a synchronous spawn_fn for dispatch_once(spawn_fn=...).

    In the proof harness the CLI runs inline inside spawn_fn: the run is
    bounded by its timeout and the terminator is applied before spawn_fn
    returns. A production lane would launch this wrapper as a separate
    process and return its pid; the contract is the same.
    """

    def spawn_fn(task: Any, workspace: str, board: str | None = None) -> None:
        mod = adapter or get_adapter(harness)
        prompt = compose_prompt(task.id, task.title, task.body, workspace)
        argv = mod.build_argv(prompt, workspace, options)
        if binary:
            argv = [binary, *argv[1:]]
        child_env = build_child_env(os.environ, kanban_env_for_task(task, workspace, board))
        run = run_cli(argv, cwd=workspace, env=child_env, timeout=timeout)
        parsed = mod.parse(run.stdout, run.stderr, run.exit_code, run.duration, workspace=workspace)
        terminator = mod.map_exit(run.exit_code, parsed, run.timed_out, request_review)
        metadata = build_metadata(mod.CONFIG["harness"], run, parsed, terminator)
        log_path = None
        if log_dir is not None:
            log_text = run.stdout + (("\n[stderr]\n" + run.stderr) if run.stderr else "")
            log_path = str(write_log(log_dir, task.id, log_text))
        applied = apply_terminator(conn, task.id, terminator, run_id=getattr(task, "current_run_id", None), metadata=metadata)
        if not applied:
            raise RuntimeError(f"terminator {terminator.kind} was not applied for task {task.id}")
        if on_result is not None:
            on_result(
                {
                    "task_id": task.id,
                    "harness": mod.CONFIG["harness"],
                    "argv": list(argv),
                    "terminator": terminator.to_dict(),
                    "metadata": metadata,
                    "log_path": log_path,
                    "warnings": list(parsed.warnings),
                }
            )
        return None

    return spawn_fn
