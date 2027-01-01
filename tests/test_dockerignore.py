from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_dockerignore_keeps_skill_markdown() -> None:
    lines = [
        line.strip()
        for line in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert "*.md" in lines
    assert "!skills/**/*.md" in lines
    skill_docs = list((ROOT / "skills").glob("*/SKILL.md"))
    assert {path.parent.name for path in skill_docs} == {
        "server-ops",
        "weather",
        "windows-screen",
    }
