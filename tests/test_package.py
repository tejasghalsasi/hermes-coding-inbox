"""Smoke tests for the package skeleton."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def test_package_imports() -> None:
    pkg = importlib.import_module("hermes_coding_inbox")
    assert pkg.__version__


def test_plugin_entry_point_is_lazy() -> None:
    mod = importlib.import_module("hermes_coding_inbox.plugin")
    assert callable(mod.register)
