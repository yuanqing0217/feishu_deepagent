from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_root_readme_uses_placeholders_only() -> None:
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "FEISHU_APP_ID" in text
    assert "python -m pytest" in text
    assert "cli_" not in text
    assert "http://" not in text
    assert "https://" not in text
