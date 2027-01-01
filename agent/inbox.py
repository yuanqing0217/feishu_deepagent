from __future__ import annotations

import re
import threading
import time
from pathlib import Path
from typing import Any

from agent.persist import read_json, write_json

INTENT_RE = re.compile(
    r"(总结|提炼|提取|待办|任务|翻译|改写|整理|分析|要点|风险|处理|写成|纪要|对照|审核|归纳|摘要)"
)
WAIT_FILE_RE = re.compile(
    r"(pdf|docx?|word|附件|这份文件|这个文件|发的文件|我发的|发给你|照片|图片|截图)",
    re.I,
)
CLEAR_RE = re.compile(r"^(不用了|算了|取消|忽略这个文件|别处理)[。.!！]?$")
CONFIRM_RE = re.compile(r"^(确认(执行)?)[。.!！]?$")
MAX_FILES = 10
SSH_TTL_SEC = 600


class ChatInbox:
    def __init__(self, ttl_sec: int = 1800) -> None:
        self.ttl_sec = ttl_sec
        self._lock = threading.Lock()
        self._files: dict[str, list[dict[str, Any]]] = {}
        self._intents: dict[str, dict[str, Any]] = {}
        self._ssh: dict[str, dict[str, Any]] = {}
        self._load()

    def put_file(self, chat_id: str, payload: dict[str, Any]) -> None:
        item = dict(payload)
        item["ts"] = time.time()
        with self._lock:
            items = self._purge_list(self._files.get(chat_id) or [])
            message_id = str(item.get("message_id") or "")
            items = [old for old in items if old.get("message_id") != message_id]
            items.append(item)
            self._files[chat_id] = items[-MAX_FILES:]
            self._save_locked()

    def list_files(self, chat_id: str) -> list[dict[str, Any]]:
        with self._lock:
            items = self._purge_list(self._files.get(chat_id) or [])
            if items:
                self._files[chat_id] = items
            else:
                self._files.pop(chat_id, None)
            self._save_locked()
            return list(items)

    def find_file(self, chat_id: str, parent_id: str = "", text: str = "") -> dict[str, Any] | None:
        items = self.list_files(chat_id)
        if not items:
            return None
        if parent_id:
            for item in items:
                if item.get("message_id") == parent_id:
                    return item
            if not text:
                return None
        text = text or ""
        for item in reversed(items):
            name = str(item.get("name") or "")
            if name and name in text:
                return item
            stem = Path(name).stem
            if stem and stem in text:
                return item
        return items[-1]

    def put_intent(self, chat_id: str, text: str) -> None:
        with self._lock:
            self._intents[chat_id] = {"text": text, "ts": time.time()}

    def pop_intent(self, chat_id: str) -> str:
        with self._lock:
            item = self._fresh_item(self._intents.get(chat_id))
            if item is None:
                self._intents.pop(chat_id, None)
                return ""
            self._intents.pop(chat_id, None)
            return str(item.get("text") or "")

    def put_ssh(
        self,
        chat_id: str,
        command: str,
        reason: str = "",
        goal: str = "",
        server_id: str = "",
        open_id: str = "",
    ) -> dict[str, Any]:
        item = {
            "command": command.strip(),
            "reason": (reason or "").strip(),
            "goal": (goal or "").strip(),
            "server_id": (server_id or "").strip(),
            "open_id": (open_id or "").strip(),
            "ts": time.time(),
        }
        with self._lock:
            self._ssh[chat_id] = item
            self._save_locked()
        return item

    def peek_ssh(self, chat_id: str) -> dict[str, Any] | None:
        with self._lock:
            item = self._ssh.get(chat_id)
            if item is None:
                return None
            if time.time() - float(item.get("ts") or 0) > SSH_TTL_SEC:
                self._ssh.pop(chat_id, None)
                self._save_locked()
                return None
            return dict(item)

    def pop_ssh(self, chat_id: str) -> dict[str, Any] | None:
        with self._lock:
            item = self._ssh.pop(chat_id, None)
            self._save_locked()
            if item is None:
                return None
            if time.time() - float(item.get("ts") or 0) > SSH_TTL_SEC:
                return None
            return dict(item)

    def clear_ssh(self, chat_id: str) -> None:
        with self._lock:
            self._ssh.pop(chat_id, None)
            self._save_locked()

    def clear(self, chat_id: str) -> None:
        with self._lock:
            self._files.pop(chat_id, None)
            self._intents.pop(chat_id, None)
            self._ssh.pop(chat_id, None)
            self._save_locked()

    def _purge_list(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        now = time.time()
        return [item for item in items if now - float(item.get("ts") or 0) <= self.ttl_sec]

    def _fresh_item(self, item: dict[str, Any] | None) -> dict[str, Any] | None:
        if item is None:
            return None
        if time.time() - float(item.get("ts") or 0) > self.ttl_sec:
            return None
        return item

    def _load(self) -> None:
        payload = read_json("inbox.json")
        files = payload.get("files")
        ssh = payload.get("ssh")
        if isinstance(files, dict):
            restored_files: dict[str, list[dict[str, Any]]] = {}
            for chat_id, items in files.items():
                if not isinstance(items, list):
                    continue
                kept = []
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    kept.append(
                        {
                            "message_id": str(item.get("message_id") or ""),
                            "name": str(item.get("name") or ""),
                            "text": str(item.get("text") or ""),
                            "ts": float(item.get("ts") or 0),
                        }
                    )
                kept = self._purge_list(kept)
                if kept:
                    restored_files[str(chat_id)] = kept[-MAX_FILES:]
            self._files = restored_files
        if isinstance(ssh, dict):
            restored_ssh: dict[str, dict[str, Any]] = {}
            now = time.time()
            for chat_id, item in ssh.items():
                if not isinstance(item, dict):
                    continue
                ts = float(item.get("ts") or 0)
                if now - ts > SSH_TTL_SEC:
                    continue
                restored_ssh[str(chat_id)] = {
                    "command": str(item.get("command") or ""),
                    "reason": str(item.get("reason") or ""),
                    "goal": str(item.get("goal") or ""),
                    "server_id": str(item.get("server_id") or ""),
                    "open_id": str(item.get("open_id") or ""),
                    "ts": ts,
                }
            self._ssh = restored_ssh

    def _save_locked(self) -> None:
        write_json(
            "inbox.json",
            {
                "files": self._files,
                "ssh": self._ssh,
            },
        )


def looks_like_instruction(text: str) -> bool:
    return bool(INTENT_RE.search(text or ""))


def wants_incoming_file(text: str) -> bool:
    text = (text or "").strip()
    return bool(text) and len(text) <= 80 and bool(WAIT_FILE_RE.search(text)) and looks_like_instruction(text)


def is_clear_command(text: str) -> bool:
    return bool(CLEAR_RE.match((text or "").strip()))


def is_confirm_command(text: str) -> bool:
    return bool(CONFIRM_RE.match((text or "").strip()))


def confirm_owner_ok(pending: dict | None, open_id: str) -> bool:
    if not pending:
        return False
    owner = str(pending.get("open_id") or "").strip()
    actor = (open_id or "").strip()
    if not owner:
        return True
    return bool(actor) and actor == owner


inbox = ChatInbox()
