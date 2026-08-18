"""Feishu long connection: Deep Agent, including Word/PDF and photos."""

from __future__ import annotations

import json
import os
import re
import sys
import threading
from pathlib import Path

import lark_oapi as lark
from lark_oapi.api.im.v1 import (
    CreateMessageRequest,
    CreateMessageRequestBody,
    ReplyMessageRequest,
    ReplyMessageRequestBody,
)

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.env import load_env
from agent.extract import extract_text
from agent.imagegen import model_catalog
from agent.inbox import (
    inbox,
    is_clear_command,
    is_confirm_command,
    looks_like_instruction,
    wants_incoming_file,
)
from agent.memory import MAX_IMAGE_BYTES, chat_memory, is_resend_command, sniff_mime
from agent.runtime import DeepAgent
from agent.ssh import ssh_configured
from agent.tools import FeishuTools

MAX_FILE_BYTES = 20 * 1024 * 1024
CARD_TEXT_LIMIT = 28000
MD_HINT_RE = re.compile(
    r"(\*\*[^*]+\*\*|__[^_]+__|^#{1,6}\s|^\s*[-*]\s|^\s*\d+\.\s|```|^\s*> |\[[^\]]+\]\([^)]+\))",
    re.M,
)

api_client: lark.Client | None = None
agent: DeepAgent | None = None


def send_text(chat_id: str, message_id: str, text: str) -> None:
    text = (text or "").strip()
    if not text or api_client is None:
        return
    cleaned = _prepare_markdown(text)
    if _looks_like_markdown(cleaned):
        if _send_payload(chat_id, message_id, "interactive", _markdown_card_v2(cleaned)):
            return
        print(f"markdown card v2 failed chat={chat_id}, try v1")
        if _send_payload(chat_id, message_id, "interactive", _markdown_card_v1(cleaned)):
            return
        print(f"markdown card failed chat={chat_id}, fallback to text")
    _send_payload(chat_id, message_id, "text", {"text": cleaned})


def _looks_like_markdown(text: str) -> bool:
    if len(text) < 8:
        return False
    return bool(MD_HINT_RE.search(text)) or "\n- " in text or "\n* " in text


def _prepare_markdown(text: str) -> str:
    text = text.replace("\r\n", "\n").strip()
    text = re.sub(r"^\s*-{3,}\s*$", "", text, flags=re.M)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _preview_line(text: str) -> str:
    line = text.splitlines()[0] if text else "双席"
    line = re.sub(r"[#*_>`]+", "", line).strip()
    return (line or "双席")[:80]


def _markdown_card_v2(text: str) -> dict:
    return {
        "schema": "2.0",
        "config": {
            "update_multi": True,
            "width_mode": "fill",
            "summary": {"content": _preview_line(text)},
        },
        "body": {
            "direction": "vertical",
            "elements": [{"tag": "markdown", "content": text[:CARD_TEXT_LIMIT]}],
        },
    }


def _markdown_card_v1(text: str) -> dict:
    return {
        "config": {"wide_screen_mode": True},
        "elements": [{"tag": "div", "text": {"tag": "lark_md", "content": text[:CARD_TEXT_LIMIT]}}],
    }


def _send_payload(chat_id: str, message_id: str, msg_type: str, body: dict) -> bool:
    if api_client is None:
        return False
    content = json.dumps(body, ensure_ascii=False)
    if message_id:
        reply = (
            ReplyMessageRequest.builder()
            .message_id(message_id)
            .request_body(
                ReplyMessageRequestBody.builder().msg_type(msg_type).content(content).build()
            )
            .build()
        )
        response = api_client.im.v1.message.reply(reply)
        if response.success():
            return True
        print(f"reply failed chat={chat_id} type={msg_type} code={response.code} msg={response.msg}")
    if not chat_id:
        return False
    send = (
        CreateMessageRequest.builder()
        .receive_id_type("chat_id")
        .request_body(
            CreateMessageRequestBody.builder()
            .receive_id(chat_id)
            .msg_type(msg_type)
            .content(content)
            .build()
        )
        .build()
    )
    created = api_client.im.v1.message.create(send)
    if created.success():
        return True
    print(f"create message failed chat={chat_id} type={msg_type} code={created.code} msg={created.msg}")
    return False


