from __future__ import annotations

from typing import Any

from agent.inbox import ChatInbox, confirm_owner_ok
from agent.runtime import DeepAgent
from agent.skills import load_skills


def test_pending_confirm_is_bound_to_sender() -> None:
    box = ChatInbox()
    pending = box.put_ssh("chat-1", "reboot", open_id="ou_owner", server_id="primary")
    assert pending["open_id"] == "ou_owner"
    assert confirm_owner_ok(pending, "ou_owner") is True
    assert confirm_owner_ok(pending, "ou_other") is False
    assert confirm_owner_ok(pending, "") is False


def test_multi_server_unsafe_command_is_refused(monkeypatch: Any) -> None:
    skill = next(item for item in load_skills() if item.name == "server-ops")
    module_globals = skill.bind.__globals__
    monkeypatch.setitem(module_globals, "ssh_configured", lambda: True)
    monkeypatch.setitem(
        module_globals,
        "resolve_for_request",
        lambda *_args, **_kwargs: (["primary", "standby"], {"mode": "probe_both"}),
    )
    bound = skill.bind({"chat_id": "chat-1", "user_text": "重启服务", "user_open_id": "ou_owner"})
    result = bound["server_shell"](command="systemctl restart nginx")
    assert result["ok"] is False
    assert "多台服务器" in str(result["error"])
    assert result["targets"] == ["primary", "standby"]


def test_confirm_reclassifies_fatal_command(monkeypatch: Any) -> None:
    agent = DeepAgent(object())  # type: ignore[arg-type]
    monkeypatch.setattr(
        "agent.command_impact.classify_command",
        lambda *_args, **_kwargs: {"level": "fatal", "reason": "会关机"},
    )
    called = {"ssh": False}

    def fake_ssh(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        called["ssh"] = True
        return {"ok": True}

    monkeypatch.setattr("agent.servers.run_ssh", fake_ssh)
    reply = agent.run_server_ops("chat-1", "ou_owner", "关机", "shutdown -h now", server_id="primary")
    assert "拒绝执行" in reply
    assert called["ssh"] is False
