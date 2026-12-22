# hermes-coding-inbox

One inbox for the coding-agent CLIs already installed on your machine.

A working machine usually has more than one coding agent on it: Codex CLI, Claude
Code CLI and OpenCode each keep their own local session history. "What did Codex
do last night, is that Claude session still running, how do I get back to that
OpenCode session" has no single place to look. This plugin adds one.

Hermes Agent gains two tools and a slash command. Hermes Desktop gains a Coding
Inbox page with a session list, filters and a transcript viewer. Both halves read
the same normalized records from the same local session stores.

The plugin is read-only. It never starts a coding CLI, never writes to a session
store, never edits a transcript, and makes no network requests of its own.

## What you get

Agent half:

- `coding_sessions` tool: list normalized sessions across Codex CLI, Claude Code
  CLI and OpenCode, newest activity first, with filters for harness, inferred
  state and free-text query.
- `coding_session_read` tool: read one session's transcript as plain text, with
  turn and character caps.
- `/coding` slash command: `/coding` lists sessions, `/coding read <harness>
  <session-id>` prints a transcript, `/coding help` shows usage.

Desktop half:

- A full page at `/coding-inbox` in Hermes Desktop, reachable from a sidebar
  row ("Coding Inbox") and the command palette (`coding-inbox.open`).
- Store availability badges, a search field, harness and state filters, an
  "Include ended" switch, keyboard row navigation (ArrowUp / ArrowDown), a
  detail pane with plain-text turns, the resume command with a copy button, and
  loading, empty and error states.
- Backed by the plugin's own read-only routes under
  `/api/plugins/hermes-coding-inbox/`:

  - `GET /status` - harness availability and limits
  - `GET /sessions` - same query parameters and response envelope as the
    `coding_sessions` tool
  - `GET /sessions/{harness}/{session_id}` - same envelope as
    `coding_session_read`

  Error mapping: 400 `invalid_arguments`, 404 `not_found`, 422 `unreadable`, 500
  `read_failed`.

## Install

Requirements: Hermes Agent 0.21.5 or newer, Python 3.10 or newer.

```
hermes plugins install tejasghalsasi/hermes-coding-inbox --ref <40-character-commit-sha> --enable
hermes plugins doctor hermes-coding-inbox
```

Pin `--ref` to a full commit SHA so an install is reproducible. Restart the
Hermes gateway (and Hermes Desktop if you use it) so the plugin's tools, command
and routes load.

Hermes Desktop users: the desktop half of this unified package is opt-in. In
the desktop app open Hermes Market > Plugins, search for "coding" and switch
Coding Inbox from Off to On. The Coding Inbox row appears in the sidebar right
away. The toggle is one-time; it survives restarts.

The browser-hosted Hermes Webapp serves the same workspace and keeps its
plugin decisions per browser profile. Enable Coding Inbox there once as well:
Hermes Market > Plugins, Installed, switch Coding Inbox from Off to On.

Verify after restart:

- `hermes plugins list` shows `hermes-coding-inbox` enabled.
- `/coding help` in a chat session prints the command usage.
- Ask the agent "list my coding sessions" and it calls `coding_sessions`.
- In Hermes Desktop, the Coding Inbox sidebar row opens the page and lists
  your sessions.

Remove:

```
hermes plugins remove hermes-coding-inbox
```

Removal deletes the plugin code only. It never touches the coding-agent session
stores.

## Data sources

| Harness | Store (read-only) | Path override | Resume command |
| --- | --- | --- | --- |
| Codex CLI | `~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl` and `.jsonl.zst` | `HERMES_CODING_INBOX_CODEX_DIR` | `codex resume <id>` |
| Claude Code | `~/.claude/projects/<project>/<uuid>.jsonl` | `HERMES_CODING_INBOX_CLAUDE_DIR` | `claude --resume <id>` |
| OpenCode | `~/.local/share/opencode/opencode.db` (sqlite) | `HERMES_CODING_INBOX_OPENCODE_DB` | `opencode --session <id>` |

The path overrides exist for tests and non-standard installs. All three readers
return an empty list when a store is absent; a broken store never hides the
other two.

## Compatibility matrix

`Verified` means that exact check was run on the current tree; it does not mean
the surface was exercised against live CLI sessions. `Not tested` means no check
was run, not that the surface is known broken.

