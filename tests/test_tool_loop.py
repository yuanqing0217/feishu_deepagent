from __future__ import annotations

from typing import Any

from agent.runtime import DeepAgent, parse_tool_arguments, parse_tool_call


def test_parse_tool_arguments_accepts_object_and_invalid_json() -> None:
    args, error = parse_tool_arguments('{"city": "北京"}')
    assert args == {"city": "北京"}
    assert error == ""
    empty, empty_error = parse_tool_arguments("{bad")
    assert empty == {}
    assert empty_error == ""


def test_parse_tool_arguments_rejects_non_objects() -> None:
    for raw in ("[]", '"x"', "null", "1"):
        args, error = parse_tool_arguments(raw)
        assert args is None
        assert "JSON 对象" in error


def test_parse_tool_call_skips_malformed_calls() -> None:
    assert parse_tool_call("nope") is None
    assert parse_tool_call({"function": {"name": "get_current_time"}}) is None
    assert parse_tool_call({"id": "c1", "function": {}}) is None
    parsed = parse_tool_call(
        {"id": "c1", "function": {"name": "get_current_time", "arguments": "{}"}}
    )
    assert parsed == ("c1", "get_current_time", {}, "")


class _FakeTools:
    pass


def _agent() -> DeepAgent:
    return DeepAgent(_FakeTools())  # type: ignore[arg-type]


def test_loop_rejects_non_dict_args_and_continues(monkeypatch: Any) -> None:
    agent = _agent()
    calls: list[str] = []

    def fake_chat(http, messages, model="", has_images=False, allow_tools=True):
        if not any(item.get("role") == "tool" for item in messages):
            return {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "tool_calls": [
                                {
                                    "id": "bad",
                                    "function": {
                                        "name": "get_current_time",
                                        "arguments": "[]",
                                    },
                                },
                                {
                                    "id": "good",
                                    "function": {
                                        "name": "get_current_time",
                                        "arguments": "{}",
                                    },
                                },
                            ],
                        }
                    }
                ]
            }
        return {"choices": [{"message": {"role": "assistant", "content": "done"}}]}

    def invoke(name: str, args: dict[str, Any]) -> dict[str, Any]:
        calls.append(name)
        return {"ok": True, "name": name, "args": args}

    monkeypatch.setattr(agent, "_chat", fake_chat)
    reply = agent._loop([], None, timeout=1, rounds=3, invoke=invoke)
    assert reply == "done"
    assert calls == ["get_current_time"]


def test_loop_stops_round_on_waiting_confirm(monkeypatch: Any) -> None:
    agent = _agent()
    calls: list[str] = []

    def fake_chat(http, messages, model="", has_images=False, allow_tools=True):
        return {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "tool_calls": [
                            {
                                "id": "ssh",
                                "function": {
                                    "name": "server_shell",
                                    "arguments": '{"command": "reboot"}',
                                },
                            },
                            {
                                "id": "doc",
                                "function": {
                                    "name": "create_doc",
                                    "arguments": '{"title": "x", "markdown": "y"}',
                                },
                            },
                        ],
                    }
                }
            ]
        }

    def invoke(name: str, args: dict[str, Any]) -> dict[str, Any]:
        calls.append(name)
        if name == "server_shell":
            return {"ok": True, "waiting_confirm": True, "command": args.get("command")}
        return {"ok": True}

    monkeypatch.setattr(agent, "_chat", fake_chat)
    messages: list[dict[str, Any]] = []
    reply = agent._loop(messages, None, timeout=1, rounds=3, invoke=invoke)
    assert reply == "需要确认后才能继续。"
    assert calls == ["server_shell"]
    tool_ids = [item.get("tool_call_id") for item in messages if item.get("role") == "tool"]
    assert tool_ids == ["ssh", "doc"]
    skipped = messages[-1]["content"]
    assert "等待确认" in skipped
