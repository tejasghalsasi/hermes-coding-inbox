# hermes-coding-inbox

One inbox for the coding-agent CLIs already installed on your machine.

Hermes Agent is one assistant, but a working machine usually has more than one
coding agent on it: Codex CLI, Claude Code CLI and OpenCode all keep their own
local session history. "What did Codex do last night, is that Claude session
still running, how do I get back to that OpenCode session" has no single place
to look. This plugin adds one.

It is a single Hermes plugin package with two halves:

- Agent half: `coding_sessions` and `coding_session_read` tools plus a
  `/coding` slash command.
- Desktop half: a "Coding agents" pane in Hermes Desktop that calls the
  plugin's own backend routes.

It reads the CLIs' local session stores directly, read-only. It never starts a
CLI, never edits a transcript and never sends anything anywhere. Session status
is inferred from what the local store shows; it is not an authoritative runtime
status.

## Status

Early build. The repository layout, manifest and package skeleton exist; the
readers, tools and desktop pane are landing next. Expect the README to grow
screenshots, architecture, limitations and test results as those land.

## Install

Not ready for install yet.

## License

MIT. See `LICENSE`.
