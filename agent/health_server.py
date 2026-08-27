from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable

from agent.win_agent_api import handle_win_agent_request


def start_health_server(port: int, get_status: Callable[[], dict]) -> ThreadingHTTPServer | None:
    try:
        handler_cls = _make_handler(get_status)
        server = ThreadingHTTPServer(("0.0.0.0", port), handler_cls)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        return server
    except Exception as exc:
        print(f"health server failed: {exc}")
        return None


def _make_handler(get_status: Callable[[], dict]):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if handle_win_agent_request(self):
                return
            path = self.path.split("?", 1)[0]
            if path not in {"/health", "/"}:
                self.send_response(404)
                self.end_headers()
                return
            status = get_status()
            try:
                from agent.win_agent_api import hub

                status = {**status, "win_agent": hub.online_info()}
            except Exception:
                pass
            body = json.dumps(status, ensure_ascii=False).encode("utf-8")
            code = 200 if status.get("ok") else 503
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            if handle_win_agent_request(self):
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, format: str, *args) -> None:
            return

    return Handler
