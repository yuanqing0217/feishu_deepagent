from __future__ import annotations

import re
import threading
import time
from typing import Any

INTENT_RE = re.compile(
    r"(总结|提炼|提取|待办|任务|翻译|改写|整理|分析|要点|风险|处理|写成|纪要|对照|审核|归纳|摘要)"
)
WAIT_FILE_RE = re.compile(
    r"(pdf|docx?|word|附件|这份文件|这个文件|发的文件|我发的|发给你)",
    re.I,
)
CLEAR_RE = re.compile(r"^(不用了|算了|取消|忽略这个文件|别处理)[。.!！]?$")


class ChatInbox:
    def __init__(self, ttl_sec: int = 1800) -> None:
        self.ttl_sec = ttl_sec
        self._lock = threading.Lock()
        self._files: dict[str, dict[str, Any]] = {}
        self._intents: dict[str, dict[str, Any]] = {}

    def put_file(self, chat_id: str, payload: dict[str, Any]) -> None:
        payload = dict(payload)
        payload["ts"] = time.time()
        with self._lock:
            self._files[chat_id] = payload

    def peek_file(self, chat_id: str) -> dict[str, Any] | None:
        with self._lock:
            return self._fresh(self._files, chat_id)

    def pop_file(self, chat_id: str) -> dict[str, Any] | None:
        with self._lock:
            item = self._fresh(self._files, chat_id)
            if item is not None:
                self._files.pop(chat_id, None)
            return item

    def put_intent(self, chat_id: str, text: str) -> None:
        with self._lock:
            self._intents[chat_id] = {"text": text, "ts": time.time()}

    def pop_intent(self, chat_id: str) -> str:
        with self._lock:
            item = self._fresh(self._intents, chat_id)
            if item is None:
                return ""
            self._intents.pop(chat_id, None)
            return str(item.get("text") or "")

    def clear(self, chat_id: str) -> None:
        with self._lock:
            self._files.pop(chat_id, None)
            self._intents.pop(chat_id, None)

    def _fresh(self, store: dict[str, dict[str, Any]], chat_id: str) -> dict[str, Any] | None:
        item = store.get(chat_id)
        if item is None:
            return None
        if time.time() - float(item.get("ts") or 0) > self.ttl_sec:
            store.pop(chat_id, None)
            return None
        return item


def looks_like_instruction(text: str) -> bool:
    return bool(INTENT_RE.search(text or ""))


def wants_incoming_file(text: str) -> bool:
    text = (text or "").strip()
    return bool(text) and len(text) <= 80 and bool(WAIT_FILE_RE.search(text)) and looks_like_instruction(text)


def is_clear_command(text: str) -> bool:
    return bool(CLEAR_RE.match((text or "").strip()))
