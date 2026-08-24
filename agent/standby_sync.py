from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path
from typing import Any, Callable

from agent.servers import (
    get_server,
    is_compose_build,
    list_server_ids,
    local_id,
    project_path,
    run_ssh,
)


def should_sync_after(command: str, server_id: str, result: dict[str, Any]) -> bool:
    if not result.get("ok"):
        return False
    if result.get("detached"):
        return False
    if server_id != local_id():
        return False
    if not is_compose_build(command):
        return False
    return True


def sync_standby(
    on_long: Callable[[str], None] | None = None,
    detach: bool = False,
) -> dict[str, Any]:
    local = local_id()
    standby_ids = [sid for sid in list_server_ids() if sid != local]
    if not standby_ids:
        return {"ok": False, "error": "未配置备用服务器"}
    standby_item = get_server(standby_ids[0]) or {}
    host = str(standby_item.get("host") or "")
    if not host or "公网IP" in host:
        return {"ok": False, "error": f"备机 host 未配置：{host or '(空)'}"}

    project = project_path()
    host_script = f"{project}/scripts/sync_to_standby_host.sh"

    if on_long:
        on_long(f"开始同步到 {standby_item.get('label') or standby_ids[0]}…")

    sync_timeout = int(os.getenv("SYNC_SSH_TIMEOUT", "1800"))

    # 容器内：SSH 到宿主机执行 host 脚本（宿主机才有 docker / sshpass / rsync）
    if Path("/.dockerenv").is_file():
        cmd = f"bash {shlex.quote(host_script)}"
        return run_ssh(cmd, server_id=local, on_long=on_long, detach=detach, timeout=sync_timeout)

    # 已在宿主机：直接跑
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "sync_to_standby_host.sh"
    if not script_path.is_file():
        return {"ok": False, "error": f"缺少 {script_path}"}
    try:
        proc = subprocess.run(
            ["bash", str(script_path)],
            capture_output=True,
            text=True,
            timeout=sync_timeout,
            cwd=str(script_path.parents[1]),
        )
        return {
            "ok": proc.returncode == 0,
            "stdout": proc.stdout,
            "stderr": proc.stderr,
            "exit_code": proc.returncode,
        }
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"同步超时（{sync_timeout}s）"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
