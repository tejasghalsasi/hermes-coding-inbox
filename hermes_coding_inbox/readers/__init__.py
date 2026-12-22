"""Readers for the local session stores of supported coding-agent CLIs.

Each reader exposes ``list_sessions(root=None, now=None)`` and returns
normalized SessionRecord objects. A reader returns an empty list when its store
does not exist; it never raises for a missing or unreadable store.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from ..models import SessionRecord
from . import claude_code, codex, opencode

ROOT_KEYS = {
    "codex": "codex",
    "claude-code": "claude-code",
    "opencode": "opencode",
}


def available() -> dict[str, bool]:
    """Report which harness stores exist on this machine."""
    return {
        "codex": codex.default_root().is_dir(),
        "claude-code": claude_code.default_root().is_dir(),
        "opencode": opencode.default_db_path().is_file(),
    }


def collect(
    roots: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> tuple[list[SessionRecord], list[str]]:
    """Read every harness store, returning (records newest first, errors).

    One broken store must not hide the others, so each reader is isolated.
    """
    roots = roots or {}
    records: list[SessionRecord] = []
    errors: list[str] = []

    readers = (
        ("codex", codex.list_sessions, "codex"),
        ("claude-code", claude_code.list_sessions, "claude-code"),
        ("opencode", opencode.list_sessions, "opencode"),
    )
    for name, func, key in readers:
        try:
            found = func(root=roots.get(key), now=now, skipped=errors)
        except Exception as exc:  # noqa: BLE001 - isolate a broken store
            errors.append(f"{name}: {type(exc).__name__}: {exc}")
            continue
        records.extend(found)

    records.sort(key=lambda record: record.sort_key())
    return records, errors


def list_sessions(
    roots: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> list[SessionRecord]:
    """Normalized sessions across all harnesses, newest activity first."""
    records, _errors = collect(roots=roots, now=now)
    return records
