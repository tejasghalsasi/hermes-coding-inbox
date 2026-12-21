# Test fixtures

Synthetic transcripts used by the test suite. Every id, path, message and cost
value here is invented for testing. No real user data, repository names or
credentials belong in this directory.

- `codex/`: one finished Codex CLI rollout (`task_complete` at the end).
- `claude-code/`: one Claude Code session with an unmatched tool call.
- `corrupted/codex/`: a rollout with garbage lines, a JSON array line and a
  truncated final line around valid records.
- `corrupted/claude-code/`: the same shape for the Claude Code reader.

Large, stale and boundary fixtures are generated in temporary directories by
`tests/test_fixtures.py` so the repository stays small.
