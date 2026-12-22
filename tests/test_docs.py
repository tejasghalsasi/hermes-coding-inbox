"""Documentation contract tests.

The public docs are part of the deliverable: the README is the product
README and docs/LANE.md is the Track A worker-lane specification. These
tests keep the required sections present and keep typography plain (no em
dash characters anywhere in the tracked text files).
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

LANE_TERMS = [
    "not yet a paved path",
    "HERMES_KANBAN_TASK",
    "HERMES_KANBAN_WORKSPACE",
    "HERMES_KANBAN_RUN_ID",
    "kanban_complete",
    "kanban_request_review",
    "kanban_block",
    "KANBAN_BLOCK",
    "Proof harness",
]

README_SECTIONS = [
    "## What you get",
    "## Install",
    "## Data sources",
    "## Compatibility matrix",
    "## Architecture",
    "## Status model",
    "## Privacy and security model",
    "## Testing",
    "## Known limitations",
    "## Contributing",
    "## License",
]


def test_readme_has_required_sections() -> None:
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    for heading in README_SECTIONS:
        assert heading in text, heading
    assert "docs/LANE.md" in text


def test_lane_spec_exists_and_covers_contract() -> None:
    path = ROOT / "docs" / "LANE.md"
    assert path.is_file()
    text = path.read_text(encoding="utf-8")
    for term in LANE_TERMS:
        assert term in text, term


def test_readme_screenshots_and_demo_exist() -> None:
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    images = (
        "docs/images/coding-inbox-list.png",
        "docs/images/coding-inbox-detail-opencode.png",
        "docs/images/coding-inbox-detail-codex.png",
        "docs/images/coding-inbox-demo.gif",
    )
    for rel in images:
        assert rel in text, rel
        path = ROOT / rel
        assert path.is_file(), rel
        assert path.stat().st_size > 10000, rel


def test_readme_documents_desktop_enable_step() -> None:
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "Hermes Market > Plugins" in text
    assert "opt-in" in text


def test_readme_compatibility_matrix_is_honest() -> None:
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    section = text.split("## Compatibility matrix", 1)[1].split("\n## ", 1)[0]
    for surface in (
        "Hermes Agent plugin",
        "Hermes Desktop page",
        "Hermes Webapp page",
        "OpenCode reader",
        "Codex CLI reader",
        "Claude Code reader",
        "Track A adapters and proof harness",
    ):
        assert surface in section, surface
    assert "Verified" in section
    assert "Not tested" in section
    assert "Best-effort" in section
    assert "0.21.5" in section


def test_no_em_dash_or_emoji_in_text_files() -> None:
    suffixes = {".md", ".py", ".js", ".json", ".yaml", ".yml", ".txt"}
    skipped = {".git", ".venv", "__pycache__", ".pytest_cache"}
    bad = []
    for path in ROOT.rglob("*"):
        if not path.is_file() or path.suffix not in suffixes:
            continue
        if any(part in skipped for part in path.parts):
            continue
        content = path.read_text(encoding="utf-8")
        if "\u2014" in content or any(ord(ch) >= 0x1F000 for ch in content):
            bad.append(str(path.relative_to(ROOT)))
    assert bad == []
