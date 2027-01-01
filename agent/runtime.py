from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from agent.command_impact import needs_detach
from agent.imagegen import generate_image
from agent.inbox import inbox
from agent.memory import chat_memory, image_to_data_url, sniff_mime
from agent.qrdecode import decode_images
from agent.skills import load_skills, merge_tools, skill_system
from agent.ssh import ssh_configured
from agent.tools import FeishuTools

WEEKDAYS = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
TZ_FALLBACK = timezone(timedelta(hours=8))

SYSTEM = """你是「双席」职场 Deep Agent。用户在飞书里闲聊、发纪要、发 Word/PDF，或拍一张照片来问。
系统已提供当前北京时间，问几点、今天几号、星期几，直接用这条时间回答，禁止编造或使用训练数据里的旧日期。
其他时区先调用 get_current_time。
若带了近期对话，承接同一话题；若标明是新对话，不要使用未提供的旧上下文。
若消息里带了照片，必须结合图片回答，不要假装看不见，也不要把原图描述成一篇长文。
用户要画图、生成海报/头像/插画，或把描述画出来时，调用 generate_image；prompt 写成完整画面（主体、风格、构图、色彩）。不必指定用哪个生图模型。图会直接发到飞书，最终回复只需一句短说明，不要输出图片链接。
看图、解释已有照片不要调用 generate_image。
用户问二维码内容、跳转链接、扫出来是什么时，调用 decode_qr，把解码出的原文（URL 或文本）告诉用户。不要为了解码去宿主机 apt-get / 安装 zbar，聊天里的图不在那台机器上。
若消息里带了附件正文，必须按用户指令处理该附件，不要忽略，也不要把全文贴回聊天。
已加载的 Skill 按各自说明使用。服务器运维走 server_shell / list_servers / probe_servers：未指明主备时工具会自动比对两台服务器再执行。低风险命令直接执行，高风险等确认。识图、解二维码不要走 server_shell。
先规划再执行：需要落文档就调用 create_doc。
用户说提醒我、待办、任务、看看待办、完成某件事时走飞书任务：
- 创建用 create_task。summary 只写要做的事，禁止把「下午一点」「明天」写进标题。时间放 due；用户要提醒则设 remind_minutes，到点提醒填 0。
- 查看用 list_tasks。
- 勾掉/完成用 complete_task，用标题关键词匹配。
飞书任务中心会显示截止时间和提醒。回复里写清标题、截止时间和任务链接。
给用户的最终回复用 Markdown：加粗、列表、分级标题都可以，飞书会渲染。不要输出 HTML，不要用 --- 分隔线。
不要复述每条命令，不要粘贴完整日志。全部完成后用中文给出结果，带上文档和任务链接。
普通闲聊可以直接用文字回答，不必调工具。不要编造链接。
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
            "description": "为当前用户创建一条飞书任务。标题只写事情本身；时间必须放 due，不要写进 summary。",
            "parameters": {
                "type": "object",
                "properties": {
                    "summary": {
                        "type": "string",
                        "description": "任务标题，只写要做的事，例如「实现自行迭代更新」。不要写时间。",
                    },
                    "description": {"type": "string"},
                    "due": {
                        "type": "string",
                        "description": "截止时间。可写自然语言（今天下午一点、明天9点、下周一）或 2026-08-19 13:00。用户说了几点/哪天就必须填。",
                    },
                    "remind_minutes": {
                        "type": "integer",
                        "description": "截止前多少分钟提醒。到点提醒填 0，提前半小时填 30。用户说提醒我时必填。",
                    },
                },
                "required": ["summary"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_tasks",
            "description": "查看当前用户由双席创建的飞书待办。用户问待办、任务列表、还有什么没做时使用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "completed": {
                        "type": "boolean",
                        "description": "false 只看未完成（默认），true 只看已完成。不传则只看未完成。",
                    },
                    "query": {"type": "string", "description": "按标题关键词筛选，可空。"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "complete_task",
            "description": "把一条未完成待办标为已完成。用标题关键词或任务 guid。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "任务标题关键词，例如「自行迭代」。"},
                    "guid": {"type": "string", "description": "已知任务 guid 时直接填。"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_image",
            "description": "按文字描述生成一张图片并发送到当前飞书会话。用户说画、生成海报、做头像、画一张图时使用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "prompt": {
                        "type": "string",
                        "description": "画面描述，写清主体、风格、构图、色彩。",
                    },
                    "quality": {
                        "type": "string",
                        "enum": ["auto", "lite", "pro", "4k"],
                        "description": "一般留 auto。日常草图 lite，海报/精修 pro，要 4K 用 4k。",
                    },
                    "size": {
                        "type": "string",
                        "enum": ["1:1", "16:9", "9:16", "2K", "4K"],
                        "description": "比例或清晰度。头像 1:1，壁纸竖图 9:16，横图 16:9，超清 4K。",
                    },
                    "reference": {
                        "type": "boolean",
                        "description": "true 表示按用户刚发的照片来改/融合，而不是纯文生图。",
                    },
                },
                "required": ["prompt"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "decode_qr",
            "description": "解码当前会话里最近照片中的二维码，返回原始内容（URL 或文本）。用户问二维码链接、扫码结果时使用。",
            "parameters": {"type": "object", "properties": {}},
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
        self.vision_model = os.getenv("VISION_MODEL", "doubao-seed-evolving").strip()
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
        message_id: str = "",
        parent_id: str = "",
        images: list[dict[str, Any]] | None = None,
        on_long: Callable[[str], None] | None = None,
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
        incoming = list(images or [])
        decision = "new"
        history: list[dict[str, str]] = []
        attach: list[dict[str, Any]] = []
        if chat_id and not document_text:
            decision = chat_memory.decide(
                chat_id, user_text, parent_id=parent_id, classify=self._classify_topic
            )
            print(f"topic {decision} chat={chat_id}")
            if decision == "new":
                chat_memory.begin(chat_id, images=incoming)
                attach = incoming
            else:
                for img in incoming:
                    chat_memory.put_image(chat_id, img)
                attach = chat_memory.images(chat_id)
                history = chat_memory.history_messages(chat_id)
        elif incoming:
            attach = incoming

        if attach and not self.vision_model:
            return "还没配置识图模型。请在 .env 里设置 VISION_MODEL=doubao-seed-evolving。"

        model = self.vision_model if attach else self.model
        timeout = 120.0 if document_text or attach else 60.0
        extra = skill_system(self.skills)
        topic_hint = "本次为新对话，不要使用未提供的旧上下文。"
        if decision == "continue" and history:
            topic_hint = "本次为延续对话，请承接近期上下文。"
        elif attach:
            topic_hint = "用户正在围绕这些照片提问。"
        if attach and _wants_qr(user_text):
            decoded = decode_images(attach)
            if decoded.get("ok"):
                user_content = (
                    f"{user_content}\n\n系统已从照片解码二维码，原文如下，直接据此回答，"
                    f"不必再装软件：\n{json.dumps(decoded.get('payloads'), ensure_ascii=False)}"
                )
            else:
                user_content = (
                    f"{user_content}\n\n系统未能自动解出二维码（{decoded.get('error')}）。"
                    "可再调用 decode_qr。禁止为此去宿主机安装 zbar。"
                )
        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": (
                    f"{SYSTEM}\n{extra}\n{topic_hint}\n"
                    f"当前北京时间：{now['display']}（{now['iso']}）。"
                ).strip(),
            },
        ]
        messages.extend(history)
        messages.append(_user_message(user_content, attach))

        def invoke(name: str, args: dict[str, Any]) -> dict[str, Any]:
            result = self._dispatch(
                user_text,
                user_open_id,
                chat_id,
                execute=False,
                on_long=on_long,
                message_id=message_id,
            ).get(name, lambda **_kw: {"ok": False, "error": f"unknown tool {name}"})(**args)
            return result

        reply = self._loop(
            messages,
            None,
            timeout=timeout,
            rounds=8,
            invoke=invoke,
            model=model,
            has_images=bool(attach),
        )
        pending = inbox.peek_ssh(chat_id) if chat_id else None
        if pending:
            return (
                f"需要确认后执行：\n{pending.get('command')}\n"
                "回复「确认」或「取消」。"
            )
        if chat_id:
            chat_memory.remember(
                chat_id,
                user_text or ("请看这张照片。" if attach else ""),
                reply,
                message_id=message_id,
                extra_images=incoming,
            )
        return reply

    def run_server_ops(
        self,
        chat_id: str,
        user_open_id: str,
        goal: str,
        first_command: str,
        on_long: Callable[[str], None] | None = None,
        server_id: str = "",
    ) -> str:
        first_command = first_command.strip()
        from agent.command_impact import classify_command
        from agent.servers import run_ssh as servers_run_ssh

        sid = (server_id or "").strip()
        impact = classify_command(first_command, sid or None)
        if str(impact.get("level") or "") == "fatal":
            return (
                f"拒绝执行：{impact.get('reason') or '这条命令会让双席停掉且不会自己起来。'}"
            )
        first = servers_run_ssh(
            first_command,
            server_id=sid or None,
            on_long=on_long,
            detach=needs_detach(first_command, sid or None),
        )
        return _format_ssh_ops_reply(first, first_command, goal, sid)

    def _dispatch(
        self,
        user_text: str,
        user_open_id: str,
        chat_id: str,
        execute: bool,
        on_long: Callable[[str], None] | None = None,
        message_id: str = "",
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
                due=kw.get("due") or "",
                remind_minutes=kw.get("remind_minutes"),
                hint=user_text,
            ),
            "list_tasks": lambda **kw: self.tools.list_tasks(
                assignee_open_id=user_open_id,
                completed=kw.get("completed", False),
                query=kw.get("query") or "",
            ),
            "complete_task": lambda **kw: self.tools.complete_task(
                assignee_open_id=user_open_id,
                query=kw.get("query") or "",
                guid=kw.get("guid") or "",
            ),
            "generate_image": lambda **kw: self._generate_image(
                chat_id, message_id, on_long, user_text, **kw
            ),
            "decode_qr": lambda **_kw: decode_images(chat_memory.images(chat_id)),
        }
        ctx = {
            "chat_id": chat_id,
            "message_id": message_id,
            "user_text": user_text,
            "user_open_id": user_open_id,
            "execute": execute,
            "on_long": on_long,
        }
        for skill in self.skills:
            dispatch.update(skill.bind(ctx))
        return dispatch

    def _generate_image(
        self,
        chat_id: str,
        message_id: str,
        on_long: Callable[[str], None] | None,
        user_text: str = "",
        prompt: str = "",
        quality: str = "auto",
        size: str = "2K",
        reference: bool = False,
        **_kw: Any,
    ) -> dict[str, Any]:
        ref_bytes = None
        ref_mime = ""
        if reference and chat_id:
            items = chat_memory.images(chat_id)
            latest = items[-1] if items else None
            if latest and latest.get("data"):
                ref_bytes = latest["data"]
                ref_mime = str(latest.get("mime") or "")
        if on_long:
            on_long("正在画图，稍等。")
        result = generate_image(
            prompt,
            quality=quality,
            size=size,
            reference=ref_bytes,
            reference_mime=ref_mime,
            hint=user_text,
        )
        if not result.get("ok"):
            return {k: v for k, v in result.items() if k != "data"}
        payload = {
            "message_id": f"{message_id}-gen" if message_id else "generated",
            "name": "生成图",
            "mime": result.get("mime") or "image/jpeg",
            "data": result["data"],
        }
        try:
            sent = self.tools.send_image(chat_id, message_id, result["data"])
        except Exception as exc:
            print(f"send generated image failed: {exc}")
            if chat_id:
                chat_memory.put_undelivered(chat_id, payload)
            return {
                "ok": False,
                "error": (
                    f"图画好了，但发到飞书失败：{exc}。"
                    "开通并发布上传图片权限后，请回复「再发一次」，不必重新画。"
                ),
            }
        if not sent.get("ok"):
            if chat_id:
                chat_memory.put_undelivered(chat_id, payload)
            return {
                "ok": False,
                "error": (
                    f"{sent.get('error') or '图画好了，但没发出去。'}。"
                    "开通并发布上传图片权限后，请回复「再发一次」，不必重新画。"
                ),
            }
        if chat_id:
            chat_memory.put_image(chat_id, payload)
        return {
            "ok": True,
            "sent": True,
            "model": result.get("model"),
            "size": result.get("size"),
            "hint": "图片已发到飞书，给用户一句短说明即可。",
        }

    def _classify_topic(self, prompt: str) -> str:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": "只输出 continue 或 new。"},
                {"role": "user", "content": prompt},
            ],
            "max_tokens": 8,
            "temperature": 0,
        }
        if "deepseek" in self.model.lower():
            payload["thinking"] = {"type": "disabled"}
        with httpx.Client(timeout=15.0) as http:
            resp = http.post(
                self.chat_url,
                headers={"Authorization": f"Bearer {self.api_key}"},
                json=payload,
            )
            if resp.status_code >= 400:
                raise RuntimeError(resp.text[:300])
            choice = (resp.json().get("choices") or [{}])[0].get("message") or {}
            return _message_text(choice)

    def _loop(
        self,
        messages: list[dict[str, Any]],
        dispatch: dict[str, Callable[..., dict[str, Any]]] | None,
        timeout: float,
        rounds: int,
        invoke: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
        model: str = "",
        has_images: bool = False,
    ) -> str:
        model = model or self.model
        with httpx.Client(timeout=timeout) as http:
            for _ in range(rounds):
                data = self._chat(http, messages, model=model, has_images=has_images)
                choice = (data.get("choices") or [{}])[0].get("message") or {}
                messages.append(choice)
                tool_calls = choice.get("tool_calls") or []
                if not tool_calls:
                    return _message_text(choice) or "已完成。"
                waiting_confirm = False
                for call in tool_calls:
                    parsed = parse_tool_call(call)
                    if parsed is None:
                        continue
                    call_id, name, args, arg_error = parsed
                    if waiting_confirm:
                        result = {
                            "ok": False,
                            "skipped": True,
                            "error": "未执行：上一条命令正在等待确认。",
                        }
                    elif arg_error:
                        result = {"ok": False, "error": arg_error}
                    elif invoke is not None:
                        result = invoke(name, args)
                    else:
                        assert dispatch is not None
                        result = dispatch.get(
                            name, lambda **_kw: {"ok": False, "error": f"unknown tool {name}"}
                        )(**args)
                    if isinstance(result, dict) and result.get("waiting_confirm"):
                        waiting_confirm = True
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call_id,
                            "content": json.dumps(result, ensure_ascii=False),
                        }
                    )
                if waiting_confirm:
                    return "需要确认后才能继续。"
        return "处理轮次过多，已停止。请把需求拆短再发一次。"

    def _chat(
        self,
        http: httpx.Client,
        messages: list[dict[str, Any]],
        model: str = "",
        has_images: bool = False,
        allow_tools: bool = True,
    ) -> dict[str, Any]:
        model = model or self.model
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
        }
        if allow_tools and self.tool_specs:
            payload["tools"] = self.tool_specs
            payload["tool_choice"] = "auto"
        if "deepseek" in model.lower():
            payload["thinking"] = {"type": "disabled"}
        resp = http.post(
            self.chat_url,
            headers={"Authorization": f"Bearer {self.api_key}"},
            json=payload,
        )
        if resp.status_code >= 400 and allow_tools and has_images:
            print(f"vision+tools failed {resp.status_code}, retry without tools")
            return self._chat(http, messages, model=model, has_images=has_images, allow_tools=False)
        if resp.status_code >= 400:
            detail = (resp.text or "").strip().replace("\n", " ")[:800]
            raise RuntimeError(
                f"方舟接口 {resp.status_code}，模型 {model}。{detail or resp.reason_phrase}"
            )
        return resp.json()


def _format_ssh_ops_reply(
    result: dict[str, Any],
    command: str,
    goal: str,
    server_id: str = "",
) -> str:
    from agent.servers import ssh_target

    sid = server_id or str(result.get("server_id") or "")
    try:
        target = ssh_target(sid) if sid else "服务器"
    except Exception:
        target = str(result.get("server_label") or "服务器")
    label = str(result.get("server_label") or sid or "服务器")

    if result.get("detached"):
        return f"已在 **{label}**（{target}）后台执行：\n`{command}`\n完成后再通知你。"

    if not result.get("ok"):
        err = str(result.get("error") or result.get("stderr") or "未知错误").strip()
        return f"**{label}** 执行失败：\n`{command}`\n\n{err[:1500]}"

    out = (result.get("stdout") or "").strip()
    if not out and result.get("stderr"):
        out = str(result.get("stderr")).strip()
    head = f"已在 **{label}** 执行：\n`{command}`"
    if goal and goal != command:
        head = f"{head}\n目标：{goal}"
    if not out:
        return f"{head}\n\n成功（无输出）。"
    if len(out) > 3500:
        out = out[:3500] + "\n…（输出已截断）"
    return f"{head}\n\n```\n{out}\n```"


def _wants_qr(text: str) -> bool:
    return bool(re.search(r"二维码|扫码|QR\s*码|qr\s*code", text or "", re.I))


def _user_message(text: str, images: list[dict[str, Any]]) -> dict[str, Any]:
    text = (text or "").strip() or ("请看这张照片。" if images else "")
    if not images:
        return {"role": "user", "content": text}
    parts: list[dict[str, Any]] = []
    for img in images:
        raw = img.get("data")
        if not raw:
            continue
        mime = str(img.get("mime") or sniff_mime(raw))
        parts.append({"type": "image_url", "image_url": {"url": image_to_data_url(raw, mime)}})
    parts.append({"type": "text", "text": text})
    return {"role": "user", "content": parts}


def parse_tool_arguments(raw_args: Any) -> tuple[dict[str, Any] | None, str]:
    if raw_args is None or raw_args == "":
        return {}, ""
    if isinstance(raw_args, dict):
        return raw_args, ""
    if not isinstance(raw_args, str):
        return None, "工具参数必须是 JSON 对象。"
    try:
        parsed = json.loads(raw_args)
    except json.JSONDecodeError:
        return {}, ""
    if isinstance(parsed, dict):
        return parsed, ""
    return None, "工具参数必须是 JSON 对象。"


def parse_tool_call(
    call: Any,
) -> tuple[str, str, dict[str, Any], str] | None:
    if not isinstance(call, dict):
        return None
    call_id = str(call.get("id") or "").strip()
    function = call.get("function")
    if not call_id or not isinstance(function, dict):
        return None
    name = str(function.get("name") or "").strip()
    if not name:
        return None
    args, error = parse_tool_arguments(function.get("arguments"))
    return call_id, name, args or {}, error


def _message_text(choice: dict[str, Any]) -> str:
    content = choice.get("content")
    if isinstance(content, str) and content.strip():
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                parts.append(str(item.get("text") or ""))
        text = "".join(parts).strip()
        if text:
            return text
    return ""
