from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

MAX_PER_USER = 80


def _store_path() -> Path:
    raw = os.getenv("DATA_DIR", "").strip()
    root = Path(raw) if raw else Path(__file__).resolve().parents[1] / "data"
    root.mkdir(parents=True, exist_ok=True)
    return root / "tasks.json"


class TaskStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._data: dict[str, Any] = {"users": {}}
        self._load()

    def remember(self, open_id: str, item: dict[str, Any]) -> None:
        if not open_id or not item.get("guid"):
            return
        with self._lock:
            items = [
                old
                for old in self._items_locked(open_id)
                if old.get("guid") != item["guid"]
            ]
            items.insert(0, dict(item))
            self._data.setdefault("users", {})[open_id] = items[:MAX_PER_USER]
            self._save_locked()

    def list_for(self, open_id: str) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._items_locked(open_id)]

    def find(self, open_id: str, query: str, incomplete_only: bool = True) -> list[dict[str, Any]]:
        items = self.list_for(open_id)
        if incomplete_only:
            items = [item for item in items if not item.get("completed")]
        q = (query or "").strip()
        if not q:
            return items
        if len(q) >= 32 and all(ch in "0123456789abcdefABCDEF-" for ch in q):
            return [item for item in items if item.get("guid") == q]
        exact = [item for item in items if (item.get("summary") or "") == q]
        if exact:
            return exact
        return [item for item in items if q in (item.get("summary") or "")]

    def update(self, open_id: str, guid: str, **fields: Any) -> None:
        if not open_id or not guid:
            return
        with self._lock:
            items = self._items_locked(open_id)
            for item in items:
                if item.get("guid") == guid:
                    item.update(fields)
                    break
            self._data.setdefault("users", {})[open_id] = items
            self._save_locked()

    def drop(self, open_id: str, guid: str) -> None:
        with self._lock:
            items = [item for item in self._items_locked(open_id) if item.get("guid") != guid]
            self._data.setdefault("users", {})[open_id] = items
            self._save_locked()

    def replace(self, open_id: str, items: list[dict[str, Any]]) -> None:
        with self._lock:
            self._data.setdefault("users", {})[open_id] = [dict(item) for item in items[:MAX_PER_USER]]
            self._save_locked()

    def _items_locked(self, open_id: str) -> list[dict[str, Any]]:
        users = self._data.setdefault("users", {})
        items = users.get(open_id) or []
        return items if isinstance(items, list) else []

    def _load(self) -> None:
        path = _store_path()
        if not path.exists():
            return
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if isinstance(payload, dict):
            self._data = payload
            self._data.setdefault("users", {})

    def _save_locked(self) -> None:
        path = _store_path()
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)


task_store = TaskStore()
