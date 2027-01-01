from __future__ import annotations

from pathlib import Path

from agent.inbox import ChatInbox, is_confirm_command
from agent.memory import ChatMemory


def test_restart_restores_turns_files_and_pending_confirm(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("DATA_DIR", str(tmp_path))

    memory = ChatMemory()
    memory.remember("chat-1", "刚才那个方案怎么样", "可以先写纪要。", message_id="m1")
    inbox = ChatInbox()
    inbox.put_file(
        "chat-1",
        {"message_id": "f1", "name": "纪要.docx", "text": "会议决定下周发布。"},
    )
    inbox.put_ssh(
        "chat-1",
        "systemctl restart nginx",
        reason="重启",
        goal="重启 nginx",
        server_id="primary",
        open_id="ou_owner",
    )

    restored_memory = ChatMemory()
    restored_inbox = ChatInbox()

    history = restored_memory.history_messages("chat-1")
    assert history[0]["content"] == "刚才那个方案怎么样"
    assert history[1]["content"] == "可以先写纪要。"
    assert restored_memory.images("chat-1") == []

    files = restored_inbox.list_files("chat-1")
    assert files[0]["name"] == "纪要.docx"
    assert files[0]["text"] == "会议决定下周发布。"

    pending = restored_inbox.peek_ssh("chat-1")
    assert pending is not None
    assert pending["command"] == "systemctl restart nginx"
    assert pending["open_id"] == "ou_owner"
    # Restore must not execute. Confirm still requires the narrowed phrase.
    assert is_confirm_command("好的") is False
    assert is_confirm_command("确认") is True
    assert restored_inbox.peek_ssh("chat-1") is not None