def sender_open_id(sender) -> str:
    if sender is not None and sender.sender_id is not None:
        return sender.sender_id.open_id or ""
    return ""


def parse_file_payload(content: str) -> tuple[str, str]:
    try:
        data = json.loads(content or "{}")
    except json.JSONDecodeError:
        return "", ""
    name = data.get("file_name") or data.get("name") or "未命名"
    key = data.get("file_key") or data.get("file_id") or ""
    return str(key), str(name)


def run_agent(
    user_text: str,
    open_id: str,
    document_name: str = "",
    document_text: str = "",
    chat_id: str = "",
    message_id: str = "",
    parent_id: str = "",
    images: list | None = None,
) -> str:
    if agent is None or not agent.ready:
        return "模型还没就绪，请稍后再试。"
    on_long = None
    if chat_id and message_id:
        on_long = lambda msg: send_text(chat_id, message_id, msg)
    return agent.run(
        user_text,
        open_id,
        document_name=document_name,
        document_text=document_text,
        chat_id=chat_id,
        message_id=message_id,
        parent_id=parent_id,
        images=images,
        on_long=on_long,
    )


def ingest_file(chat_id: str, message_id: str, open_id: str, file_key: str, file_name: str) -> None:
    if agent is None or agent.tools is None:
        send_text(chat_id, message_id, "模型还没就绪，请稍后再试。")
        return
    send_text(chat_id, message_id, f"正在读取《{file_name}》…")
    try:
        raw = agent.tools.download_message_file(message_id, file_key)
    except Exception as exc:
        print(f"download file failed: {exc}")
        send_text(chat_id, message_id, f"文件下载失败：{exc}")
        return
    if len(raw) > MAX_FILE_BYTES:
        send_text(chat_id, message_id, "文件超过 20MB，请先压缩或拆开再发。")
        return
    parsed = extract_text(file_name, raw)
    if not parsed.get("ok"):
        send_text(chat_id, message_id, str(parsed.get("error") or "无法读取这份文件。"))
        return
    doc = {
        "message_id": message_id,
        "name": file_name,
        "text": parsed["text"],
    }
    intent = inbox.pop_intent(chat_id)
    if intent:
        inbox.clear(chat_id)
        send_text(
            chat_id,
            message_id,
            run_agent(intent, open_id, file_name, str(parsed["text"]), chat_id=chat_id, message_id=message_id),
        )
        return
    inbox.put_file(chat_id, doc)
    send_text(
        chat_id,
        message_id,
        f"已收到《{file_name}》。文件和文字只能分开发，接下来任选一种方式告诉我怎么处理：\n"
        "1. 直接发下一句，例如：总结要点并写成云文档\n"
        "2. 长按这份文件 → 回复 → 写下指令（有多份文件时用这个）\n"
        "说「不用了」可取消。",
    )


def handle_file_message(chat_id: str, message_id: str, open_id: str, content: str) -> None:
    try:
        file_key, file_name = parse_file_payload(content)
        if not file_key:
            send_text(chat_id, message_id, "没有读到文件，请再发一次。")
            return
        ingest_file(chat_id, message_id, open_id, file_key, file_name)
    except Exception as exc:
        print(f"file handler failed: {exc}")
        send_text(chat_id, message_id, f"处理文件失败：{exc}")


def parse_image_payload(content: str) -> str:
    try:
        data = json.loads(content or "{}")
    except json.JSONDecodeError:
        return ""
    return str(data.get("image_key") or data.get("file_key") or "")


