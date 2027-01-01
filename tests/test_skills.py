from __future__ import annotations

from agent.skills import load_skills, skill_system


def test_skills_load_with_markdown_notes() -> None:
    skills = load_skills()
    names = {skill.name for skill in skills}
    assert names == {"server-ops", "weather", "windows-screen"}
    by_name = {skill.name: skill for skill in skills}
    assert "server_shell" in {
        item["function"]["name"] for item in by_name["server-ops"].tools
    }
    assert "不要在没有输出的情况下声称已经成功" in by_name["server-ops"].system
    assert "Open-Meteo" in by_name["weather"].system or "天气" in by_name["weather"].system
    assert "windows_screenshot" in by_name["windows-screen"].system
    combined = skill_system(skills)
    assert "服务器运维" in combined
    assert "天气查询" in combined
