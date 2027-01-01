from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_env_example_uses_placeholder_app_id() -> None:
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    match = re.search(r"^FEISHU_APP_ID=(.+)$", text, re.M)
    assert match is not None
    assert match.group(1).strip() == "cli_xxxxxxxx"
    assert "FEISHU_APP_SECRET=xxxxxxxx" in text


def test_windows_readme_uses_placeholder_host() -> None:
    text = (ROOT / "windows_agent" / "README.md").read_text(encoding="utf-8")
    assert "BOT_BASE_URL=http://主服务器公网IP:27979" in text
    assert re.search(r"http://\d+\.", text) is None