def ingest_image(chat_id: str, message_id: str, open_id: str, image_key: str) -> None:
    if agent is None or agent.tools is None:
        send_text(chat_id, message_id, "模型还没就绪，请稍后再试。")
        return
    try:
        raw = agent.tools.download_message_file(message_id, image_key, kind="image")
    except Exception as exc:
        print(f"download image failed: {exc}")
        send_text(chat_id, message_id, f"照片下载失败：{exc}")
        return
    if len(raw) > MAX_IMAGE_BYTES:
        send_text(chat_id, message_id, "照片超过 8MB，请压缩后再发。")
        return
    image = {
        "message_id": message_id,
        "name": "照片",
        "mime": sniff_mime(raw),
        "data": raw,
    }
    intent = inbox.pop_intent(chat_id)
    if intent:
        send_text(
            chat_id,
            message_id,
            run_agent(
                intent,
                open_id,
                chat_id=chat_id,
                message_id=message_id,
                images=[image],
            ),
        )
        return
    chat_memory.put_image(chat_id, image)
    send_text(chat_id, message_id, "收到照片，直接问就行。")


def handle_image_message(chat_id: str, message_id: str, open_id: str, content: str) -> None:
    try:
        image_key = parse_image_payload(content)
        if not image_key:
            send_text(chat_id, message_id, "没有读到照片，请再发一次。")
            return
        ingest_image(chat_id, message_id, open_id, image_key)
    except Exception as exc:
        print(f"image handler failed: {exc}")
        send_text(chat_id, message_id, f"处理照片失败：{exc}")


def handle_text_message(
    chat_id: str, message_id: str, open_id: str, text: str, parent_id: str = ""
) -> None:
    try:
        if agent is None or not agent.ready:
            send_text(chat_id, message_id, "模型还没就绪，请稍后再试。")
            return
        pending_ssh = inbox.peek_ssh(chat_id)
        if pending_ssh and is_confirm_command(text):
            pending = inbox.pop_ssh(chat_id) or pending_ssh
            command = str(pending.get("command") or "")
            goal = str(pending.get("goal") or command)
            if agent is None:
                send_text(chat_id, message_id, "模型还没就绪，请稍后再试。")
                return
            summary = agent.run_server_ops(
                chat_id,
                open_id,
                goal,
                command,
                on_long=lambda msg: send_text(chat_id, message_id, msg),
            )
            send_text(chat_id, message_id, summary)
            return
        if pending_ssh and is_clear_command(text):
            inbox.clear_ssh(chat_id)
            send_text(chat_id, message_id, "已取消这条服务器命令，没有执行。")
            return
        if is_resend_command(text):
            pending_img = chat_memory.pop_undelivered(chat_id)
            if not pending_img or not pending_img.get("data"):
                send_text(chat_id, message_id, "没有待发送的图。请再说一次要画什么。")
                return
            try:
                sent = agent.tools.send_image(chat_id, message_id, pending_img["data"])
            except Exception as exc:
                chat_memory.put_undelivered(chat_id, pending_img)
                send_text(chat_id, message_id, f"还是发不出去：{exc}")
                return
            if not sent.get("ok"):
                chat_memory.put_undelivered(chat_id, pending_img)
                send_text(chat_id, message_id, str(sent.get("error") or "还是发不出去。"))
                return
            chat_memory.put_image(chat_id, pending_img)
            send_text(chat_id, message_id, "这张是刚才画好、刚才没发出去的。")
            return
        if is_clear_command(text):
            inbox.clear(chat_id)
            chat_memory.clear(chat_id)
            send_text(chat_id, message_id, "好，已忽略这些内容和照片。")
            return
        quoted = inbox.find_file(chat_id, parent_id=parent_id) if parent_id else None
        if quoted:
            send_text(
                chat_id,
                message_id,
                run_agent(
                    text,
                    open_id,
                    str(quoted.get("name") or ""),
                    str(quoted.get("text") or ""),
                    chat_id=chat_id,
                    message_id=message_id,
                    parent_id=parent_id,
                ),
            )
            return
        quoted_image = chat_memory.find_image(chat_id, parent_id=parent_id) if parent_id else None
        if quoted_image:
            send_text(
                chat_id,
                message_id,
                run_agent(
                    text,
                    open_id,
                    chat_id=chat_id,
                    message_id=message_id,
                    parent_id=parent_id,
                    images=[quoted_image],
                ),
            )
            return
        pending = inbox.find_file(chat_id, text=text)
        if pending and looks_like_instruction(text):
            send_text(
                chat_id,
                message_id,
                run_agent(
                    text,
                    open_id,
                    str(pending.get("name") or ""),
                    str(pending.get("text") or ""),
                    chat_id=chat_id,
                    message_id=message_id,
                    parent_id=parent_id,
                ),
            )
            return
        if wants_incoming_file(text) and inbox.find_file(chat_id) is None and not chat_memory.images(chat_id):
            inbox.put_intent(chat_id, text)
            send_text(chat_id, message_id, "请把 Word / PDF / 照片发过来，收到后按你的要求处理。")
            return
        send_text(
            chat_id,
            message_id,
            run_agent(
                text,
                open_id,
                chat_id=chat_id,
                message_id=message_id,
                parent_id=parent_id,
            ),
        )
    except Exception as exc:
        print(f"agent failed: {exc}")
        send_text(chat_id, message_id, f"处理失败：{exc}")


