from __future__ import annotations

import base64
import re
import threading
import time
from typing import Any, Callable

from agent.persist import read_json, write_json

MAX_TURNS = 16
MAX_IMAGES = 2
MAX_IMAGE_BYTES = 8 * 1024 * 1024
SESSION_TTL_SEC = 6 * 3600
IDLE_NEW_SEC = 2 * 3600
TURN_TEXT_LIMIT = 1500

NEW_TOPIC_RE = re.compile(
    r"^(另外[，,]?|对了[，,]?|换个话题|新问题|问个别的|不说这个了|咱们换[一个]|说点别的|下一个问题)"
)
FOLLOW_RE = re.compile(
    r"^(为什么|然后呢?|还有呢?|具体呢?|继续|再详细[一点下]*|是的|不是|对的?|嗯+|那个呢|这个呢|"
    r"怎么办|怎么样|真的吗|确定吗)[。.!！?？]*$",
    re.I,
)
IMAGE_TALK_RE = re.compile(
    r"(这张|那张|照片|图片|图里|图中|拍的|镜头|左边|右边|上面|下面|这个字|看不清|放大|"
    r"这是|那是|识别|读一下|帮我看|二维码|扫码|QR)"
)
REF_RE = re.compile(r"(刚才|上面|之前|这个|那个|它|继续|还有|为什么|然后)")
RESEND_RE = re.compile(r"^(再发(一次|一张|过来)?|重发|发过来|再发我|发一下这张图)[。.!！]?$", re.I)


