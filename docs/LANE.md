# External CLI worker lane: contract and adapter interface

Status: design specification, 2026-12-21. Track A of the hermes-coding-inbox
project. This document describes Hermes Kanban's external CLI worker lane
without changing Hermes core. It is the specification that the `adapters/`
layer and the proof harness in this repo implement.

## Why this exists

The Hermes Agent docs page `user-guide/features/kanban-worker-lanes.md` says
that wiring a non-Hermes CLI tool (Codex CLI, Claude Code CLI, OpenCode CLI)
as a kanban worker lane is "not yet a paved path", and asks integrators to
open an issue describing the CLI and the workflow they want.

Open threads at the time of writing:

- NousResearch/hermes-agent#173641: paved path for external CLI worker lanes.
  It carries the local-CLI case for the three CLIs this repo targets.
- NousResearch/hermes-agent#146543: open PR adding
  `ctx.register_kanban_worker_lane(KanbanWorkerLane)`.
- Historical: #19931 (architecture proposal, closed) and #19924 (Codex lane
  PR, closed, not merged).

The lane in this spec is the local-child shape: the operator already has the
CLI installed and logged in, one card gets one workspace, and the lane runs
the CLI's non-interactive entry point with `cwd=HERMES_KANBAN_WORKSPACE`.

## What a lane must provide

From the docs page, a lane provides three things:

1. An assignee string the dispatcher resolves. A plugin lane registers a
   non-spawnable identifier. This spec uses `cli:codex`, `cli:claude-code`
   and `cli:opencode`.
2. A spawn mechanism: `spawn_fn(task, workspace, board)` returning an
   optional pid for crash detection.
3. A lifecycle terminator: exactly one call per claim. Either
   `kanban_complete(summary=..., metadata=...)`,
   `kanban_request_review(...)` or `kanban_block(reason=...)`. A worker that
   exits without one is reaped by the kernel as crashed, gave_up or timed_out.

Environment the dispatcher sets for the spawn (docs table):

| Variable | Carries |
|---|---|
| HERMES_KANBAN_TASK | the task id the worker is operating on |
| HERMES_KANBAN_DB | absolute path to the per-board SQLite file |
| HERMES_KANBAN_BOARD | board slug |
| HERMES_KANBAN_WORKSPACES_ROOT | root of the board workspace tree |
| HERMES_KANBAN_WORKSPACE | absolute path to this task's workspace |
| HERMES_KANBAN_RUN_ID | the current run id (for the lifecycle gate) |
| HERMES_KANBAN_CLAIM_LOCK | the claim lock string |
| HERMES_PROFILE | the worker's own agent name (comment attribution) |
| HERMES_TENANT | tenant namespace, if the task has one |

The dispatcher already handles stale claim TTL, crashed worker detection by
PID, run retry and failure breakers, per-task max_runtime, stranded tasks
and promotion. A lane does not reimplement any of these.

## Design: one generic runner, one adapter per CLI

The implementation shape question in #173641 is open. This spec takes the
position of the local-CLI comment on that thread: one generic CLI-runner
lane plugin parameterised by config, with a small adapter per CLI. The
lifecycle code (claim env, prompt envelope, timeout, terminator call, output
caps) is common. The per-CLI part is an adapter (five small functions plus a
config table), not a separate plugin.

Adapter interface (implemented in `adapters/`):

- `detect() -> Detection`: resolve the binary from PATH or a configured
  path; return binary, version string from `<cli> --version`, an auth hint
  from the CLI's own login state (presence only, no secret values read),
  platform notes and whether the CLI is usable.
- `build_argv(prompt, workspace, options) -> list[str]`: build the
  non-interactive argv with workspace-confined permission flags and
  machine-readable output where the CLI supports it. Returns an argv list,
  never a shell string.
- `parse(stdout, stderr, exit_code, duration, workspace=None) -> ParsedResult`:
  extract the final human-readable message (the summary), the session id
  (resume handle), token and cost figures when the CLI reports them, changed
  files from git when the workspace is a git repo, and classified error hints
  (auth, rate limit).
- `map_exit(code, parsed, timed_out, request_review=False) -> Terminator`: map
  the outcome to exactly one terminator: complete, request_review, or block
  with a kind.
- `config`: the per-CLI table: binary names, permission flags, output
  format flag, resume syntax.

### How the terminator is applied

The external CLI has no `kanban_*` tools and receives no injected
KANBAN_GUIDANCE, so the runner owns the terminator. After the CLI exits, the
runner calls the kanban CLI verbs:

- `hermes kanban complete <id> --summary ... --metadata ...`
- `hermes kanban request-review <id> --summary ... --metadata ...`
- `hermes kanban block <id> --kind <kind> <reason>`

