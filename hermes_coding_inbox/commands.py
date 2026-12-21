"""The /coding slash command: list sessions or read one transcript as text."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import shlex
from typing import Any

from . import tools
from .models import STATUS_SOURCE, humanize_age, parse_iso

HELP = (
    "Usage: /coding [list] | /coding read <harness> <session-id> | /coding help\n"
    "Lists local coding-agent CLI sessions (Codex CLI, Claude Code CLI, OpenCode).\n"
    "State is inferred from local transcript stores, not an authoritative runtime status."
)

LIST_LIMIT = 12
READ_TURNS = 30
READ_CHARS = 12000


def _age(last_activity: str | None, now: datetime) -> str:
    dt = parse_iso(last_activity)
    if dt is None:
        return "unknown age"
    return humanize_age(max(0.0, (now - dt).total_seconds())) + " ago"


def format_sessions(payload: dict[str, Any], now: datetime) -> str:
    sessions = payload.get("sessions") or []
    available = payload.get("available") or {}
    stores = ", ".join(f"{name} {'yes' if present else 'no'}" for name, present in available.items())
    if not sessions:
        return f"No coding sessions found.\n\nStores detected: {stores}"
    lines = [f"Coding sessions (newest first; status inferred from local stores)", ""]
    for index, session in enumerate(sessions, start=1):
        lines.append(
            f"{index}. {session.get('harness')} {session.get('state')} ({session.get('state_basis') or 'n/a'})"
        )
        lines.append(f"   {session.get('title') or 'Untitled session'}")
        lines.append(f"   id: {session.get('id')}  last activity: {_age(session.get('last_activity'), now)}")
        if session.get("resume_cmd"):
            lines.append(f"   resume: {session.get('resume_cmd')}")
    count = payload.get("count", len(sessions))
    if count > len(sessions):
        lines.extend(["", f"Showing {len(sessions)} of {count}. Use coding_sessions with filters to narrow."])
    return "\n".join(lines)


def format_read(payload: dict[str, Any]) -> str:
    session = payload.get("session") or {}
    header = f"{payload.get('harness')} session {payload.get('session_id')}"
    lines = [header]
    if session:
        lines.append(f"title: {session.get('title') or 'Untitled session'}")
        if session.get("cwd"):
            lines.append(f"cwd: {session.get('cwd')}")
        lines.append(f"state: {session.get('state')} ({session.get('state_basis') or 'n/a'})")
    lines.append(f"state source: {STATUS_SOURCE}")
    if payload.get("truncated"):
        lines.append(f"truncated: showing last {payload.get('returned_turns')} of {payload.get('total_turns')} turns")
    lines.append("")
    turns = payload.get("transcript") or []
    if not turns:
        lines.append("(no transcript turns found)")
    for turn in turns:
        lines.append(f"[{turn.get('role')}] {turn.get('text')}")
        lines.append("")
    return "\n".join(lines).rstrip()


def make_command(roots: dict[str, Any] | None = None, now: datetime | None = None):
    """Return the documented Hermes command handler ``fn(raw_args: str) -> str``."""

    def handler(raw_args: str) -> str:
        try:
            tokens = shlex.split(raw_args or "")
        except ValueError:
            return "Unbalanced quotes in /coding arguments.\n\n" + HELP
        if not tokens:
            tokens = ["list"]
        sub = tokens[0].lower()
        if sub in ("help", "-h", "--help"):
            return HELP
        if sub in ("list", "ls"):
            raw = tools.handle_coding_sessions({"limit": LIST_LIMIT}, roots=roots, now=now)
            payload = json.loads(raw)
            if not payload.get("ok"):
                return "Could not list sessions: " + str((payload.get("error") or {}).get("message"))
            return format_sessions(payload, now or datetime.now(timezone.utc))
        if sub == "read":
            if len(tokens) != 3:
                return "Usage: /coding read <harness> <session-id>\nHarnesses: codex, claude-code, opencode"
            raw = tools.handle_coding_session_read(
                {
                    "harness": tokens[1].lower(),
                    "session_id": tokens[2],
                    "max_turns": READ_TURNS,
                    "max_chars": READ_CHARS,
                },
                roots=roots,
                now=now,
            )
            payload = json.loads(raw)
            if not payload.get("ok"):
                return "Could not read session: " + str((payload.get("error") or {}).get("message"))
            return format_read(payload)
        return f"Unknown /coding argument: {tokens[0]}\n\n" + HELP

    return handler
