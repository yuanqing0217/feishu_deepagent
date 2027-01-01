"""Characterization tests for current confirm and cancel matching."""

from __future__ import annotations

from agent.inbox import is_clear_command, is_confirm_command


def test_current_confirm_phrases() -> None:
    for text in ("确认", "确认执行", "执行", "同意", "好的", "ok", "yes", "好的。", "OK"):
        assert is_confirm_command(text) is True, text


def test_non_confirm_phrases() -> None:
    for text in ("取消", "确认一下天气", "好的，帮我看看", "yes please", ""):
        assert is_confirm_command(text) is False, text


def test_clear_phrases() -> None:
    for text in ("取消", "算了", "不用了", "忽略这个文件", "别处理"):
        assert is_clear_command(text) is True, text
    assert is_clear_command("确认") is False
