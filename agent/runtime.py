from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from agent.skills import load_skills, merge_tools, skill_system
from agent.ssh import format_ssh_result, run_ssh
from agent.tools import FeishuTools

WEEKDAYS = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
TZ_FALLBACK = timezone(timedelta(hours=8))

SYSTEM = """你是「双席」职场 Deep Agent。用户在飞书里给你一句话、一段纪要，或一份已解析的 Word/PDF 附件。
系统已提供当前北京时间，问几点、今天几号、星期几，直接用这条时间回答，禁止编造或使用训练数据里的旧日期。
其他时区先调用 get_current_time。
若消息里带了附件正文，必须按用户指令处理该附件，不要忽略，也不要把全文贴回聊天。
已加载的 Skill 按各自说明使用。服务器运维走 server_shell：低风险命令直接执行并回显，高风险命令等用户确认。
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
        self.skills = load_skills()
        self.tool_specs = merge_tools(TOOLS, self.skills)

    @property
    def ready(self) -> bool:
        return bool(self.api_key)

    def run(
        self,
        user_text: str,
        user_open_id: str,
        document_name: str = "",
        document_text: str = "",
        chat_id: str = "",
        on_step: Callable[[str], None] | None = None,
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
        extra = skill_system(self.skills)
        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": f"{SYSTEM}\n{extra}\n当前北京时间：{now['display']}（{now['iso']}）。".strip(),
            },
            {"role": "user", "content": user_content},
        ]
        def invoke(name: str, args: dict[str, Any]) -> dict[str, Any]:
            if name == "server_shell" and on_step and args.get("command"):
                on_step(f"正在执行：{args.get('command')}")
            result = self._dispatch(user_text, user_open_id, chat_id, execute=False).get(
                name, lambda **_kw: {"ok": False, "error": f"unknown tool {name}"}
            )(**args)
            if name == "server_shell" and on_step:
                if result.get("waiting_confirm"):
                    on_step(
                        f"这条命令需要确认后才执行：{result.get('command')}\n回复「确认」或「取消」。"
                    )
                elif "command" in result or result.get("stdout") is not None:
                    on_step(format_ssh_result(result))
            return result

        return self._loop(messages, None, timeout=timeout, rounds=8, invoke=invoke)

    def run_server_ops(
        self,
        chat_id: str,
        user_open_id: str,
        goal: str,
        first_command: str,
        on_step: Callable[[str], None] | None = None,
    ) -> str:
        first_command = first_command.strip()
        if on_step:
            on_step(f"正在经 SSH 执行：{first_command}")
        first = run_ssh(first_command)
        if on_step:
            on_step(format_ssh_result(first))
        now = format_now()
        extra = skill_system(self.skills)
        user_content = (
            f"用户目标：{goal or first_command}\n"
            f"用户已回复确认。第一条命令已经执行，结果如下，请根据输出继续调用 server_shell，"
            f"直到任务完成。不要再要求确认。\n"
            f"{json.dumps(first, ensure_ascii=False)}"
        )
        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": (
                    f"{SYSTEM}\n{extra}\n当前北京时间：{now['display']}（{now['iso']}）。\n"
                    "server_shell 现在会立即执行。"
                ).strip(),
            },
            {"role": "user", "content": user_content},
        ]

        def dispatch_with_log(name: str, args: dict[str, Any]) -> dict[str, Any]:
            if name == "server_shell" and on_step:
                on_step(f"继续执行：{args.get('command') or ''}")
            result = self._dispatch(goal, user_open_id, chat_id, execute=True).get(
                name, lambda **_kw: {"ok": False, "error": f"unknown tool {name}"}
            )(**args)
            if name == "server_shell" and on_step:
                on_step(format_ssh_result(result) if "command" in result else json.dumps(result, ensure_ascii=False))
            return result

        return self._loop(
            messages,
            None,
            timeout=180.0,
            rounds=10,
            invoke=dispatch_with_log,
        )

    def _dispatch(
        self,
        user_text: str,
        user_open_id: str,
        chat_id: str,
        execute: bool,
    ) -> dict[str, Callable[..., dict[str, Any]]]:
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
        ctx = {"chat_id": chat_id, "user_text": user_text, "execute": execute}
        for skill in self.skills:
            dispatch.update(skill.bind(ctx))
        return dispatch

    def _loop(
        self,
        messages: list[dict[str, Any]],
        dispatch: dict[str, Callable[..., dict[str, Any]]] | None,
        timeout: float,
        rounds: int,
        invoke: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
    ) -> str:
        with httpx.Client(timeout=timeout) as http:
            for _ in range(rounds):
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
                    if invoke is not None:
                        result = invoke(name, args)
                    else:
                        assert dispatch is not None
                        result = dispatch.get(
                            name, lambda **_kw: {"ok": False, "error": f"unknown tool {name}"}
                        )(**args)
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
                "tools": self.tool_specs,
                "tool_choice": "auto",
                "thinking": {"type": "disabled"},
            },
        )
        if resp.status_code >= 400:
            detail = (resp.text or "").strip().replace("\n", " ")[:800]
            raise RuntimeError(
                f"方舟接口 {resp.status_code}，模型 {self.model}。{detail or resp.reason_phrase}"
            )
        return resp.json()
