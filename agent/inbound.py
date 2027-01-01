from __future__ import annotations

import threading
from collections import OrderedDict
from typing import Callable


class MessageDeduper:
    def __init__(self, maxlen: int = 2048) -> None:
        self.maxlen = max(1, maxlen)
        self._lock = threading.Lock()
        self._seen: OrderedDict[str, None] = OrderedDict()

    def first_seen(self, message_id: str) -> bool:
        key = (message_id or "").strip()
        if not key:
            return False
        with self._lock:
            if key in self._seen:
                self._seen.move_to_end(key)
                return False
            self._seen[key] = None
            while len(self._seen) > self.maxlen:
                self._seen.popitem(last=False)
            return True


class ChatLocks:
    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}

    def lock_for(self, chat_id: str) -> threading.Lock:
        key = chat_id or ""
        with self._guard:
            lock = self._locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._locks[key] = lock
            return lock

    def run(self, chat_id: str, fn: Callable[..., None], *args: object) -> None:
        with self.lock_for(chat_id):
            fn(*args)


message_deduper = MessageDeduper()
chat_locks = ChatLocks()