| Surface | Version tested | Linux | macOS | Windows |
| --- | --- | --- | --- | --- |
| Hermes Agent plugin (tools, `/coding`, dashboard routes) | Hermes Agent 1.0.3, Python 3.12 | Verified: isolated `hermes plugins install` at a pinned SHA, doctor OK (2 tools, 0 hooks), both tools and `/coding` exercised through the real plugin loader, dashboard routes over HTTP | Not tested | Not tested |
| Hermes Desktop page | Hermes Desktop 1.0.3 (local source build, Electron) | Verified: page opened live from the packaged app on a virtual display, list and detail views read synthetic fixture sessions | Not tested | Not tested |
| Hermes Webapp page | Hermes Agent 1.0.3 Webapp, Chrome 158 (headless) | Verified: Webapp served from an isolated home, page opened in Chrome from the one-use launch link, enabled in Hermes Market > Plugins, sidebar row, list and detail views read the synthetic fixture sessions | Not tested | Not tested |
| OpenCode reader | sqlite schema of OpenCode 1.18.31 | Verified against synthetic fixtures built with that schema; columns read through `PRAGMA table_info`, top-level sessions only | Not tested (same home path) | Not tested (store path not handled) |
| Codex CLI reader | rollout JSONL, plain and `.zst`; fixture records `cli_version` 0.50.0, no version gate | Verified against synthetic rollout events and a `.zst` fixture; `.zst` uses the optional `zstandard` module, else the `zstd` CLI | Not tested (same home path) | Not tested (store path not handled) |
| Claude Code reader | documented `~/.claude/projects` JSONL layout; no CLI version tested | Best-effort: synthetic fixtures only, no real Claude Code store was available at build time | Not tested | Not tested |
| Track A adapters and proof harness | stub CLIs against the real kanban dispatcher | Verified: 43/43 proof checks; detectors, parsers and exit maps covered by tests with stub CLIs and synthetic output, not a live CLI run | Not tested | Not tested |

The plugin requires Hermes Agent 0.21.5 or newer (agent tools, slash command,
dashboard plugin routes, desktop plugin SDK). The package is pure Python plus
one desktop JS file; there are no compiled dependencies.

## Architecture

```mermaid
flowchart LR
    subgraph stores["Local session stores (read-only)"]
        C["~/.codex/sessions"]
        K["~/.claude/projects"]
        O["~/.local/share/opencode/opencode.db"]
    end

    R["hermes_coding_inbox<br/>readers -> normalized SessionRecord"]
    T["tools.py<br/>coding_sessions / coding_session_read"]
    Q["commands.py<br/>/coding"]
    A["dashboard/plugin_api.py<br/>GET /status /sessions /sessions/{harness}/{id}"]
    D["desktop/plugin.js<br/>Coding Inbox page"]

    stores --> R
    R --> T
    R --> Q
    R --> A
    A --> D
```

The pieces:

- `hermes_coding_inbox/models.py`: the normalized `SessionRecord` (id, harness,
  cwd, title, state, state_basis, last_activity, last_message, cost, tokens,
  resume_cmd, source), text sanitizing, previews, ISO time helpers and the state
  vocabulary.
- `hermes_coding_inbox/readers/`: one reader per harness (`codex.py`,
  `claude_code.py`, `opencode.py`) plus `collect()` which merges and sorts
  records and isolates per-store failures.
- `hermes_coding_inbox/transcript.py`: per-harness transcript reader that returns
  sanitized, capped plain-text turns and raises `TranscriptUnreadable` for a
  corrupt store.
- `hermes_coding_inbox/tools.py`: tool schemas and handlers. Both handlers return
  a JSON envelope with `ok`, data or `error.code`, `state_source` and an
  untrusted-text note.
- `hermes_coding_inbox/commands.py`: the `/coding` command.
- `hermes_coding_inbox/plugin.py`: single `register(ctx)` entry point that
  registers the two tools (toolset `coding_inbox`) and the command.
- `dashboard/plugin_api.py` and `dashboard/manifest.json`: the desktop page's
  backend routes. Handlers reuse the agent tool handlers, so validation and
  envelopes cannot drift between the agent and desktop surfaces.
