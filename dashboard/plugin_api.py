"""Dashboard backend for hermes-coding-inbox, mounted at /api/plugins/hermes-coding-inbox/.

The Python half of the plugin's desktop page: three read-only GET routes over
the same readers and transcript code the agent tools use.

  GET /status                           harness availability and limits
  GET /sessions                         normalized session list
  GET /sessions/{harness}/{session_id}  one session with its transcript

Every response is a JSON envelope with ``ok`` true or false. Session state is
always reported as ``state_source: inferred_from_local_store``: it is a
heuristic over local files, never an authoritative runtime status. The routes
never write to a session store and never start a coding CLI.

Handlers are plain ``def`` so FastAPI runs them in its threadpool; a slow scan
never blocks the gateway event loop.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse

# Hermes imports this file by path without putting the plugin folder on
# sys.path, so add the package root before importing the shared readers.
_PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(_PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(_PLUGIN_ROOT))

from hermes_coding_inbox import __version__, readers, tools  # noqa: E402
from hermes_coding_inbox.models import STATES, STATUS_SOURCE  # noqa: E402

PLUGIN_ID = "hermes-coding-inbox"

HTTP_STATUS_BY_ERROR = {
    "invalid_arguments": 400,
    "not_found": 404,
    "unreadable": 422,
    "read_failed": 500,
}


def _respond(envelope: str) -> JSONResponse:
    """Turn a tool handler envelope into a JSON response with a matching status."""
    payload = json.loads(envelope)
    if payload.get("ok"):
        return JSONResponse(status_code=200, content=payload)
    code = (payload.get("error") or {}).get("code")
    return JSONResponse(status_code=HTTP_STATUS_BY_ERROR.get(code, 500), content=payload)


def build_router(roots: dict[str, Any] | None = None, now: Any = None) -> APIRouter:
    """Build the plugin router. ``roots`` and ``now`` are test seams only."""
    router = APIRouter()

    def availability() -> dict[str, bool]:
        if roots:
            def present(key: str, want_file: bool = False) -> bool:
                value = roots.get(key)
                if not value:
                    return False
                path = Path(value).expanduser()
                return path.is_file() if want_file else path.is_dir()

            return {
                "codex": present("codex"),
                "claude-code": present("claude-code"),
                "opencode": present("opencode", want_file=True),
            }
        return readers.available()

    @router.get("/status")
    def status() -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": PLUGIN_ID,
            "version": __version__,
            "harnesses": availability(),
            "states": list(STATES),
            "limits": {
                "default_list_limit": tools.DEFAULT_LIST_LIMIT,
                "max_list_limit": tools.MAX_LIST_LIMIT,
                "default_max_turns": tools.DEFAULT_MAX_TURNS,
                "max_max_turns": tools.MAX_MAX_TURNS,
                "default_max_chars": tools.DEFAULT_MAX_CHARS,
                "max_max_chars": tools.MAX_MAX_CHARS,
            },
            "state_source": STATUS_SOURCE,
            "note": tools.NOTE,
        }

    @router.get("/sessions")
    def list_sessions(
        harness: str | None = None,
        state: str | None = None,
        query: str | None = None,
        include_ended: bool = True,
        limit: int = tools.DEFAULT_LIST_LIMIT,
    ) -> JSONResponse:
        args: dict[str, Any] = {"include_ended": include_ended, "limit": limit}
        if harness is not None:
            args["harness"] = harness
        if state is not None:
            args["state"] = state
        if query is not None:
            args["query"] = query
        return _respond(tools.handle_coding_sessions(args, roots=roots, now=now))

    @router.get("/sessions/{harness}/{session_id}")
    def read_session(
        harness: str,
        session_id: str,
        max_turns: int = tools.DEFAULT_MAX_TURNS,
        max_chars: int = tools.DEFAULT_MAX_CHARS,
        include_tools: bool = True,
    ) -> JSONResponse:
        args = {
            "harness": harness,
            "session_id": session_id,
            "max_turns": max_turns,
            "max_chars": max_chars,
            "include_tools": include_tools,
        }
        return _respond(tools.handle_coding_session_read(args, roots=roots, now=now))

    return router


router = build_router()
