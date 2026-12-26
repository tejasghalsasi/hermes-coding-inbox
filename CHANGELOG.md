# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.1.0] - 2026-12-26

### Added

- Read-only session readers for Codex CLI, Claude Code CLI and OpenCode,
  normalized into one record (newest activity first), with fixture transcripts
  for corrupted, large and stale sessions.
- Agent half: the `coding_sessions` and `coding_session_read` tools, and the
  `/coding` slash command (`/coding`, `/coding read <harness> <session-id>`,
  `/coding help`).
- Desktop half: a Coding Inbox page at `/coding-inbox`, reachable from a sidebar
  row and the command palette (`coding-inbox.open`), with store availability
  badges, search, harness and state filters, an "Include ended" switch, keyboard
  row navigation, a plain-text detail pane with the resume command and a copy
  button, and loading, empty and error states.
- Plugin-owned read-only routes under `/api/plugins/hermes-coding-inbox/`:
  `GET /status`, `GET /sessions`, `GET /sessions/{harness}/{session_id}`.
- Generic CLI lane runner and kanban proof harness for the external CLI worker
  lane.
- Documentation: install steps, architecture, privacy model (read-only, no
  network requests of its own), compatibility matrix, screenshots and demo.
