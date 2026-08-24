from __future__ import annotations

from typing import Any, Callable

from agent.servers import (
    get_server,
    is_compose_build,
    list_server_ids,
    project_path,
    run_ssh,
    sync_source_id,
    sync_target_ids,
)


def should_sync_after(command: str, server_id: str, result: dict[str, Any]) -> bool:
    if not result.get("ok"):
        return False
    if result.get("detached"):
        return False
    if server_id != sync_source_id():
        return False
    if not is_compose_build(command):
        return False
    return bool(sync_target_ids())


def sync_standby(
    on_long: Callable[[str], None] | None = None,
    detach: bool = False,
) -> dict[str, Any]:
    targets = sync_target_ids()
    if not targets:
        return {"ok": False, "error": "未配置 sync_targets / 备用服务器"}
    source = sync_source_id()
    if not get_server(source):
        return {"ok": False, "error": f"sync_source 无效：{source}"}
    for tid in targets:
        item = get_server(tid) or {}
        host = str(item.get("host") or "")
        if not host or "公网IP" in host:
            return {"ok": False, "error": f"同步目标 {tid} host 未配置"}

    project = project_path()
    script = f"bash {project}/scripts/sync_to_standby_host.sh"
    if on_long:
        on_long(f"在 {source} 上执行同步 → {', '.join(targets)}…")
    sync_timeout = int(__import__("os").getenv("SYNC_SSH_TIMEOUT", "1800"))
    return run_ssh(
        script,
        server_id=source,
        on_long=on_long,
        detach=detach,
        timeout=sync_timeout,
    )
