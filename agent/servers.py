from __future__ import annotations

import json
import os
import re
import shlex
import threading
from pathlib import Path
from typing import Any

from agent.ssh import run_ssh as _run_ssh_impl

_lock = threading.Lock()
_config: dict[str, Any] | None = None

PATH_RE = re.compile(r"(?:^|[\s'\"`])(/(?:[\w\-.]+/)*[\w\-.]+)")
ALIAS_HINT_RE = re.compile(r"(主服务器?|备用服务器?|主机|备机|主服|备服|primary|standby|backup)", re.I)


def load_config() -> dict[str, Any]:
    global _config
    with _lock:
        if _config is not None:
            return _config
        path = _config_path()
        if path.is_file():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and raw.get("servers"):
                    _config = raw
                    return _config
            except (OSError, json.JSONDecodeError) as exc:
                print(f"servers.json invalid: {exc}")
        _config = _legacy_config()
        return _config


def reload_config() -> dict[str, Any]:
    global _config
    with _lock:
        _config = None
    return load_config()


def any_configured() -> bool:
    cfg = load_config()
    for item in cfg.get("servers", {}).values():
        if _credentials_ok(item):
            return True
    return False


def default_id() -> str:
    return str(load_config().get("default") or list_server_ids()[0] if list_server_ids() else "primary")


def bot_server_id() -> str | None:
    """飞书 bot 容器所在服务器 id（仅用于判断是否会影响当前会话），与控制目标无关。"""
    cfg = load_config()
    sid = str(cfg.get("bot_server") or os.getenv("BOT_SERVER", "")).strip()
    return sid or None


def sync_source_id() -> str:
    cfg = load_config()
    return str(cfg.get("sync_source") or cfg.get("deploy_source") or default_id())


def sync_target_ids() -> list[str]:
    cfg = load_config()
    explicit = cfg.get("sync_targets")
    if isinstance(explicit, list) and explicit:
        return [str(x) for x in explicit if get_server(str(x))]
    src = sync_source_id()
    return [sid for sid in list_server_ids() if sid != src]


def project_path() -> str:
    return str(load_config().get("project_path") or "/root/feishu_deepagent")


def health_port() -> int:
    try:
        return int(load_config().get("health_port") or os.getenv("HEALTH_PORT", "27979"))
    except ValueError:
        return 27979


def list_server_ids() -> list[str]:
    return list(load_config().get("servers", {}).keys())


def get_server(server_id: str) -> dict[str, Any] | None:
    servers = load_config().get("servers") or {}
    if server_id in servers:
        return dict(servers[server_id])
    lowered = server_id.lower()
    for sid, item in servers.items():
        if sid.lower() == lowered:
            return dict(item)
        aliases = [str(a).lower() for a in item.get("aliases") or []]
        if lowered in aliases or server_id in (item.get("aliases") or []):
            return dict(item)
    return None


def resolve_id(text: str) -> str | None:
    raw = (text or "").strip()
    if not raw:
        return None
    servers = load_config().get("servers") or {}
    if raw in servers:
        return raw
    low = raw.lower()
    for sid, item in servers.items():
        if sid.lower() == low:
            return sid
        for alias in item.get("aliases") or []:
            if str(alias).lower() == low or str(alias) in raw:
                return sid
    hint = ALIAS_HINT_RE.search(raw)
    if hint:
        token = hint.group(0).lower()
        if "备" in token or "standby" in token or "backup" in token:
            for sid, item in servers.items():
                if "备" in str(item.get("label") or "") or sid == "standby":
                    return sid
        if "主" in token or "primary" in token or "main" in token:
            for sid, item in servers.items():
                if "主" in str(item.get("label") or "") or sid == "primary":
                    return sid
    return None


def ssh_target(server_id: str) -> str:
    conn = _connection(server_id)
    return f"{conn['user']}@{conn['host']}:{conn['port']}"


def primary_health_url() -> str:
    cfg = load_config()
    url = str(cfg.get("primary_health_url") or "").strip()
    if url:
        return url
    item = get_server("primary") or {}
    return str(item.get("health_url") or "").strip()


def standby_role_env() -> str:
    return str(os.getenv("STANDBY_SERVER_ROLE", "standby")).strip() or "standby"


