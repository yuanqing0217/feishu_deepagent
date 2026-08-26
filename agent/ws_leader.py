"""飞书长连接领导权：尽量保证同一时刻只有一台连 WS，缩短双活窗口。"""

from __future__ import annotations

import os
import threading
import time
from typing import Any, Callable

_gate_state = "init"


def gate_state() -> str:
    return _gate_state


def leadership_enabled() -> bool:
    return os.getenv("WS_LEADER_GATE", "1").strip() not in {"0", "false", "False", "no"}


def is_preferred_primary() -> bool:
    """主机（sync_source）上的 agent：PRIMARY_COORDINATOR=1。"""
    return os.getenv("PRIMARY_COORDINATOR", "").strip() == "1"


def ensure_before_ws(on_status: Callable[[str], None] | None = None) -> None:
    """在 client.start() 之前调用：主先停备；备等主真正不可用再连。"""
    global _gate_state
    if not leadership_enabled():
        _gate_state = "disabled"
        return
    if is_preferred_primary():
        _gate_state = "primary_acquiring"
        _primary_takeover(on_status)
        _gate_state = "primary_ready"
        return
    _gate_state = "standby_waiting"
    _standby_wait_primary_down(on_status)
    _gate_state = "standby_ready"


def start_yield_watcher(should_stop: Callable[[], bool] | None = None) -> None:
    """备机连上 WS 后：若主恢复健康则退出进程，让出长连接。"""
    if not leadership_enabled() or is_preferred_primary():
        return

    def _watch() -> None:
        interval = float(os.getenv("WS_YIELD_CHECK_SEC", "5"))
        need = int(os.getenv("WS_YIELD_CONFIRM", "2"))
        hits = 0
        while True:
            time.sleep(interval)
            if should_stop and should_stop():
                return
            if _primary_health_ok():
                hits += 1
                print(f"ws_leader: primary healthy ({hits}/{need}), will yield WS")
                if hits >= need:
                    print("ws_leader: exiting so primary can own Feishu WS")
                    os._exit(0)
            else:
                hits = 0

    threading.Thread(target=_watch, name="ws-yield", daemon=True).start()


def health_extras() -> dict[str, Any]:
    return {
        "leader_gate": _gate_state,
        "preferred_primary": is_preferred_primary(),
        "leader_gate_enabled": leadership_enabled(),
    }


def _log(on_status: Callable[[str], None] | None, msg: str) -> None:
    print(msg)
    if on_status:
        on_status(msg)


def _primary_health_ok() -> bool:
    url = (os.getenv("PRIMARY_HEALTH_URL") or "").strip()
    if not url:
        try:
            from agent.servers import primary_health_url

            url = primary_health_url()
        except Exception:
            url = ""
    if not url:
        return False
    try:
        import httpx

        resp = httpx.get(url, timeout=5.0)
        if resp.status_code != 200:
            return False
        data = resp.json()
        return bool(data.get("ok"))
    except Exception:
        return False


def _primary_takeover(on_status: Callable[[str], None] | None) -> None:
    """主恢复建连前：停掉备机 agent，并等待其退出。"""
    timeout = float(os.getenv("WS_TAKEOVER_TIMEOUT_SEC", "90"))
    deadline = time.time() + timeout
    try:
        from agent.servers import project_path, run_ssh, sync_target_ids
    except Exception as exc:
        _log(on_status, f"ws_leader: cannot import servers ({exc}), skip takeover")
        return

    targets = sync_target_ids()
    if not targets:
        _log(on_status, "ws_leader: no sync_targets, skip standby stop")
        return

    project = project_path()
    for tid in targets:
        _log(on_status, f"ws_leader: stop standby agent on {tid}")
        run_ssh(
            f"cd {project} && bash scripts/agent_ctl.sh stop",
            server_id=tid,
            timeout=120,
        )

    while time.time() < deadline:
        still_up = False
        for tid in targets:
            res = run_ssh(
                "docker ps --filter name=shuangxi-agent --format '{{.Status}}' 2>/dev/null | head -1",
                server_id=tid,
                timeout=30,
            )
            status = (res.get("stdout") or "").strip()
            if status:
                still_up = True
                _log(on_status, f"ws_leader: waiting {tid} agent down ({status})")
                break
        if not still_up:
            _log(on_status, "ws_leader: standby agent cleared, connecting WS")
            return
        time.sleep(2)

    _log(on_status, "ws_leader: takeover wait timeout, connect WS anyway")


def _standby_wait_primary_down(on_status: Callable[[str], None] | None) -> None:
    """备机：主仍健康则不连 WS，避免双活抢消息。"""
    interval = float(os.getenv("WS_STANDBY_WAIT_SEC", "5"))
    need = int(os.getenv("WS_STANDBY_DOWN_CONFIRM", "2"))
    hits = 0
    while True:
        if not _primary_health_ok():
            hits += 1
            _log(on_status, f"ws_leader: primary down ({hits}/{need})")
            if hits >= need:
                _log(on_status, "ws_leader: primary confirmed down, connecting WS")
                return
        else:
            if hits:
                _log(on_status, "ws_leader: primary still healthy, hold WS")
            hits = 0
        time.sleep(interval)
