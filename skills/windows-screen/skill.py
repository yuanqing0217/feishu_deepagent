from __future__ import annotations

from typing import Any

from agent.win_agent_api import hub

NAME = "windows-screen"

SYSTEM = """已加载 Skill「Windows 截屏」。
用户要看 Windows 电脑屏幕、截屏、桌面画面时，调用 windows_screenshot。
不要用 server_shell 去截 Linux 屏冒充。Agent 离线或超时时把错误原样告诉用户。
"""

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "windows_screenshot",
            "description": (
                "请求已连接的 Windows 出站 Agent 截取桌面，并把图片发到当前飞书会话。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "monitor": {
                        "type": "integer",
                        "description": "显示器索引，0 为主屏；不填则用 Agent 默认。",
                    },
                    "timeout_sec": {
                        "type": "number",
                        "description": "等待截屏回传的秒数，默认 45。",
                    },
                },
                "required": [],
            },
        },
    }
]


def bind(ctx: dict[str, Any]) -> dict[str, Any]:
    chat_id = str(ctx.get("chat_id") or "")
    message_id = str(ctx.get("message_id") or "")
    on_long = ctx.get("on_long")

    def windows_screenshot(
        monitor: int | None = None,
        timeout_sec: float = 45.0,
        **_kw: Any,
    ) -> dict[str, Any]:
        if not hub.enabled():
            return {
                "ok": False,
                "error": "未启用 Windows Agent API。请在服务器 .env 设置 WIN_AGENT_TOKEN。",
            }
        if not chat_id:
            return {"ok": False, "error": "缺少会话 ID，无法把截屏发回飞书。"}
        if not hub.agent_online():
            return {
                "ok": False,
                "error": (
                    "Windows Agent 未在线。请在 Windows 上启动 windows_agent，"
                    "并确认能访问 bot 公网地址（health 端口）。"
                ),
                "status": hub.online_info(),
            }
        job = hub.create_job(
            chat_id=chat_id,
            message_id=message_id,
            monitor=monitor if isinstance(monitor, int) else None,
            ttl=max(30.0, float(timeout_sec or 45) + 15.0),
        )
        if on_long:
            on_long("正在向 Windows 请求截屏…")
        result = hub.wait_job(job.job_id, timeout=float(timeout_sec or 45))
        if not result.get("ok"):
            return result
        send_info = result.get("send") or {}
        if result.get("sent") or send_info.get("ok") or send_info.get("image_key"):
            return {
                "ok": True,
                "sent": True,
                "job_id": job.job_id,
                "bytes": result.get("bytes"),
                "hint": "截屏已发到飞书，给用户一句短说明即可，不要再说权限不足。",
            }
        err = send_info.get("error") or "截屏已拿到但未能发到飞书。"
        return {
            "ok": False,
            "sent": False,
            "job_id": job.job_id,
            "bytes": result.get("bytes"),
            "error": err,
        }

    return {"windows_screenshot": windows_screenshot}
