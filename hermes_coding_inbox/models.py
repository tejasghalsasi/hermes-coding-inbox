"""Normalized session record shared by every reader.

Every reader (Codex CLI, Claude Code CLI, OpenCode) converts its own storage
format into one SessionRecord so the inbox, tools and desktop pane only ever
handle a single shape.

Status is inferred from what the local store shows. It is never an
authoritative runtime status, and every record carries ``state_basis`` so a
surface can show why it believes the state.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import re
from typing import Any

HARNESS_CODEX = "codex"
HARNESS_CLAUDE_CODE = "claude-code"
HARNESS_OPENCODE = "opencode"
HARNESSES = (HARNESS_CODEX, HARNESS_CLAUDE_CODE, HARNESS_OPENCODE)

STATE_ACTIVE = "active"
STATE_IDLE = "idle"
STATE_WAITING = "waiting"
STATE_ENDED = "ended"
STATE_UNKNOWN = "unknown"
STATES = (STATE_ACTIVE, STATE_IDLE, STATE_WAITING, STATE_ENDED, STATE_UNKNOWN)

# Every state in this package is inferred from a local transcript store.
STATUS_SOURCE = "inferred_from_local_store"

# A session whose store was touched within this window is called active unless
# the store records an explicit end. It is a heuristic, documented as such.
ACTIVE_WINDOW_SECONDS = 300

_C0_C1_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
# Unicode bidirectional and zero-width format controls can reorder or hide
# text in a plain-text surface (for example U+202E RIGHT-TO-LEFT OVERRIDE).
_BIDI_FORMAT_CONTROL = re.compile(r"[\u061c\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")


def sanitize_text(text: str) -> str:
    """Drop control characters other than newline and tab.

    Transcript text is untrusted input. Removing C0/C1 controls and Unicode
    bidi/format controls keeps a terminal or HTML surface from receiving
    escape sequences or visually reordered text, and every surface still
    renders the result as plain text.
    """
    if not isinstance(text, str):
        return ""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _C0_C1_CONTROL.sub("", text)
    return _BIDI_FORMAT_CONTROL.sub("", text)


def preview_text(text: str | None, limit: int = 200) -> str:
    """Return a single-line, control-free preview of untrusted text."""
    if not isinstance(text, str):
        return ""
    clean = sanitize_text(text)
    clean = " ".join(clean.split())
    if len(clean) <= limit:
        return clean
    cut = clean[:limit].rstrip()
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut + "..."


def title_from(text: str | None, cwd: str | None, fallback: str) -> str:
    """Pick a short title: first user text, else the folder name, else fallback."""
    title = preview_text(text, 80)
    if title:
        return title
    if isinstance(cwd, str) and cwd.strip():
        name = cwd.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
        if name:
            return name
    return fallback


def parse_iso(value: Any) -> datetime | None:
    """Parse an ISO 8601 timestamp (with Z or an offset) into aware UTC."""
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def iso_utc(dt: datetime) -> str:
    """Format an aware datetime as ISO 8601 UTC to the second."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def iso_from_value(value: Any) -> str | None:
    """Normalize a stored timestamp that may be ISO text or epoch seconds/ms."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return epoch_to_iso(value)
    dt = parse_iso(value)
    return iso_utc(dt) if dt else None


def epoch_to_iso(value: Any) -> str | None:
    """Convert epoch seconds or milliseconds to ISO 8601 UTC."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    seconds = float(value)
    if seconds <= 0:
        return None
    if seconds > 1e11:  # milliseconds since epoch
        seconds = seconds / 1000.0
    try:
        return iso_utc(datetime.fromtimestamp(seconds, tz=timezone.utc))
    except (OverflowError, OSError, ValueError):
        return None


def humanize_age(seconds: float | None) -> str:
    """Short human duration such as '4m' or '2h 10m'."""
    if seconds is None:
        return "unknown"
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    minutes, sec = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}h {minutes}m" if minutes else f"{hours}h"
    days, hours = divmod(hours, 24)
    return f"{days}d {hours}h" if hours else f"{days}d"


@dataclass
class SessionRecord:
    """One coding-agent session, normalized across harnesses."""

    id: str
    harness: str
    cwd: str | None = None
    title: str | None = None
    state: str = STATE_UNKNOWN
    state_basis: str = ""
    last_activity: str | None = None
    last_message: str | None = None
    cost: float | None = None
    tokens: dict[str, int] | None = None
    resume_cmd: str | None = None
    source: str | None = None
    state_source: str = STATUS_SOURCE

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def sort_key(self) -> tuple[float, str, str]:
        dt = parse_iso(self.last_activity)
        stamp = dt.timestamp() if dt else float("-inf")
        return (-stamp, self.harness, self.id)
