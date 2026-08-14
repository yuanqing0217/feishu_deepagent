from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from agent.tools import FeishuTools

WEEKDAYS = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
TZ_FALLBACK = timezone(timedelta(hours=8))

SYSTEM = """你是「双席」职场 Deep Agent。用户在飞书里给你一句话、一段纪要，或一份已解析的 Word/PDF 附件。
系统已提供当前北京时间，问几点、今天几号、星期几，直接用这条时间回答，禁止编造或使用训练数据里的旧日期。
其他时区先调用 get_current_time。
若消息里带了附件正文，必须按用户指令处理该附件，不要忽略，也不要把全文贴回聊天。
先规划再执行：需要落文档就调用 create_doc，需要待办就调用 create_task。
可以连续调用多个工具。全部完成后用中文给出简短结果，带上文档和任务链接。
不要编造链接。普通闲聊可以直接用文字回答，不必调工具。
"""


def get_zone(tz_name: str):
    try:
        return ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, Exception):
        if tz_name in ("Asia/Shanghai", "Asia/Chongqing", "PRC"):
            return TZ_FALLBACK
        raise


def format_now(tz_name: str = "Asia/Shanghai") -> dict[str, Any]:
    try:
        zone = get_zone(tz_name)
    except Exception:
        zone = TZ_FALLBACK
        tz_name = "Asia/Shanghai"
    now = datetime.now(zone)
    weekday = WEEKDAYS[now.weekday()]
    return {
        "timezone": tz_name,
        "iso": now.isoformat(timespec="seconds"),
        "display": f"{now.year}年{now.month}月{now.day}日 {weekday} {now:%H:%M}",
        "date": now.strftime("%Y-%m-%d"),
        "time": now.strftime("%H:%M:%S"),
        "weekday": weekday,
    }


TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_current_time",
            "description": "获取指定时区的当前真实日期和时间。问几点、今天几号、某地现在的时间时使用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "timezone": {
                        "type": "string",
                        "description": "IANA 时区，默认 Asia/Shanghai。东京用 Asia/Tokyo。",
                    }
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_doc",
            "description": "把会议结论写成飞书云文档，并分享给当前用户。",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "markdown": {"type": "string", "description": "文档正文，分段即可"},
                },
                "required": ["title", "markdown"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_task",
            "description": "为当前用户创建一条飞书任务。",
            "parameters": {
                "type": "object",
                "properties": {
                    "summary": {"type": "string"},
                    "description": {"type": "string"},
                },
                "required": ["summary"],
            },
        },
    },
]


def resolve_chat_url(base: str) -> str:
    base = base.rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    if base.endswith("/v1") or base.endswith("/v3"):
        return f"{base}/chat/completions"
    return f"{base}/v1/chat/completions"


class DeepAgent:
    def __init__(self, tools: FeishuTools) -> None:
        self.tools = tools
        self.chat_url = resolve_chat_url(os.getenv("LLM_BASE_URL", "https://api.deepseek.com"))
        self.api_key = os.getenv("LLM_API_KEY", "").strip()
        self.model = os.getenv("LLM_MODEL", "deepseek-chat").strip()

    @property
    def ready(self) -> bool:
        return bool(self.api_key)

    def run(
        self,
        user_text: str,
        user_open_id: str,
        document_name: str = "",
        document_text: str = "",
    ) -> str:
        if not self.ready:
            return "收发已经通了。下一步请在 .env 里配置 LLM_API_KEY，并开通云文档、任务权限后再发一版。"

        now = format_now()
        user_content = user_text
        if document_text:
            user_content = (
                f"用户指令：{user_text or '请总结这份文档的要点'}\n\n"
                f"附件《{document_name or '未命名'}》正文如下：\n{document_text}"
            )
        timeout = 120.0 if document_text else 60.0
        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": f"{SYSTEM}\n当前北京时间：{now['display']}（{now['iso']}）。",
            },
            {"role": "user", "content": user_content},
        ]
        dispatch: dict[str, Callable[..., dict[str, Any]]] = {
            "get_current_time": lambda **kw: format_now(kw.get("timezone") or "Asia/Shanghai"),
            "create_doc": lambda **kw: self.tools.create_doc(
                title=kw.get("title", "会议纪要"),
                markdown=kw.get("markdown", user_text),
                share_open_id=user_open_id,
            ),
            "create_task": lambda **kw: self.tools.create_task(
                summary=kw.get("summary", "待办"),
                description=kw.get("description", ""),
                assignee_open_id=user_open_id,
            ),
        }

        with httpx.Client(timeout=timeout) as http:
            for _ in range(8):
                data = self._chat(http, messages)
                choice = data["choices"][0]["message"]
                messages.append(choice)
                tool_calls = choice.get("tool_calls") or []
                if not tool_calls:
                    return (choice.get("content") or "已完成。").strip()
                for call in tool_calls:
                    name = call["function"]["name"]
                    raw_args = call["function"].get("arguments") or "{}"
                    try:
                        args = json.loads(raw_args)
                    except json.JSONDecodeError:
                        args = {}
                    result = dispatch.get(name, lambda **_kw: {"ok": False, "error": f"unknown tool {name}"})(**args)
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call["id"],
                            "content": json.dumps(result, ensure_ascii=False),
                        }
                    )
        return "处理轮次过多，已停止。请把需求拆短再发一次。"

    def _chat(self, http: httpx.Client, messages: list[dict[str, Any]]) -> dict[str, Any]:
        resp = http.post(
            self.chat_url,
            headers={"Authorization": f"Bearer {self.api_key}"},
            json={
                "model": self.model,
                "messages": messages,
                "tools": TOOLS,
                "tool_choice": "auto",
                "thinking": {"type": "disabled"},
            },
        )
        resp.raise_for_status()
        return resp.json()