def sniff_mime(data: bytes) -> str:
    if data.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG"):
        return "image/png"
    if data.startswith(b"GIF8"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"


def image_to_data_url(data: bytes, mime: str) -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


class ChatMemory:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: dict[str, dict[str, Any]] = {}
        self._load()

    def clear(self, chat_id: str) -> None:
        with self._lock:
            self._sessions.pop(chat_id, None)
            self._save_locked()

    def put_image(self, chat_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        item = dict(payload)
        item["ts"] = time.time()
        with self._lock:
            session = self._fresh_locked(chat_id)
            images = [
                old
                for old in session.get("images") or []
                if old.get("message_id") != item.get("message_id")
            ]
            images.append(item)
            session["images"] = images[-MAX_IMAGES:]
            session["ts"] = item["ts"]
            self._sessions[chat_id] = session
        return item

    def put_undelivered(self, chat_id: str, payload: dict[str, Any]) -> None:
        item = dict(payload)
        item["ts"] = time.time()
        with self._lock:
            session = self._fresh_locked(chat_id)
            session["undelivered"] = item
            session["ts"] = item["ts"]
            self._sessions[chat_id] = session

    def pop_undelivered(self, chat_id: str) -> dict[str, Any] | None:
        with self._lock:
            session = self._fresh_locked(chat_id)
            item = session.pop("undelivered", None)
            if item is not None:
                self._sessions[chat_id] = session
            return dict(item) if item else None

    def images(self, chat_id: str) -> list[dict[str, Any]]:
        with self._lock:
            session = self._fresh_locked(chat_id)
            return [dict(item) for item in session.get("images") or []]

    def find_image(self, chat_id: str, parent_id: str = "") -> dict[str, Any] | None:
        items = self.images(chat_id)
        if not items:
            return None
        if parent_id:
            for item in items:
                if item.get("message_id") == parent_id:
                    return dict(item)
            return None
        return dict(items[-1])

    def decide(
        self,
        chat_id: str,
        text: str,
        parent_id: str = "",
        classify: Callable[[str], str] | None = None,
    ) -> str:
        text = (text or "").strip()
        with self._lock:
            session = self._fresh_locked(chat_id)
            turns = list(session.get("turns") or [])
            images = list(session.get("images") or [])
            last_ts = float(session.get("ts") or 0)
        if not turns and not images:
            return "new"
        if NEW_TOPIC_RE.search(text):
            return "new"
        if last_ts and time.time() - last_ts > IDLE_NEW_SEC:
            return "new"
        if parent_id:
            if any(item.get("message_id") == parent_id for item in images):
                return "continue"
            if any(item.get("message_id") == parent_id for item in turns):
                return "continue"
        if images and (not text or IMAGE_TALK_RE.search(text) or FOLLOW_RE.match(text)):
            return "continue"
        if turns and FOLLOW_RE.match(text):
            return "continue"
        if turns and len(text) <= 40 and REF_RE.search(text):
            return "continue"
        guessed = self._classify(turns, text, classify, waiting_photo=bool(images) and not turns)
        if guessed in {"continue", "new"}:
            return guessed
        return "continue" if turns and time.time() - last_ts < 20 * 60 else "new"

    def begin(self, chat_id: str, images: list[dict[str, Any]] | None = None) -> None:
        with self._lock:
            session = {
                "turns": [],
                "images": [dict(item) for item in (images or [])][-MAX_IMAGES:],
                "ts": time.time(),
            }
            old = self._sessions.get(chat_id) or {}
            if old.get("undelivered"):
                session["undelivered"] = old["undelivered"]
            self._sessions[chat_id] = session
            self._save_locked()

    def remember(
        self,
        chat_id: str,
        user_text: str,
        assistant_text: str,
        message_id: str = "",
        extra_images: list[dict[str, Any]] | None = None,
    ) -> None:
        now = time.time()
        with self._lock:
            session = self._fresh_locked(chat_id)
            if extra_images:
                merged = list(session.get("images") or [])
                seen = {item.get("message_id") for item in merged}
                for item in extra_images:
                    if item.get("message_id") in seen:
                        continue
                    merged.append(dict(item))
                    seen.add(item.get("message_id"))
                session["images"] = merged[-MAX_IMAGES:]
            turns = list(session.get("turns") or [])
            turns.append(
                {
                    "role": "user",
                    "text": (user_text or "").strip()[:TURN_TEXT_LIMIT],
                    "message_id": message_id,
                    "ts": now,
                }
            )
            turns.append(
                {
                    "role": "assistant",
                    "text": (assistant_text or "").strip()[:TURN_TEXT_LIMIT],
                    "ts": now,
                }
            )
            session["turns"] = turns[-MAX_TURNS:]
            session["ts"] = now
            self._sessions[chat_id] = session
            self._save_locked()

    def history_messages(self, chat_id: str) -> list[dict[str, str]]:
        with self._lock:
            session = self._fresh_locked(chat_id)
            turns = list(session.get("turns") or [])
        messages: list[dict[str, str]] = []
        for item in turns:
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            messages.append({"role": str(item.get("role") or "user"), "content": text})
        return messages

    def _fresh_locked(self, chat_id: str) -> dict[str, Any]:
        session = self._sessions.get(chat_id)
        if session is None:
            return {"turns": [], "images": [], "ts": 0.0}
        if time.time() - float(session.get("ts") or 0) > SESSION_TTL_SEC:
            self._sessions.pop(chat_id, None)
            self._save_locked()
            return {"turns": [], "images": [], "ts": 0.0}
        return session

    def _load(self) -> None:
        payload = read_json("chat_memory.json")
        sessions = payload.get("sessions")
        if not isinstance(sessions, dict):
            return
        now = time.time()
        restored: dict[str, dict[str, Any]] = {}
        for chat_id, session in sessions.items():
            if not isinstance(session, dict):
                continue
            ts = float(session.get("ts") or 0)
            if ts and now - ts > SESSION_TTL_SEC:
                continue
            turns = []
            for item in session.get("turns") or []:
                if not isinstance(item, dict):
                    continue
                turns.append(
                    {
                        "role": str(item.get("role") or "user"),
                        "text": str(item.get("text") or "")[:TURN_TEXT_LIMIT],
                        "message_id": str(item.get("message_id") or ""),
                        "ts": float(item.get("ts") or ts or 0),
                    }
                )
            restored[str(chat_id)] = {
                "turns": turns[-MAX_TURNS:],
                "images": [],
                "ts": ts,
            }
        self._sessions = restored

    def _save_locked(self) -> None:
        sessions: dict[str, Any] = {}
        for chat_id, session in self._sessions.items():
            sessions[chat_id] = {
                "turns": list(session.get("turns") or []),
                "ts": float(session.get("ts") or 0),
            }
        write_json("chat_memory.json", {"sessions": sessions})

    def _classify(
        self,
        turns: list[dict[str, Any]],
        text: str,
        classify: Callable[[str], str] | None,
        waiting_photo: bool = False,
    ) -> str:
        if classify is None or not text:
            return ""
        if not turns and not waiting_photo:
            return ""
        if waiting_photo and not turns:
            prompt = (
                "用户刚发了一张照片，还没有提问。\n"
                f"用户新消息：{text[:300]}\n\n"
                "如果是在问这张照片，输出 continue。\n"
                "如果是无关的新问题，输出 new。\n"
                "只输出 continue 或 new。"
            )
        else:
            lines = []
            for item in turns[-8:]:
                role = "用户" if item.get("role") == "user" else "助手"
                body = str(item.get("text") or "").replace("\n", " ")[:200]
                if body:
                    lines.append(f"{role}：{body}")
            prompt = (
                "近期对话：\n"
                + "\n".join(lines)
                + f"\n\n用户新消息：{text[:300]}\n\n"
                "追问、指代、同一件事或同一张图输出 continue。\n"
                "换话题、无关的新问题输出 new。\n"
                "只输出 continue 或 new。"
            )
        try:
            raw = (classify(prompt) or "").strip().lower()
        except Exception as exc:
            print(f"topic classify failed: {exc}")
            return ""
        token = re.split(r"[\s。.!！,，]", raw, maxsplit=1)[0]
        if token in {"continue", "new"}:
            return token
        if "continue" in raw and "new" not in raw:
            return "continue"
        if "new" in raw and "continue" not in raw:
            return "new"
        return ""


def is_resend_command(text: str) -> bool:
    return bool(RESEND_RE.match((text or "").strip()))


chat_memory = ChatMemory()
