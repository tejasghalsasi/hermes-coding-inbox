"""Tests for the dashboard backend routes (dashboard/plugin_api.py).

The routes are exercised through a FastAPI TestClient against the synthetic
static fixtures, with injected roots and a fixed clock so state inference is
deterministic. The dashboard mounts the same router under
/api/plugins/hermes-coding-inbox/.
"""

from __future__ import annotations

from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
import shutil
import sys

from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FIXTURES = ROOT / "tests" / "fixtures"
NOW = datetime(2026, 12, 21, 20, 0, 0, tzinfo=timezone.utc)
CODEX_ID = "11111111-2222-3333-4444-555555555555"
CLAUDE_ID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


def _load_api():
    path = ROOT / "dashboard" / "plugin_api.py"
    spec = importlib.util.spec_from_file_location("hci_dashboard_plugin_api_test", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


plugin_api = _load_api()


def _copy_fixture(tmp_path: Path, name: str) -> Path:
    target = tmp_path / name.replace("/", "-")
    shutil.copytree(FIXTURES / name, target)
    return target


def _client(tmp_path: Path, with_fixtures: bool = True) -> TestClient:
    roots: dict[str, Path] = {}
    if with_fixtures:
        roots = {
            "codex": _copy_fixture(tmp_path, "codex"),
            "claude-code": _copy_fixture(tmp_path, "claude-code"),
        }
    app = FastAPI()
    app.include_router(plugin_api.build_router(roots=roots, now=NOW))
    return TestClient(app)


def test_manifest_and_router_shape() -> None:
    manifest = json.loads((ROOT / "dashboard" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest == {"name": "hermes-coding-inbox", "api": "plugin_api.py"}
    assert (ROOT / "dashboard" / "plugin_api.py").is_file()
    paths = {route.path for route in plugin_api.router.routes}
    assert paths == {"/status", "/sessions", "/sessions/{harness}/{session_id}"}


def test_status_reports_availability_and_limits(tmp_path: Path) -> None:
    codex_only = {"codex": _copy_fixture(tmp_path, "codex")}
    app = FastAPI()
    app.include_router(plugin_api.build_router(roots=codex_only, now=NOW))
    response = TestClient(app).get("/status")

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["plugin"] == "hermes-coding-inbox"
    assert payload["version"]
    assert payload["harnesses"] == {"codex": True, "claude-code": False, "opencode": False}
    assert payload["state_source"] == "inferred_from_local_store"
    assert payload["limits"]["max_list_limit"] == 50
    assert payload["limits"]["max_max_turns"] == 400
    assert payload["limits"]["max_max_chars"] == 60000
    assert "untrusted" in payload["note"]


def test_sessions_envelope_and_filters(tmp_path: Path) -> None:
    client = _client(tmp_path)

    response = client.get("/sessions")
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["count"] == 2
    assert payload["returned"] == 2
    assert [row["harness"] for row in payload["sessions"]] == ["claude-code", "codex"]
    assert payload["state_source"] == "inferred_from_local_store"
    assert payload["available"] == {"codex": True, "claude-code": True, "opencode": False}
    assert payload["errors"] == []
    assert all(row["state_basis"] for row in payload["sessions"])

    by_harness = client.get("/sessions", params={"harness": "codex"}).json()
    assert [row["id"] for row in by_harness["sessions"]] == [CODEX_ID]

    ended = client.get("/sessions", params={"state": "ended"}).json()
    assert [row["harness"] for row in ended["sessions"]] == ["codex"]

    health = client.get("/sessions", params={"query": "health"}).json()
    assert [row["id"] for row in health["sessions"]] == [CODEX_ID]

    active_only = client.get("/sessions", params={"include_ended": "false"}).json()
    assert [row["harness"] for row in active_only["sessions"]] == ["claude-code"]
    assert active_only["count"] == 1

    limited = client.get("/sessions", params={"limit": 1}).json()
    assert limited["count"] == 2
    assert limited["returned"] == 1
    assert limited["limit"] == 1


def test_sessions_rejects_invalid_arguments_with_400(tmp_path: Path) -> None:
    client = _client(tmp_path)

    for params in (
        {"harness": "bogus"},
        {"state": "bogus"},
        {"limit": 0},
        {"limit": 51},
        {"query": "x" * 201},
    ):
        response = client.get("/sessions", params=params)
        assert response.status_code == 400, params
        payload = response.json()
        assert payload["ok"] is False
        assert payload["error"]["code"] == "invalid_arguments"


def test_session_read_returns_transcript(tmp_path: Path) -> None:
    client = _client(tmp_path)

    response = client.get(f"/sessions/codex/{CODEX_ID}")
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["harness"] == "codex"
    assert payload["session_id"] == CODEX_ID
    assert payload["session"]["title"] == "Add a health check endpoint"
    assert payload["state_source"] == "inferred_from_local_store"
    assert [turn["role"] for turn in payload["transcript"]] == ["user", "tool", "tool", "assistant"]
    assert payload["total_turns"] == 4
    assert payload["returned_turns"] == 4
    assert payload["truncated"] is False

    without_tools = client.get(
        f"/sessions/codex/{CODEX_ID}", params={"include_tools": "false"}
    ).json()
    assert [turn["role"] for turn in without_tools["transcript"]] == ["user", "assistant"]

    capped = client.get(f"/sessions/codex/{CODEX_ID}", params={"max_turns": 2}).json()
    assert capped["returned_turns"] == 2
    assert capped["truncated"] is True
    assert [turn["role"] for turn in capped["transcript"]] == ["tool", "assistant"]

    claude = client.get(f"/sessions/claude-code/{CLAUDE_ID}")
    assert claude.status_code == 200
    assert [turn["role"] for turn in claude.json()["transcript"]] == ["user", "assistant", "tool"]


def test_session_read_error_statuses(tmp_path: Path) -> None:
    client = _client(tmp_path)

    missing = client.get(f"/sessions/codex/{'0' * 8}-0000-0000-0000-000000000000")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "not_found"

    bad_harness = client.get(f"/sessions/bogus/{CODEX_ID}")
    assert bad_harness.status_code == 400
    assert bad_harness.json()["error"]["code"] == "invalid_arguments"

    bad_limit = client.get(f"/sessions/codex/{CODEX_ID}", params={"max_turns": 401})
    assert bad_limit.status_code == 400
    assert bad_limit.json()["error"]["code"] == "invalid_arguments"

    # A store whose transcript exists but has no parseable records is unreadable.
    garbage_root = tmp_path / "garbage"
    path = garbage_root / "2026" / "12" / "21" / f"rollout-2026-12-21T17-00-00-{CODEX_ID}.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("not json\n{\"type\": \n", encoding="utf-8")
    app = FastAPI()
    app.include_router(plugin_api.build_router(roots={"codex": garbage_root}, now=NOW))
    unreadable = TestClient(app).get(f"/sessions/codex/{CODEX_ID}")
    assert unreadable.status_code == 422
    assert unreadable.json()["ok"] is False
    assert unreadable.json()["error"]["code"] == "unreadable"


def test_empty_stores_report_available_false_and_empty_list(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    app = FastAPI()
    app.include_router(plugin_api.build_router(roots={"codex": empty / "missing"}, now=NOW))
    client = TestClient(app)

    listing = client.get("/sessions").json()
    assert listing["ok"] is True
    assert listing["count"] == 0
    assert listing["sessions"] == []
    assert listing["errors"] == []

    status = client.get("/status").json()
    assert status["harnesses"]["codex"] is False
