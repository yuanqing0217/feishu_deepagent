from __future__ import annotations

import os
import subprocess
import threading
import time
from typing import Any, Callable

DEFAULT_TIMEOUT = 120
DETACH_DELAY = float(os.getenv("DEPLOY_DETACH_DELAY", "3"))


def resolve_ssh_timeout(command: str, timeout: int | None = None) -> int:
    if timeout is not None:
        return int(timeout)
    from agent.command_policy import command_timeout_sec

    return command_timeout_sec(command)


def run_ssh(
    command: str,
    conn: dict[str, Any] | None = None,
    on_long: Callable[[str], None] | None = None,
    detach: bool = False,
    on_complete: Callable[[], None] | None = None,
    timeout: int | None = None,
) -> dict[str, Any]:
    if conn is None:
        conn = _legacy_conn()
    if not conn.get("host") or not conn.get("user"):
        return {"ok": False, "error": "SSH 未配置"}
    key_path = str(conn.get("key_path") or "").strip()
    password = str(conn.get("password") or "").strip()
    if not key_path and not password:
        return {"ok": False, "error": "SSH 未配置密钥或密码"}

    ssh_cmd, env = _build_ssh_command(conn, command)

    if detach:
        return _run_detached(ssh_cmd, env, on_long, on_complete)

    wait = resolve_ssh_timeout(command, timeout)
    try:
        proc = subprocess.run(
            ssh_cmd,
            capture_output=True,
            text=True,
            timeout=wait,
            env=env,
        )
        return {
            "ok": proc.returncode == 0,
            "stdout": proc.stdout,
            "stderr": proc.stderr,
            "exit_code": proc.returncode,
        }
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"SSH 超时（{wait}s）", "stdout": "", "stderr": ""}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "stdout": "", "stderr": ""}


def ssh_configured() -> bool:
    try:
        from agent.servers import any_configured

        return any_configured()
    except Exception:
        conn = _legacy_conn()
        key_path = str(conn.get("key_path") or "").strip()
        password = str(conn.get("password") or "").strip()
        return bool(conn.get("host") and conn.get("user") and (key_path or password))


def ssh_target() -> str:
    try:
        from agent.servers import default_id, ssh_target as _target

        return _target(default_id())
    except Exception:
        conn = _legacy_conn()
        return f"{conn.get('user')}@{conn.get('host')}:{conn.get('port', '22')}"


def _legacy_conn() -> dict[str, Any]:
    return {
        "host": os.getenv("SSH_HOST", "").strip(),
        "port": os.getenv("SSH_PORT", "22").strip(),
        "user": os.getenv("SSH_USER", "").strip(),
        "key_path": os.getenv("SSH_KEY_PATH", "").strip(),
        "password": os.getenv("SSH_PASSWORD", "").strip(),
        "known_hosts": os.getenv("SSH_KNOWN_HOSTS", "").strip(),
    }


def _build_ssh_command(conn: dict[str, Any], command: str) -> tuple[list[str], dict[str, str]]:
    host = str(conn["host"])
    port = str(conn.get("port") or "22")
    user = str(conn["user"])
    key_path = str(conn.get("key_path") or "").strip()
    password = str(conn.get("password") or "").strip()
    known_hosts = str(conn.get("known_hosts") or "").strip()

    ssh_cmd = ["ssh", "-p", port, "-o", "StrictHostKeyChecking=accept-new"]
    if known_hosts:
        ssh_cmd.extend(["-o", f"UserKnownHostsFile={known_hosts}"])
    if key_path:
        ssh_cmd.extend(["-i", key_path])
    ssh_cmd.append(f"{user}@{host}")
    ssh_cmd.append(command)

    env = dict(os.environ)
    if password:
        env["SSHPASS"] = password
        ssh_cmd = ["sshpass", "-e"] + ssh_cmd
    return ssh_cmd, env


def _run_detached(
    ssh_cmd: list[str],
    env: dict[str, str],
    on_long: Callable[[str], None] | None,
    on_complete: Callable[[], None] | None = None,
) -> dict[str, Any]:
    if on_long:
        on_long("命令较长，已在后台执行，完成后会通知你。")

    def _worker() -> None:
        try:
            proc = subprocess.run(
                ssh_cmd,
                capture_output=True,
                text=True,
                timeout=3600,
                env=env,
            )
            msg = (proc.stdout or proc.stderr or "").strip()[:500]
            if proc.returncode == 0:
                if on_complete:
                    try:
                        on_complete()
                    except Exception as exc:
                        if on_long:
                            on_long(f"后续同步失败：{exc}")
                if on_long:
                    on_long(f"后台命令完成：{msg or 'ok'}")
            elif on_long:
                on_long(f"后台命令失败（{proc.returncode}）：{msg or 'error'}")
        except Exception as exc:
            if on_long:
                on_long(f"后台命令异常：{exc}")

    threading.Thread(target=_worker, daemon=True).start()
    time.sleep(DETACH_DELAY)
    return {"ok": True, "stdout": "已在后台执行", "stderr": "", "exit_code": 0, "detached": True}
