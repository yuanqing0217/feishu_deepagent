from __future__ import annotations

from typing import Any, Callable

from agent.command_policy import is_safe_command
from agent.inbox import inbox
from agent.ssh import run_ssh, ssh_configured, ssh_target

NAME = "server-ops"

SYSTEM = """已加载 Skill「服务器运维」。
用户要查看或改动这台宿主机时，调用 server_shell。
command 写宿主机上要执行的 shell，例如 ls /root、mkdir -p /root/飞书目录。不要再包一层 ssh，也不要写公网 IP 和端口；工具已经连上这台机器。
ls、pwd、cat、mkdir、echo 等低风险命令会立即执行；根据输出继续下一步，不必等确认。
rm、mv、chmod、关机等高风险命令必须等用户回复「确认」。
面向用户的回复只要结论：做了什么、结果如何。不要列出每一步命令，不要粘贴完整终端输出。
"""

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "server_shell",
            "description": "在宿主机经 SSH 执行一条 shell 命令。低风险命令立即执行并返回输出；高风险命令先登记，等用户回复「确认」。",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "完整 shell 命令，例如 ls -la /root 或 mkdir -p /root/test",
                    },
                    "reason": {"type": "string", "description": "这条命令要解决什么"},
                },
                "required": ["command"],
            },
        },
    }
]


def bind(ctx: dict[str, Any]) -> dict[str, Callable[..., dict[str, Any]]]:
    chat_id = str(ctx.get("chat_id") or "")
    goal = str(ctx.get("user_text") or "")
    execute = bool(ctx.get("execute"))
    on_long = ctx.get("on_long")

    def server_shell(command: str = "", reason: str = "", **_kw: Any) -> dict[str, Any]:
        command = (command or "").strip()
        if not command:
            return {"ok": False, "error": "命令为空"}
        if not ssh_configured():
            return {
                "ok": False,
                "error": "未配置 SSH。请在服务器 .env 填写 SSH_HOST、SSH_USER，以及 SSH_KEY_PATH 或 SSH_PASSWORD。",
            }
        if not execute and not is_safe_command(command):
            if not chat_id:
                return {"ok": False, "error": "缺少会话 ID，无法等待确认。"}
            inbox.put_ssh(chat_id, command, reason, goal=goal)
            return {
                "ok": True,
                "waiting_confirm": True,
                "command": command,
                "reason": reason,
                "target": ssh_target(),
                "safe": False,
                "hint": "高风险命令已登记，尚未执行。向用户写出这条命令，请回复「确认」或「取消」。",
            }
        result = run_ssh(command, on_long=on_long)
        result["reason"] = reason
        result["safe"] = is_safe_command(command)
        return result

    return {"server_shell": server_shell}