def is_bot_host(server_id: str | None = None) -> bool:
    """目标是否为运行飞书 bot 的那台机（重建该机会断当前会话）。"""
    bot = bot_server_id()
    if not bot or not server_id:
        return False
    return server_id == bot


def is_self_host(server_id: str | None = None) -> bool:
    """兼容旧名，等同 is_bot_host。"""
    return is_bot_host(server_id)


def run_ssh(
    command: str,
    server_id: str | None = None,
    on_long: Any = None,
    detach: bool = False,
    timeout: int | None = None,
) -> dict[str, Any]:
    sid = server_id or default_id()
    if not get_server(sid):
        return {"ok": False, "error": f"未知服务器：{sid}"}
    if detach and is_compose_build(command) and is_bot_host(sid):
        command = wrap_host_deploy_with_sync(command)
        detach = False
    if timeout is None:
        from agent.ssh import resolve_ssh_timeout

        timeout = resolve_ssh_timeout(command)
    result = _run_ssh_impl(
        command,
        conn=_connection(sid),
        on_long=on_long,
        detach=detach,
        on_complete=None,
        timeout=timeout,
    )
    result["server_id"] = sid
    result["server_label"] = (get_server(sid) or {}).get("label") or sid
    return result


def server_status() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    bot = bot_server_id()
    for sid in list_server_ids():
        item = get_server(sid) or {}
        label = str(item.get("label") or sid)
        row: dict[str, Any] = {
            "id": sid,
            "label": label,
            "ssh_target": ssh_target(sid),
            "runs_feishu_bot": sid == bot if bot else False,
            "aliases": item.get("aliases") or [],
        }
        ping = run_ssh("echo ok", server_id=sid)
        row["ssh_ok"] = ping.get("ok")
        if not ping.get("ok"):
            row["error"] = ping.get("error") or ping.get("stderr")
        agent = run_ssh(
            "docker ps --filter name=shuangxi-agent --format '{{.Status}}' 2>/dev/null | head -1",
            server_id=sid,
        )
        row["agent_status"] = (agent.get("stdout") or "").strip() or "未运行"
        health_url = str(item.get("health_url") or "").strip()
        if health_url:
            row["health_url"] = health_url
            row["health_ok"] = _http_ok(health_url)
        rows.append(row)
    return rows


def probe_path(path: str) -> dict[str, dict[str, Any]]:
    path = (path or "").strip()
    out: dict[str, dict[str, Any]] = {}
    safe = path.replace("'", "'\\''")
    for sid in list_server_ids():
        cmd = f"if [ -e '{safe}' ]; then echo EXISTS; ls -la '{safe}' 2>/dev/null | head -20; else echo MISSING; fi"
        res = run_ssh(cmd, server_id=sid)
        text = (res.get("stdout") or "") + (res.get("stderr") or "")
        out[sid] = {
            "ok": res.get("ok"),
            "exists": "EXISTS" in text,
            "missing": "MISSING" in text,
            "preview": (res.get("stdout") or "").strip()[:800],
            "label": (get_server(sid) or {}).get("label") or sid,
        }
    return out


def resolve_for_request(
    user_text: str,
    command: str,
    server: str | None = None,
) -> tuple[list[str], dict[str, Any]]:
    meta: dict[str, Any] = {"mode": "explicit"}
    if server and server.strip().lower() not in {"", "auto", "自动"}:
        sid = resolve_id(server) or server.strip()
        if not get_server(sid):
            return [], {"error": f"未知服务器：{server}"}
        return [sid], meta

    hinted = resolve_id(user_text or "")
    if hinted:
        meta["mode"] = "alias"
        return [hinted], meta

    paths = _extract_paths(user_text, command)
    if paths:
        path = paths[0]
        probes = probe_path(path)
        meta["mode"] = "probe"
        meta["path"] = path
        meta["probes"] = probes
        found = [sid for sid, row in probes.items() if row.get("exists")]
        if len(found) == 1:
            return found, meta
        if len(found) > 1:
            meta["mode"] = "probe_both"
            return found, meta
        missing = [sid for sid, row in probes.items() if row.get("ok")]
        if missing:
            return missing[:1], {"mode": "probe_fallback", "path": path, "probes": probes}
        return [], {"error": f"各服务器都访问失败或都不存在：{path}", "probes": probes}

    meta["mode"] = "default"
    return [default_id()], meta