def on_message(data: lark.im.v1.P2ImMessageReceiveV1) -> None:
    event = data.event
    if event is None or event.message is None:
        return
    sender = event.sender
    if sender is not None and sender.sender_type == "app":
        return

    message = event.message
    if not message.chat_id or not message.message_id:
        return
    open_id = sender_open_id(sender)
    msg_type = message.message_type or ""
    print(f"received chat={message.chat_id} type={msg_type}")

    if msg_type == "file":
        threading.Thread(
            target=handle_file_message,
            args=(message.chat_id, message.message_id, open_id, message.content or ""),
            daemon=True,
        ).start()
        return

    if msg_type == "text":
        text = ""
        if message.content:
            try:
                text = json.loads(message.content).get("text", "")
            except json.JSONDecodeError:
                text = message.content
        print(f"received text={text!r} parent={message.parent_id!r}")
        threading.Thread(
            target=handle_text_message,
            args=(
                message.chat_id,
                message.message_id,
                open_id,
                text,
                message.parent_id or "",
            ),
            daemon=True,
        ).start()
        return

    if msg_type == "image":
        threading.Thread(
            target=handle_image_message,
            args=(message.chat_id, message.message_id, open_id, message.content or ""),
            daemon=True,
        ).start()
        return

    if msg_type in {"media", "audio", "video"}:
        send_text(message.chat_id, message.message_id, "音视频还不能处理，请发照片、Word 或 PDF。")


def main() -> None:
    global api_client, agent
    load_env()
    app_id = os.getenv("FEISHU_APP_ID", "").strip()
    app_secret = os.getenv("FEISHU_APP_SECRET", "").strip()
    if not app_id or not app_secret:
        print("Missing FEISHU_APP_ID or FEISHU_APP_SECRET.")
        sys.exit(1)

    api_client = lark.Client.builder().app_id(app_id).app_secret(app_secret).build()
    agent = DeepAgent(
        FeishuTools(api_client, folder_token=os.getenv("FEISHU_FOLDER_TOKEN", ""))
    )
    print("LLM ready" if agent.ready else "LLM not configured; still echoing")
    print(f"Vision model: {agent.vision_model or '(none)'}")
    catalog = model_catalog()
    print(
        "Image models: "
        + ", ".join(f"{name}={model}" for name, model in catalog.items() if model)
    )
    print("SSH ready" if ssh_configured() else "SSH not configured")
    names = ", ".join(skill.name for skill in agent.skills) or "(none)"
    print(f"Skills loaded: {names}")

    handler = (
        lark.EventDispatcherHandler.builder("", "")
        .register_p2_im_message_receive_v1(on_message)
        .build()
    )
    client = lark.ws.Client(
        app_id,
        app_secret,
        event_handler=handler,
        log_level=lark.LogLevel.INFO,
    )
    print("Long connection running.")
    client.start()


if __name__ == "__main__":
    main()
