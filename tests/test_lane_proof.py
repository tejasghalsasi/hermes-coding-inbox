"""Run scripts/lane_proof.py when a hermes-agent runtime is available.

The proof harness drives the real kanban dispatcher (dispatch_once) in a
throwaway board. It needs a Python interpreter that can import hermes-agent
(`hermes_cli.kanban_db`), which the repo-local test venv is not. The test
locates one (environment variables, the repo venv, the Hermes runtime
installations, or a hermes-agent checkout next to the repo) and skips with a
clear message when none is found. On a machine without hermes-agent the rest
of the suite still runs.
"""

from __future__ import annotations

import glob
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "lane_proof.py"


def _candidate_agent_dirs() -> list[Path]:
    raw = [os.environ.get("HERMES_AGENT_REPO", "")]
    home = Path.home()
    raw += [
        str(home / ".hermes" / "hermes-agent"),
        "/opt/hermes-agent",
        str(ROOT.parent / "hermes-agent"),
    ]
    out: list[Path] = []
    for item in raw:
        if item:
            path = Path(item).expanduser()
            if (path / "hermes_cli" / "kanban_db.py").is_file() and path not in out:
                out.append(path)
    return out


def _candidate_pythons() -> list[str]:
    candidates: list[str] = []
    env_python = os.environ.get("HERMES_AGENT_PYTHON")
    if env_python:
        candidates.append(env_python)
    candidates.append(sys.executable)
    home = Path.home()
    candidates += sorted(glob.glob(str(home / ".hermes" / "installs" / "*" / "environments" / "*" / "venv" / "bin" / "python")))
    candidates += sorted(glob.glob(str(home / ".hermes" / "tools" / "python-*" / "bin" / "python3")))
    which = shutil.which("python3")
    if which:
        candidates.append(which)
    seen: list[str] = []
    for exe in candidates:
        if exe and exe not in seen and Path(exe).exists():
            seen.append(exe)
    return seen


def _runtime() -> tuple[str, Path] | None:
    agent_dirs = _candidate_agent_dirs()
    if not agent_dirs:
        return None
    agent_dir = agent_dirs[0]
    for exe in _candidate_pythons():
        probe = subprocess.run(
            [exe, "-c", f"import sys; sys.path.insert(0, {str(agent_dir)!r}); import hermes_cli.kanban_db"],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if probe.returncode == 0:
            return exe, agent_dir
    return None


def test_lane_proof_harness_passes() -> None:
    assert SCRIPT.is_file()
    found = _runtime()
    if found is None:
        pytest.skip("no python with hermes-agent kanban modules found; set HERMES_AGENT_REPO and HERMES_AGENT_PYTHON")
    exe, agent_dir = found
    proc = subprocess.run(
        [exe, str(SCRIPT), "--hermes-agent", str(agent_dir)],
        capture_output=True,
        text=True,
        timeout=180,
        cwd=str(ROOT),
    )
    output = proc.stdout + proc.stderr
    if proc.returncode != 0:
        print(output)
    assert proc.returncode == 0, output
    assert "lane_proof:" in output
    assert "checks passed" in output
    assert "FAIL " not in output
