"""Feishu long connection: echo until LLM is configured, then run Deep Agent."""

from __future__ import annotations

import json
import os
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
from agent.runtime import DeepAgent
from agent.tools import FeishuTools

api_client: lark.Client | None = None
agent: DeepAgent | None = None


def send_text(chat_id: str, message_id: str, text: str) -> None:
    if api_client is None:
        return
    reply = (
        ReplyMessageRequest.builder()
        .message_id(message_id)
        .request_body(
            ReplyMessageRequestBody.builder()
            .msg_type("text")
            .content(json.dumps({"text": text}, ensure_ascii=False))
            .build()
        )
        .build()
    )
    response = api_client.im.v1.message.reply(reply)
    if response.success():
        return
    send = (
        CreateMessageRequest.builder()
        .receive_id_type("chat_id")
        .request_body(
            CreateMessageRequestBody.builder()
            .receive_id(chat_id)
            .msg_type("text")
            .content(json.dumps({"text": text}, ensure_ascii=False))
            .build()
        )
        .build()
    )
    api_client.im.v1.message.create(send)


def handle_user_message(chat_id: str, message_id: str, open_id: str, text: str) -> None:
    try:
        if agent is None or not agent.ready:
            send_text(chat_id, message_id, "模型还没就绪，请稍后再试。")
            return
        reply = agent.run(text, open_id)
        send_text(chat_id, message_id, reply)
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
    text = ""
    if message.message_type == "text" and message.content:
        try:
            text = json.loads(message.content).get("text", "")
        except json.JSONDecodeError:
            text = message.content
    print(f"received chat={message.chat_id} text={text!r}")
    if not message.chat_id or not message.message_id:
        return
    open_id = ""
    if sender is not None and sender.sender_id is not None:
        open_id = sender.sender_id.open_id or ""
    threading.Thread(
        target=handle_user_message,
        args=(message.chat_id, message.message_id, open_id, text),
        daemon=True,
    ).start()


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
