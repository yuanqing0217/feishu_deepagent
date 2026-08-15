from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path
from typing import Any

MAX_OUTPUT = 3500
TIMEOUT_SEC = 30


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


def run_ssh(command: str) -> dict[str, Any]:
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
    known_hosts = os.getenv("SSH_KNOWN_HOSTS", "").strip() or "/tmp/shuangxi_known_hosts"
    key_path = _key_path()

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
    args.extend([f"{user}@{host}", command])
    try:
        completed = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SEC,
            env=env,
        )
    except FileNotFoundError as exc:
        missing = "sshpass" if "sshpass" in str(exc) or (not key_path and password) else "ssh"
        return {"ok": False, "error": f"容器内没有 {missing}，请重新构建镜像。"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"命令超过 {TIMEOUT_SEC} 秒未结束，已中止。"}

    stdout = _clip(completed.stdout)
    stderr = _clip(completed.stderr)
    ok = completed.returncode == 0
    return {
        "ok": ok,
        "exit_code": completed.returncode,
        "stdout": stdout,
        "stderr": stderr,
        "target": ssh_target(),
        "command": command,
    }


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
    body = result.get("stdout") or "(无输出，退出码 0)"
    text = f"已在宿主机执行（{target}）\n命令：{command}\n{body}"
    stderr = result.get("stderr") or ""
    if stderr:
        text += f"\nstderr：{stderr}"
    return text[:4000]


def _clip(text: str) -> str:
    text = (text or "").strip()
    if len(text) <= MAX_OUTPUT:
        return text
    return text[:MAX_OUTPUT] + "\n…(输出已截断)"


def _usable_key(src: Path) -> str:
    mode = src.stat().st_mode
    if mode & (stat.S_IRWXG | stat.S_IRWXO) == 0:
        return str(src)
    tmp_dir = Path(tempfile.mkdtemp(prefix="shuangxi-ssh-"))
    dest = tmp_dir / src.name
    shutil.copy2(src, dest)
    dest.chmod(0o600)
    return str(dest)
