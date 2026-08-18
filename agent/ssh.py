from __future__ import annotations

import base64
import os
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from agent.command_policy import command_timeout_sec, is_long_running

MAX_OUTPUT = 3500


def ssh_configured() -> bool:
    host = os.getenv("SSH_HOST", "").strip()
    user = os.getenv("SSH_USER", "").strip()
    if not host or not user:
        return False
    return bool(_key_path() or os.getenv("SSH_PASSWORD", "").strip())


def _key_path() -> Path | None:
    raw = os.getenv("SSH_KEY_PATH", "").strip()
    if not raw:
        return None
    path = Path(raw)
    return path if path.is_file() else None


def ssh_target() -> str:
    host = os.getenv("SSH_HOST", "").strip()
    port = os.getenv("SSH_PORT", "22").strip() or "22"
    user = os.getenv("SSH_USER", "").strip()
    return f"{user}@{host}:{port}"


def run_ssh(command: str, on_long: Any = None, detach: bool = False) -> dict[str, Any]:
    command = (command or "").strip()
    if not command:
        return {"ok": False, "error": "命令为空"}
    if not ssh_configured():
        return {
            "ok": False,
            "error": "未配置 SSH。请在服务器 .env 填写 SSH_HOST、SSH_USER，以及 SSH_KEY_PATH 或 SSH_PASSWORD。",
        }

    host = os.getenv("SSH_HOST", "").strip()
    port = os.getenv("SSH_PORT", "22").strip() or "22"
    user = os.getenv("SSH_USER", "").strip()
    password = os.getenv("SSH_PASSWORD", "").strip()
    known_hosts = _known_hosts_path()
    key_path = _key_path()
    remote = _wrap_detached(command) if detach else command

    args = [
        "ssh",
        "-p",
        port,
        "-o",
        "ConnectTimeout=10",
        "-o",
        f"UserKnownHostsFile={known_hosts}",
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-o",
        "ServerAliveInterval=30",
        "-o",
        "ServerAliveCountMax=40",
    ]
    env = os.environ.copy()
    if key_path:
        args[1:1] = ["-i", _usable_key(key_path), "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes"]
    elif password:
        args = [
            "sshpass",
            "-e",
            *args,
            "-o",
            "PreferredAuthentications=password",
            "-o",
            "PubkeyAuthentication=no",
            "-o",
            "NumberOfPasswordPrompts=1",
        ]
        env["SSHPASS"] = password
    else:
        return {"ok": False, "error": "找不到密钥，也没有 SSH_PASSWORD。"}

    # 整条命令必须作为 ssh 的一个参数。若拆成 bash -lc mkdir -p /root/test，
    # 远端只会执行 mkdir，从而报 missing operand。
    args.extend([f"{user}@{host}", remote])
    timeout = 30 if detach else command_timeout_sec(command)
    if detach and callable(on_long):
        on_long("这条命令会重建双席。已改到宿主机后台执行，当前连接几秒后会断开，重建完成后会自动上线。")
    elif is_long_running(command) and callable(on_long):
        on_long(f"这条命令耗时较长（最多约 {max(1, timeout // 60)} 分钟），开始执行：{command}")
    try:
        proc = subprocess.Popen(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            leftover_out, leftover_err = proc.communicate()
            return {
                "ok": False,
                "timed_out": True,
                "timeout_sec": timeout,
                "error": (
                    f"命令超过 {timeout} 秒仍未结束，已中止。"
                    "若是 docker build 这类任务，可拆成后台执行或稍后再查进度。"
                ),
                "stdout": _clip(leftover_out, tail=True),
                "stderr": _clip(leftover_err, tail=True),
                "target": ssh_target(),
                "command": command,
                "detached": detach,
                "long_running": is_long_running(command),
            }
    except FileNotFoundError as exc:
        missing = "sshpass" if "sshpass" in str(exc) or (not key_path and password) else "ssh"
        return {"ok": False, "error": f"容器内没有 {missing}，请重新构建镜像。"}

    stdout = _clip(stdout, tail=True)
    stderr = _clip(stderr, tail=True)
    ok = proc.returncode == 0
    result = {
        "ok": ok,
        "exit_code": proc.returncode,
        "stdout": stdout,
        "stderr": stderr,
        "target": ssh_target(),
        "command": command,
        "timeout_sec": timeout,
        "detached": detach,
        "long_running": is_long_running(command),
    }
    if detach and ok:
        result["hint"] = "已在宿主机后台启动。双席容器被换掉后，这条任务仍会继续，完成后服务会自己起来。"
    return result


def format_ssh_result(result: dict[str, Any]) -> str:
    command = result.get("command") or ""
    target = result.get("target") or ""
    if not result.get("ok"):
        err = result.get("error") or result.get("stderr") or "执行失败"
        extra = result.get("stdout") or ""
        text = f"SSH 执行失败（{target}）\n命令：{command}\n{err}"
        if extra:
            text += f"\n{extra}"
        return text[:4000]
    if result.get("detached"):
        body = result.get("stdout") or ""
        hint = result.get("hint") or "已在宿主机后台执行。"
        text = f"已在宿主机后台启动（{target}）\n命令：{command}\n{hint}"
        if body:
            text += f"\n{body}"
        return text[:4000]
    body = result.get("stdout") or "(无输出，退出码 0)"
    text = f"已在宿主机执行（{target}）\n命令：{command}\n{body}"
    stderr = result.get("stderr") or ""
    if stderr:
        text += f"\nstderr：{stderr}"
    return text[:4000]


def _wrap_detached(command: str) -> str:
    payload = base64.b64encode(command.encode("utf-8")).decode("ascii")
    try:
        delay = max(3, int(os.getenv("DEPLOY_DETACH_DELAY", "8")))
    except ValueError:
        delay = 8
    return (
        "mkdir -p /tmp/shuangxi-jobs && "
        "job=/tmp/shuangxi-jobs/$(date +%Y%m%d%H%M%S)-$$.sh && "
        "log=/tmp/shuangxi-jobs/latest.log && "
        f"printf '%s' '{payload}' | base64 -d > \"$job\" && "
        "chmod 700 \"$job\" && "
        f"( setsid nohup bash -c 'sleep {delay}; bash \"$job\"' >> \"$log\" 2>&1 & echo DETACHED pid=$! job=$job log=$log )"
    )


def _clip(text: str, tail: bool = False) -> str:
    text = (text or "").strip()
    if len(text) <= MAX_OUTPUT:
        return text
    if tail:
        return "…(前面已省略)\n" + text[-MAX_OUTPUT:]
    return text[:MAX_OUTPUT] + "\n…(输出已截断)"


def _known_hosts_path() -> str:
    raw = os.getenv("SSH_KNOWN_HOSTS", "").strip()
    if raw:
        return raw
    data = os.getenv("DATA_DIR", "").strip()
    root = Path(data) if data else Path("/tmp")
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError:
        root = Path("/tmp")
    return str(root / "ssh_known_hosts")


def _usable_key(src: Path) -> str:
    mode = src.stat().st_mode
    if mode & (stat.S_IRWXG | stat.S_IRWXO) == 0:
        return str(src)
    tmp_dir = Path(tempfile.mkdtemp(prefix="shuangxi-ssh-"))
    dest = tmp_dir / src.name
    shutil.copy2(src, dest)
    dest.chmod(0o600)
    return str(dest)
