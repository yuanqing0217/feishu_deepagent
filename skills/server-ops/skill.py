from __future__ import annotations

import re
from typing import Any, Callable

from agent.command_impact import classify_command, needs_detach
from agent.command_policy import is_safe_command
from agent.inbox import inbox
from agent.servers import (
    list_server_ids,
    probe_path,
    resolve_for_request,
    run_ssh,
    server_status,
    ssh_target,
)
from agent.ssh import ssh_configured
from agent.standby_sync import should_sync_after, sync_standby

NAME = "server-ops"

SYSTEM = """已加载 Skill「服务器运维」。
所有服务器均通过公网 SSH 控制；bot 运行在哪台与操作哪台无关。server 填配置里的 id/别名，或 auto 自动选机。
- server_shell：在指定服务器上执行 shell（不要包 ssh）。
- list_servers：各服务器 SSH 可达性与容器状态。
- probe_servers：比对多台服务器上某路径是否存在。
低风险立即执行；高风险等「确认」。会重建 bot 所在机容器时在后台执行。
识图、解二维码不要走 server_shell。面向用户只写结论，不要贴长终端输出。
"""

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "server_shell",
            "description": "在主/备服务器上经 SSH 执行 shell。server 可填 primary/standby/主/备，或 auto 自动选机。",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "完整 shell，例如 ls -la /root/test",
                    },
                    "server": {
                        "type": "string",
                        "description": "primary / standby / 主 / 备 / auto（默认 auto）",
                    },
                    "reason": {"type": "string", "description": "这条命令要解决什么"},
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_servers",
            "description": "列出已配置服务器及 SSH、双席容器、健康检查状态。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "probe_servers",
            "description": "在两台服务器上探测路径是否存在并返回预览。",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "例如 /root/test"},
                },
                "required": ["path"],
            },
        },
    },
]


def bind(ctx: dict[str, Any]) -> dict[str, Callable[..., dict[str, Any]]]:
    chat_id = str(ctx.get("chat_id") or "")
    goal = str(ctx.get("user_text") or "")
    open_id = str(ctx.get("user_open_id") or "")
    execute = bool(ctx.get("execute"))
    on_long = ctx.get("on_long")

    def _run_on_server(
        command: str,
        server_id: str,
        reason: str,
        force_execute: bool = False,
    ) -> dict[str, Any]:
        impact = classify_command(command, server_id)
        level = str(impact.get("level") or "none")
        if level == "fatal":
            return {
                "ok": False,
                "blocked": True,
                "impact": impact,
                "command": command,
                "server_id": server_id,
                "target": ssh_target(server_id),
                "error": (
                    f"拒绝执行：{impact.get('reason') or '这条命令会让双席停掉且不会自己起来。'}"
                ),
            }
        if not force_execute and not execute and not is_safe_command(command):
            if not chat_id:
                return {"ok": False, "error": "缺少会话 ID，无法等待确认。"}
            inbox.put_ssh(
                chat_id,
                command,
                reason,
                goal=goal,
                server_id=server_id,
                open_id=open_id,
            )
            hint = "高风险命令已登记，尚未执行。请用户回复「确认」或「取消」。"
            if level == "restart":
                hint = (
                    "这条命令会重建双席容器，确认后将在宿主机后台执行。"
                    "当前连接可能短暂断开。请回复「确认」或「取消」。"
                )
            return {
                "ok": True,
                "waiting_confirm": True,
                "command": command,
                "reason": reason,
                "server_id": server_id,
                "target": ssh_target(server_id),
                "safe": False,
                "impact": impact,
                "hint": hint,
            }
        result = run_ssh(
            command,
            server_id=server_id,
            on_long=on_long,
            detach=needs_detach(command, server_id),
        )
        result["reason"] = reason
        result["safe"] = is_safe_command(command)
        result["impact"] = impact
        if should_sync_after(command, server_id, result):
            sync_info = sync_standby(on_long=on_long)
            result["standby_sync"] = sync_info
        return result

    def server_shell(
        command: str = "",
        reason: str = "",
        server: str = "auto",
        **_kw: Any,
    ) -> dict[str, Any]:
        command = (command or "").strip()
        if not command:
            return {"ok": False, "error": "命令为空"}
        if not ssh_configured():
            return {
                "ok": False,
                "error": "未配置 SSH。请在 data/servers.json 或 .env 填写主备服务器连接信息。",
            }
        if _is_qr_install(command):
            return {
                "ok": False,
                "blocked": True,
                "command": command,
                "error": (
                    "解二维码请用 decode_qr。飞书里的照片在机器人会话里，不在宿主机上，"
                    "装 zbar 也扫不到那张图。"
                ),
            }
        targets, meta = resolve_for_request(goal, command, server)
        if meta.get("error"):
            return {"ok": False, "error": meta["error"], "meta": meta}
        if not targets:
            return {"ok": False, "error": "未能选择目标服务器", "meta": meta}

        if len(targets) == 1:
            out = _run_on_server(command, targets[0], reason)
            out["resolve"] = meta
            return out

        if not is_safe_command(command):
            return {
                "ok": False,
                "error": "这条命令需要确认，且匹配到多台服务器。请指定一台服务器后再发一次。",
                "targets": targets,
                "resolve": meta,
            }

        merged: dict[str, Any] = {"ok": True, "multi": True, "resolve": meta, "results": []}
        for sid in targets:
            part = _run_on_server(command, sid, reason)
            merged["results"].append(part)
            if not part.get("ok"):
                merged["ok"] = False
        return merged

    def list_servers(**_kw: Any) -> dict[str, Any]:
        if not ssh_configured():
            return {"ok": False, "error": "未配置 SSH"}
        rows = server_status()
        return {"ok": True, "servers": rows}

    def probe_servers(path: str = "", **_kw: Any) -> dict[str, Any]:
        path = (path or "").strip()
        if not path:
            return {"ok": False, "error": "path 为空"}
        if not ssh_configured():
            return {"ok": False, "error": "未配置 SSH"}
        probes = probe_path(path)
        return {"ok": True, "path": path, "probes": probes}

    return {
        "server_shell": server_shell,
        "list_servers": list_servers,
        "probe_servers": probe_servers,
    }


_QR_INSTALL_RE = re.compile(r"\b(zbarimg|zbar-tools|zbar|zxing|qrencode)\b", re.I)


def _is_qr_install(command: str) -> bool:
    return bool(_QR_INSTALL_RE.search(command or ""))