- `desktop/plugin.js`: the Hermes Desktop page. It imports only
  `@hermes/plugin-sdk`, `react` and `react/jsx-runtime`, and every request goes
  through `ctx.rest` to this plugin's own routes.

### Track A: external CLI worker lane

The repo also carries the specification for running Codex CLI, Claude Code CLI
and OpenCode CLI as Hermes Kanban worker lanes: one generic runner
parameterised by config, with one small adapter per CLI (detect, argv, parse,
exit map) and a proof harness. See [docs/LANE.md](docs/LANE.md) for the
contract, the prompt envelope, the exit-code mapping and the open questions.
The adapters under `adapters/` implement that interface for all three CLIs,
with shared helpers in `adapters/base.py` and tests in
`tests/test_adapters.py`. `adapters/runner.py` is the generic runner that
composes the prompt envelope, runs the CLI with a minimal environment and a
timeout, and applies the terminator with the claim-scoped run id.
`scripts/lane_proof.py` drives the real kanban dispatcher (`dispatch_once`)
against a scratch board with stub CLIs and asserts the board state, the run
metadata and the crash backstop: `43/43 checks passed` on the current tree.
It needs a Python that can import hermes-agent and is not a live model run.

## Status model

Session state is inferred from the local store. It is not an authoritative
runtime status: Hermes does not query a running process or a control socket.
Every record carries `state_source: inferred_from_local_store` and a
`state_basis` string that says why the state was chosen, and the desktop page
shows that basis.

- `active`: the store was updated within the last 300 seconds and records no
  explicit end.
- `waiting`: an unmatched tool call (a call with no matching output/result) and
  activity within the same 300 second window.
- `idle`: not ended. Includes an unmatched tool call older than the window and a
  session with no recent activity.
- `ended`: the store records an explicit end: Codex `task_complete`, or an
  OpenCode archived session.
- `unknown`: no timestamp, or nothing parseable.

## Privacy and security model

- Read-only by construction: readers open stores read-only and never write,
  rename or lock them. The inbox plugin never starts a coding CLI and never
  sends a resume command; it only shows the command for you to copy.
- Transcripts are untrusted input. Text is stripped of C0/C1 control characters
  (except newline and tab) and of Unicode bidi and zero-width format controls,
  truncated to documented caps, and always rendered as plain text. The desktop
  page passes turns as React text children and never uses HTML injection,
  `eval` or `dangerouslySetInnerHTML`.
- The readers and the dashboard backend make no network calls.
- Agent tool calls do send transcript text into your model context. When the
  agent calls `coding_session_read` (or you run `/coding read` in a session the
  agent processes), the returned turns go to whatever model provider Hermes is
  configured to use, which may be remote. Nothing leaves the machine unless you
  or the agent read it. Safeguards:

  - default limits: 15 sessions per list, 60 turns and 20000 characters per
    read; absolute caps 50 sessions, 400 turns, 60000 characters;
  - when a transcript is truncated, the most recent turns are returned and the
    response says so;
  - `include_tools` can be set to false to omit tool call and tool result
    payloads;
  - list previews are sanitized and capped: titles at 80 characters, the
    last-message snippet at 600 characters.

- No credentials, environment variables or tokens are read, stored or logged.
  The inbox plugin reads only the three store path overrides listed above. A
  fully unreadable transcript is reported in `errors` (the page shows it as
  `Some stores could not be read: ...`) instead of disappearing.
- Cost is an estimate, not a bill: the `cost` value is whatever the CLI store
  recorded. Tool responses carry `cost_note` and the shared note says so; the
  desktop page shows it as `~$0.42` with a "reported by the CLI store, not a
  billing figure" label. The plugin never computes prices from tokens.
- Track A is separate from the inbox plugin: `adapters/` and
  `scripts/lane_proof.py` implement the Kanban worker-lane runner and
  therefore spawn an external coding CLI for a card, passing the card prompt
  to that CLI and its model provider. The runner passes an allowlisted
  environment; the adapters check auth environment variable names only, never
  their values; logs are bounded. See [docs/LANE.md](docs/LANE.md).
- All test fixtures are synthetic: invented ids, `/tmp/demo` paths, invented
  messages and costs. No real transcripts are in this repository.

## Testing

The test suite runs against synthetic fixture stores in `tests/fixtures` plus
larger stores generated in temporary directories, so the repository stays small.

