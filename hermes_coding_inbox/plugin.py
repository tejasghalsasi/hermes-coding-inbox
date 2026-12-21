"""Hermes plugin registration for hermes-coding-inbox.

The tool and command registrations are added in the reader and tool
milestones; this module is the single registration entry point so the host
only ever imports one function.
"""

from __future__ import annotations


def register(ctx):
    """Register the plugin's tools and slash command."""
    # Tools (coding_sessions, coding_session_read) and the /coding command are
    # registered here once the reader layer lands.
    return None
