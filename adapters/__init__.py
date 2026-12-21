"""Adapters for the Track A external CLI worker lane (docs/LANE.md).

Registry plus shared record types. Each adapter module exposes CONFIG,
detect, build_argv, parse and map_exit. Harness names match the session
readers in hermes_coding_inbox.models.
"""

from __future__ import annotations

from typing import Any

from . import base, claude_code, codex, opencode
from .base import (
    BLOCK_CAPABILITY,
    BLOCK_KINDS,
    BLOCK_NEEDS_INPUT,
    BLOCK_TRANSIENT,
    Detection,
    ParsedResult,
    Terminator,
)

ADAPTERS: dict[str, Any] = {
    codex.CONFIG["harness"]: codex,
    claude_code.CONFIG["harness"]: claude_code,
    opencode.CONFIG["harness"]: opencode,
}

ADAPTER_FUNCTIONS = ("detect", "build_argv", "parse", "map_exit")

__all__ = [
    "ADAPTERS",
    "ADAPTER_FUNCTIONS",
    "BLOCK_CAPABILITY",
    "BLOCK_KINDS",
    "BLOCK_NEEDS_INPUT",
    "BLOCK_TRANSIENT",
    "Detection",
    "ParsedResult",
    "Terminator",
    "base",
    "claude_code",
    "codex",
    "get_adapter",
    "list_adapters",
    "opencode",
]


def list_adapters() -> list[str]:
    """Return the registered harness names in registration order."""
    return list(ADAPTERS)


def get_adapter(harness: str) -> Any:
    """Return the adapter module for a harness name or raise KeyError."""
    try:
        return ADAPTERS[harness]
    except KeyError:
        raise KeyError(f"unknown harness {harness!r}; known: " + ", ".join(sorted(ADAPTERS))) from None