```
python3 -m venv .venv
.venv/bin/pip install pytest fastapi httpx
.venv/bin/python -m pytest tests -q
hermes plugins doctor . --ci
```

Actual results on the current tree (Linux, Python 3.12): `98 passed` and
`Plugin Doctor: OK` with 2 tools and 0 hooks registered.

Test files: `test_package.py` (2), `test_readers.py` (9), `test_tools.py` (14),
`test_fixtures.py` (11), `test_dashboard_api.py` (7), `test_desktop_plugin.py`
(2), `test_docs.py` (6), `test_adapters.py` (34), `test_runner.py` (12),
`test_lane_proof.py` (1). The desktop tests are a
source contract check (allowed imports, no em dash, no `innerHTML`, `eval` or
`require`) and a Node 22 smoke test that imports `desktop/plugin.js` against
stubbed `@hermes/plugin-sdk` and `react` modules, runs `register()`, runs the
page component and checks the pure helpers. The Node test is skipped when
`node` is not installed. The smoke test is not a live Hermes Desktop check.
The adapter tests (Track A) use stub CLI shell scripts on a temporary PATH for
`detect()` and synthetic JSON events for `parse()`; they are not a live run of
Codex CLI, Claude Code CLI or OpenCode. The runner tests cover the prompt
envelope, the child environment allowlist, timeout handling and the terminator
mapping against a fake kanban module. `test_lane_proof.py` reruns
`scripts/lane_proof.py` against the real kanban dispatcher when a hermes-agent
runtime is present and skips otherwise; it is a stub-CLI contract test, not a
live model run.

Coverage includes: loading, empty, error, unavailable CLI, corrupted session,
large transcript, stale session, state boundaries, control-character stripping,
truncation caps, and the 400/404/422/500 route statuses.

## Screenshots and demo

All images were captured from the packaged Hermes Desktop app on Linux reading
three synthetic fixture sessions. The data is invented; no real transcripts or
personal information appear. Nothing here is a mockup. The same page was also
opened in the browser-hosted Hermes Webapp in Chrome 158 and renders the same
list and detail views.

![Coding Inbox session list](docs/images/coding-inbox-list.png)

The list view: store availability badges, search, harness and state filters,
the Include ended switch, and the empty detail state until a session is
selected.

![OpenCode session detail](docs/images/coding-inbox-detail-opencode.png)

An OpenCode session with inferred state Idle: the state basis, the store
estimate cost qualifier, the token count, the resume command with copy button
and the untrusted-text note.

![Codex CLI session detail](docs/images/coding-inbox-detail-codex.png)

An ended Codex CLI session: the state basis names the `task_complete` event,
and the transcript shows the user prompt, tool calls and the assistant summary
as plain text.

![Coding Inbox demo](docs/images/coding-inbox-demo.gif)

Live demo: open the page, select an OpenCode session, then select a Codex
session. Recorded from the running app window; no frames were reordered or
synthesized. The page source is `desktop/plugin.js` and the route tests are
`tests/test_dashboard_api.py`.

## Known limitations

- Inferred state is a heuristic over files. A session can be actively thinking
  while its store has not been updated for over 300 seconds, in which case it
  reads `idle`. Always read `state_basis` before trusting a state.
- Claude Code parsing is best-effort against the documented layout (see above).
- Cost and token figures are whatever the CLI store recorded, summed for
  Claude Code per message id. They are shown with a `~` and are not a billing
  figure; the plugin never computes prices from tokens.
- Local machine only. There is no collector or remote host support.
- The plugin cannot start, stop, message or mark sessions. It only lists and
  reads them.
- Hermes Desktop and Hermes Webapp verification was done on Linux only (Hermes
  1.0.3 desktop app, and the Webapp in headless Chrome 158), against synthetic
  fixture stores. macOS and Windows are untested, and the page has not been run
  against real CLI session stores.
- The desktop half is opt-in: a fresh desktop install shows Coding Inbox as Off
  in Hermes Market > Plugins until you enable it once (see Install).

## Contributing

Issues and pull requests are welcome. Run the test command above and
`hermes plugins doctor . --ci` before opening a pull request. Keep transcript
handling plain-text only, keep fixtures synthetic (no real transcripts,
credentials, tokens or personal data), and do not add write paths to session
stores.

## License

MIT. See `LICENSE`.