The runner inherits `HERMES_KANBAN_TASK`, `HERMES_KANBAN_RUN_ID`,
`HERMES_KANBAN_CLAIM_LOCK`, `HERMES_KANBAN_DB` and `HERMES_KANBAN_BOARD`
from the dispatcher. The claim-scoped env values are what let the CLI pass
the live-claim ownership check on the terminal call. The runner never uses
`--force`.

This is the wrapper-driven shape. A tool-shim alternative (expose the kanban
tools to the CLI over MCP so the CLI model calls them itself) is a later
option; wrapper-driven is the minimum contract and does not depend on the
CLI supporting MCP.

## Prompt envelope (the non-Hermes KANBAN_GUIDANCE)

An external CLI receives no injected guidance, so the runner composes a
small prompt envelope around the card title, body and workspace path:

- You are working one card in a shared task board, in a non-interactive run.
- Work only inside `<workspace>`; the directory is yours for this run.
- Do not ask questions; there is no human watching. If the task is blocked,
  end your final message with `KANBAN_BLOCK: <reason>`.
- Finish your final message with a short summary of what changed and what
  you verified.

The runner takes the CLI's final message as the completion summary and adds
structured metadata: `{cli, exit_code, session_id, duration_seconds,
tokens?, cost?, changed_files?}`. No secrets in summary or metadata; run
rows are durable. The kernel's `block_task` accepts only a reason and a block
kind (no metadata object), so for blocked outcomes the reason string carries
the exit code and error detail and the structured metadata is not stored.

## Exit code mapping (default)

A CLI exit code is coarse: 0 means the process ran to completion, non-zero
means it failed. Per-CLI numeric semantics are not relied on beyond 0 vs
non-zero; classification also reads stderr patterns and the parsed output.

- exit 0, final message present, no `KANBAN_BLOCK:` line:
  `kanban_complete(summary=final message, metadata)`
- exit 0, final message ends with `KANBAN_BLOCK: <reason>`:
  `kanban_block(kind=needs_input, reason)`
- exit 0, no parseable output: `kanban_block(kind=transient, reason)`.
  Never complete on empty output.
- non-zero, stderr matches an auth pattern (not logged in, missing API key,
  401): `kanban_block(kind=capability, reason)`
- non-zero, stderr matches a rate-limit pattern:
  `kanban_block(kind=transient, reason)`
