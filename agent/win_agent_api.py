"""Windows 出站 Agent：注册、截屏任务队列、回传图片（不落盘）。"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse


SendImageFn = Callable[[str, str, bytes], dict[str, Any]]


@dataclass
class ScreenshotJob:
    job_id: str
    chat_id: str
    message_id: str
    monitor: int | None = None
    created_at: float = field(default_factory=time.time)
    ttl: float = 60.0
    event: threading.Event = field(default_factory=threading.Event)
    image: bytes | None = None
    error: str | None = None
    sent: bool = False
    send_result: dict[str, Any] | None = None

    def expired(self) -> bool:
        return time.time() - self.created_at > self.ttl


class WinAgentHub:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, ScreenshotJob] = {}
        self._pending: list[str] = []
        self._wake = threading.Condition(self._lock)
        self._last_seen = 0.0
        self._agent_name = ""
        self._send_image: SendImageFn | None = None

    def configure_sender(self, fn: SendImageFn | None) -> None:
        self._send_image = fn

    def enabled(self) -> bool:
        if os.getenv("WIN_AGENT_API", "1").strip() in {"0", "false", "False", "no"}:
            return False
        return bool(self.token())

    def token(self) -> str:
        return os.getenv("WIN_AGENT_TOKEN", "").strip()

    def agent_online(self, max_age: float = 90.0) -> bool:
        with self._lock:
            return self._last_seen > 0 and (time.time() - self._last_seen) <= max_age

    def online_info(self) -> dict[str, Any]:
        with self._lock:
            age = (time.time() - self._last_seen) if self._last_seen else None
            return {
                "online": bool(self._last_seen and age is not None and age <= 90),
                "agent": self._agent_name or "",
                "last_seen_age_sec": round(age, 1) if age is not None else None,
                "pending_jobs": len(self._pending),
            }

    def touch(self, agent_name: str = "") -> None:
        with self._lock:
            self._last_seen = time.time()
            if agent_name:
                self._agent_name = agent_name

    def create_job(
        self,
        chat_id: str,
        message_id: str = "",
        monitor: int | None = None,
        ttl: float = 60.0,
    ) -> ScreenshotJob:
        job = ScreenshotJob(
            job_id=uuid.uuid4().hex,
            chat_id=chat_id or "",
            message_id=message_id or "",
            monitor=monitor,
            ttl=ttl,
        )
        with self._wake:
            self._purge_locked()
            self._jobs[job.job_id] = job
            self._pending.append(job.job_id)
            self._wake.notify_all()
        print(f"win_agent: job created id={job.job_id} chat={chat_id}")
        return job

    def wait_job(self, job_id: str, timeout: float = 45.0) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
        if not job:
            return {"ok": False, "error": "任务不存在"}
        if not job.event.wait(timeout=timeout):
            return {
                "ok": False,
                "error": "Windows Agent 未在线或截屏超时，请确认本机 Agent 已启动且能访问 bot 公网地址。",
                "job_id": job_id,
            }
        if job.error:
            return {"ok": False, "error": job.error, "job_id": job_id}
        if not job.image:
            return {"ok": False, "error": "截屏结果为空", "job_id": job_id}
        out: dict[str, Any] = {
            "ok": True,
            "job_id": job_id,
            "bytes": len(job.image),
            "sent": job.sent,
            "mime": "image/png",
        }
        if job.send_result:
            out["send"] = job.send_result
        if not job.sent:
            out["data"] = job.image
        return out

    def take_job(self, wait: float = 25.0) -> ScreenshotJob | None:
        deadline = time.time() + max(0.0, wait)
        with self._wake:
            while True:
                self._purge_locked()
                while self._pending:
                    jid = self._pending.pop(0)
                    job = self._jobs.get(jid)
                    if job and not job.expired() and job.image is None and not job.error:
                        return job
                remaining = deadline - time.time()
                if remaining <= 0:
                    return None
                self._wake.wait(timeout=min(remaining, 1.0))

    def submit_result(
        self,
        job_id: str,
        image: bytes | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return {"ok": False, "error": "unknown job"}
            if job.expired():
                return {"ok": False, "error": "job expired"}
            if error:
                job.error = error
                job.event.set()
                return {"ok": True, "job_id": job_id, "bytes": 0, "sent": False}
            if image:
                job.image = image
            else:
                return {"ok": False, "error": "empty body"}

        # 先发图再唤醒 wait_job，避免 skill 误判「未发送」
        if image and self._send_image and job.chat_id:
            try:
                sent = self._send_image(job.chat_id, job.message_id, image)
                job.sent = bool(sent.get("ok"))
                job.send_result = sent
                print(f"win_agent: sent image job={job_id} bytes={len(image)} ok={job.sent}")
            except Exception as exc:
                job.sent = False
                job.send_result = {"ok": False, "error": str(exc)}
                print(f"win_agent: send_image failed job={job_id}: {exc}")
        elif image:
            print(f"win_agent: result stored job={job_id} bytes={len(image)} (no sender)")

        job.event.set()
        return {"ok": True, "job_id": job_id, "bytes": len(image or b""), "sent": job.sent}

    def _purge_locked(self) -> None:
        dead = [jid for jid, job in self._jobs.items() if job.expired() and job.event.is_set()]
        for jid in dead:
            self._jobs.pop(jid, None)
        self._pending = [jid for jid in self._pending if jid in self._jobs]


hub = WinAgentHub()


def _auth_ok(handler: BaseHTTPRequestHandler) -> bool:
    expected = hub.token()
    if not expected:
        return False
    auth = handler.headers.get("Authorization") or ""
    if auth.startswith("Bearer "):
        return auth[7:].strip() == expected
    return (handler.headers.get("X-Win-Agent-Token") or "").strip() == expected


def _read_body(handler: BaseHTTPRequestHandler) -> bytes:
    length = int(handler.headers.get("Content-Length") or 0)
    if length <= 0:
        return b""
    # 截屏图限制 15MB
    if length > 15 * 1024 * 1024:
        raise ValueError("body too large")
    return handler.rfile.read(length)


def _json_response(handler: BaseHTTPRequestHandler, code: int, payload: dict[str, Any]) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(code)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def handle_win_agent_request(handler: BaseHTTPRequestHandler) -> bool:
    """处理 /agent/win/* 。返回 True 表示已处理。"""
    parsed = urlparse(handler.path)
    path = parsed.path or ""
    if not path.startswith("/agent/win"):
        return False

    if not hub.enabled():
        _json_response(handler, 503, {"ok": False, "error": "WIN_AGENT_API disabled or token unset"})
        return True

    if not _auth_ok(handler):
        _json_response(handler, 401, {"ok": False, "error": "unauthorized"})
        return True

    method = handler.command.upper()

    if path == "/agent/win/register" and method == "POST":
        try:
            raw = _read_body(handler)
            data = json.loads(raw.decode("utf-8") or "{}") if raw else {}
        except Exception as exc:
            _json_response(handler, 400, {"ok": False, "error": str(exc)})
            return True
        name = str(data.get("name") or data.get("hostname") or "windows").strip()
        hub.touch(name)
        print(f"win_agent: registered name={name}")
        _json_response(handler, 200, {"ok": True, "agent": name})
        return True

    if path == "/agent/win/jobs" and method == "GET":
        qs = parse_qs(parsed.query or "")
        wait = float((qs.get("wait") or ["25"])[0] or 25)
        wait = max(0.0, min(wait, 55.0))
        hub.touch()
        job = hub.take_job(wait=wait)
        if not job:
            handler.send_response(204)
            handler.end_headers()
            return True
        payload = {
            "ok": True,
            "job_id": job.job_id,
            "monitor": job.monitor,
            "created_at": job.created_at,
        }
        _json_response(handler, 200, payload)
        return True

    if path.startswith("/agent/win/jobs/") and path.endswith("/result") and method == "POST":
        parts = path.strip("/").split("/")
        # agent win jobs {id} result
        if len(parts) != 5:
            _json_response(handler, 404, {"ok": False, "error": "not found"})
            return True
        job_id = parts[3]
        hub.touch()
        err_hdr = (handler.headers.get("X-Win-Agent-Error") or "").strip()
        try:
            body = _read_body(handler)
        except ValueError as exc:
            _json_response(handler, 413, {"ok": False, "error": str(exc)})
            return True
        if err_hdr:
            out = hub.submit_result(job_id, error=err_hdr)
        else:
            ctype = (handler.headers.get("Content-Type") or "").lower()
            if "json" in ctype:
                try:
                    data = json.loads(body.decode("utf-8") or "{}")
                except Exception as exc:
                    _json_response(handler, 400, {"ok": False, "error": str(exc)})
                    return True
                out = hub.submit_result(job_id, error=str(data.get("error") or "agent error"))
            else:
                out = hub.submit_result(job_id, image=body)
        _json_response(handler, 200 if out.get("ok") else 400, out)
        return True

    if path == "/agent/win/status" and method == "GET":
        # 也可无 token 仅给内部？计划要求全部鉴权
        _json_response(handler, 200, {"ok": True, **hub.online_info()})
        return True

    _json_response(handler, 404, {"ok": False, "error": "not found"})
    return True