def wrap_host_deploy_with_sync(command: str) -> str:
    project = project_path()
    sync_sh = f"{project}/scripts/sync_to_standby_host.sh"
    inner = f"cd {shlex.quote(project)} && {command} && bash {shlex.quote(sync_sh)}"
    log = f"{project}/data/sync.log"
    return f"nohup bash -c {shlex.quote(inner)} >> {shlex.quote(log)} 2>&1 &"


def is_compose_build(command: str) -> bool:
    text = command or ""
    return bool(
        re.search(r"\bdocker\s+compose\b[^\n]*\b(build|up\b)", text, re.I)
        or re.search(r"\bdocker-compose\b[^\n]*(build|up\b)", text, re.I)
        or re.search(r"\bdocker\s+build\b", text, re.I)
    )


def _extract_paths(user_text: str, command: str) -> list[str]:
    blob = f"{user_text}\n{command}"
    paths: list[str] = []
    for match in PATH_RE.finditer(blob):
        p = match.group(1).rstrip("/")
        if p and p not in paths and len(p) > 1:
            paths.append(p)
    for token in re.findall(r"[/~][\w\-.]+", blob):
        p = token.rstrip("/")
        if p and p not in paths:
            paths.append(p)
    return paths


def _resolve_password(item: dict[str, Any]) -> str:
    raw = str(item.get("password") or "").strip()
    if raw and raw != "你的root密码":
        return raw
    env_name = str(item.get("password_env") or "").strip()
    if env_name:
        return os.getenv(env_name, "").strip()
    return os.getenv("SSH_PASSWORD", "").strip()


def _connection(server_id: str) -> dict[str, Any]:
    """统一公网 SSH：与 bot 运行在哪台机器无关。"""
    item = get_server(server_id) or {}
    host = str(item.get("host") or "").strip()
    port = str(item.get("port") or "22")
    user = str(item.get("user") or "root")
    key_path = str(item.get("key_path") or "").strip()
    password = _resolve_password(item)
    if not host or "公网IP" in host:
        raise ValueError(f"服务器 {server_id} 缺少有效 host（填公网 IP 或可达地址）")
    if not user:
        raise ValueError(f"服务器 {server_id} 缺少 user")
    if not key_path and not password:
        raise ValueError(f"服务器 {server_id} 缺少密钥或密码")
    return {
        "host": host,
        "port": port,
        "user": user,
        "key_path": key_path,
        "password": password,
        "known_hosts": str(item.get("known_hosts") or "").strip(),
    }


def _credentials_ok(item: dict[str, Any]) -> bool:
    host = str(item.get("host") or "").strip()
    if not host or "公网IP" in host:
        return False
    key_path = str(item.get("key_path") or "").strip()
    if key_path and Path(key_path).is_file():
        return True
    pwd = _resolve_password(item)
    return bool(pwd and pwd != "你的root密码")


def _config_path() -> Path:
    raw = os.getenv("SERVERS_CONFIG", "").strip()
    if raw:
        return Path(raw)
    data = os.getenv("DATA_DIR", "").strip()
    root = Path(data) if data else Path(__file__).resolve().parents[1] / "data"
    return root / "servers.json"


def _legacy_config() -> dict[str, Any]:
    host = os.getenv("SSH_HOST", "").strip()
    user = os.getenv("SSH_USER", "").strip()
    if not host or not user:
        return {"default": "primary", "servers": {}}
    port = os.getenv("SSH_PORT", "22").strip()
    sid = "server1"
    return {
        "default": sid,
        "bot_server": os.getenv("BOT_SERVER", "").strip() or sid,
        "sync_source": sid,
        "project_path": os.getenv("PROJECT_PATH", "/root/feishu_deepagent"),
        "servers": {
            sid: {
                "label": "服务器",
                "host": host,
                "port": port,
                "user": user,
                "key_path": os.getenv("SSH_KEY_PATH", ""),
                "password": os.getenv("SSH_PASSWORD", ""),
                "aliases": ["本机"],
            }
        },
    }


def _http_ok(url: str) -> bool:
    try:
        import httpx

        resp = httpx.get(url, timeout=5.0)
        return resp.status_code == 200
    except Exception:
        return False