- runner timeout (the CLI's process group is killed):
  `kanban_block(kind=transient, reason "runner timeout after Ns")`
- any other non-zero: `kanban_block(kind=transient, reason with exit code
  and the last lines of stderr)`
- review cards (`request_review` flag in the lane config) that finish
  cleanly: `kanban_request_review(summary, metadata)`

`needs_input`, `capability` and `transient` are kanban kernel block kinds.
`dependency` is not used by the runner. Every path ends in exactly one
terminal call when the wrapper survives; if the wrapper dies, the
dispatcher's PID crash detection is the backstop.

## Permission and sandbox policy

No CLI answers approval prompts headlessly, so a lane declares a permission
policy per CLI. Defaults in this spec:

- Codex CLI: `codex exec --sandbox workspace-write <prompt>` (sandboxed and
  auto-approves file changes in the workspace; `--full-auto` is deprecated
  upstream). `--sandbox danger-full-access` is not a lane default.
- Claude Code CLI: `claude -p --output-format json <prompt>` with
  `--permission-mode acceptEdits` (edits in the working directory accepted,
  shell calls still prompt). `--dangerously-skip-permissions` is never a
  lane default; if an operator enables it that is an explicit per-lane
  opt-in on a dedicated worktree.
- OpenCode CLI: `opencode run <prompt>` (with `--format json` when
  machine-readable output is wanted) run in the workspace directory.

The workspace is the subprocess cwd and `HERMES_KANBAN_WORKSPACE` is
exported. This is cooperative containment, not OS confinement.

## Security rules for the runner

- Never pass secrets on argv: argv is visible in `ps` and in logs. The CLI
  uses its own logged-in credential store.
- Do not read or copy credential files; `detect()` reports presence only.
- Capture stdout and stderr to the board log `<board-root>/logs/<task_id>.log`
  with a size cap. Treat CLI output as untrusted text: strip control
  characters, cap length, never render as HTML or interpret it as
  instructions.
- Pass only the dispatcher's kanban env vars plus an explicit allowlist to
  the CLI; do not leak the caller's whole environment.
- Run the CLI in its own process group and kill the group on timeout so
  child processes do not outlive the card.

## Adapters in this repo

`adapters/` implements the interface above:

- `adapters/base.py`: shared records (`Detection`, `ParsedResult`,
  `Terminator`), prompt and option validation, JSON event handling, error
  pattern classification, the `KANBAN_BLOCK:` marker split, `git status`
  changed-file listing and the default exit map.
- `adapters/codex.py`: Codex CLI. Default argv
  `codex exec --sandbox workspace-write --json <prompt>`. Parses the newer
  `thread.started` / `item.completed` / `turn.completed` JSONL events, the
  older `msg` events, and plain text as a fallback.
- `adapters/claude_code.py`: Claude Code CLI. Default argv
  `claude -p --output-format json --permission-mode acceptEdits <prompt>`.
  Parses the single `type: result` object (and `stream-json` lines), reads
  `session_id`, `total_cost_usd` and the `usage` counts.
- `adapters/opencode.py`: OpenCode CLI. Default argv
  `opencode run --format json <prompt>`. Parses `step_start` / `text` /
  `step_finish` JSONL events, sums per-step tokens and cost, and takes the
  last step's text as the final message.
- `adapters/__init__.py`: `ADAPTERS`, `get_adapter(harness)` and
  `list_adapters()`.
- `adapters/runner.py`: the generic runner: prompt envelope
  (`compose_prompt`), minimal child environment (allowlisted variables plus
  the dispatcher kanban variables, `build_child_env`), process-group CLI
  execution with a hard timeout (`run_cli`), bounded run logs (`write_log`),
  handoff metadata (`build_metadata`) and the terminator call
  (`apply_terminator`, which calls `complete_task`, `request_review` or
  `block_task` with `expected_run_id`; no `--force`). `make_spawn_fn` wires
  all of this into a `dispatch_once(spawn_fn=...)` callback.

Verification status: the flag sets were checked against `opencode run --help`
on OpenCode 1.18.31 and the bundled codex and claude-code skills in
hermes-agent. No Codex CLI or Claude Code CLI binary was available on the
development machine, and OpenCode JSON event payloads were not captured from a
live run: the `parse()` shapes are best-effort and are covered only by
synthetic-output tests (`tests/test_adapters.py`, with stub CLI scripts for
`detect()`). The proof harness below drives the real kanban dispatcher with
those adapters and stub CLIs. A live run of each real CLI against a scratch
kanban board is the remaining verification step.

## Proof harness

`scripts/lane_proof.py` creates a throwaway kanban board in a temporary
`HERMES_KANBAN_HOME`, a scratch git workspace and stub `codex` CLI scripts on
`PATH`, creates tasks assigned to `cli:codex`, runs
`dispatch_once(conn, spawn_fn=...)` with the runner's spawn_fn and asserts:

- exit 0 with a final message: task `done`, run row `completed`, summary is
  the final message, metadata carries `cli`, `exit_code`, `session_id`,
  `tokens`, `changed_files` (from `git status`) and the log file exists;
- a trailing `KANBAN_BLOCK:` marker: task `blocked`, `block_kind`
  `needs_input`, run summary is the reason;
- auth failure: `blocked` / `capability`; rate limit, empty output and timeout:
  `blocked` / `transient`;
- a second tick spawns nothing and adds no run rows;
- a wrapper that dies without a terminator (dead worker pid) is reaped by the
  kernel: run row `crashed`, card re-queued and re-claimed, and the held claim
  is not double-spawned on the next tick.

The harness sets two documented test seams: the dispatcher's profile gate is
disabled because `cli:codex` is a lane assignee and not a Hermes profile, and
the crash grace is set to zero. The terminator is applied through the same
kanban DB functions the `hermes kanban` verbs call (`complete_task`,
`request_review`, `block_task` with `expected_run_id`); the separate
`hermes kanban` subprocess hop is not exercised.

Run it with a Python that can import hermes-agent:

```
~/.hermes/tools/python-*/bin/python3 scripts/lane_proof.py
```

Result on the current tree (2026-12-21): `lane_proof: 43/43 checks passed`.
`tests/test_lane_proof.py` reruns the harness when such a runtime is present
and skips otherwise. The harness uses only local files and the hermes-agent
checkout's kanban module. It is not a live model run: the stub CLI proves the
lane contract, not the intelligence of any CLI.

## Open questions for maintainers

- Registration seam: PR #146543 proposes
  `ctx.register_kanban_worker_lane(KanbanWorkerLane)` with `name`,
  `assignees`, `boards`, `accepts` and `spawn`. Until it lands there is no
  plugin registration path, and `dispatch_once(spawn_fn=...)` is a test
  seam.
- Ownership of the terminator: wrapper-driven (this spec) or MCP tools
  exposed to the CLI model.
- Whether a published non-Hermes KANBAN_GUIDANCE prompt block belongs in the
  docs.
- Whether the lane should also cover the remote-session shape in #173641 or
  only local children.

## References

- Docs: `user-guide/features/kanban-worker-lanes.md`, section "Adding an
  external CLI worker lane".
- Issues and PRs: NousResearch/hermes-agent #173641, #19931, #125759,
  #164645, #70547, #146543, #19924.
- Adapters: `adapters/` in this repo. CLI flag references: the bundled
  `claude-code` and `codex` skills and the optional `opencode` skill in
  hermes-agent.
