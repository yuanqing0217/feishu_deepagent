from __future__ import annotations

import os
import shlex
from typing import Any, Callable

from agent.servers import get_server, is_compose_build, list_server_ids, local_id, project_path, run_ssh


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
    detach: bool = True,
) -> dict[str, Any]:
    local = local_id()
    standby_ids = [sid for sid in list_server_ids() if sid != local]
    if not standby_ids:
        return {"ok": False, "error": "未配置备用服务器"}
    standby = standby_ids[0]
    standby_item = get_server(standby) or {}
    project = project_path()
    host = str(standby_item.get("host") or "")
    port = str(standby_item.get("port") or "22")
    user = str(standby_item.get("user") or "root")
    key = str(
        standby_item.get("host_key_path")
        or standby_item.get("sync_key_path")
        or standby_item.get("key_path")
        or ""
    )
    remote = f"{user}@{host}"
    ssh_opts = f"-p {port}"
    if key:
        ssh_opts += f" -i {shlex.quote(key)}"
    scp_opts = f"-P {port}"
    if key:
        scp_opts += f" -i {shlex.quote(key)}"

    if on_long:
        on_long(f"开始同步镜像与项目到 {standby_item.get('label') or standby}…")

    script = f"""
set -euo pipefail
PROJECT={shlex.quote(project)}
REMOTE={shlex.quote(remote)}
SSH_OPTS={shlex.quote(ssh_opts)}
SCP_OPTS={shlex.quote(scp_opts)}
cd "$PROJECT"
IMG=$(docker compose images -q 2>/dev/null | head -1)
if [ -z "$IMG" ]; then
  IMG=$(docker images --format '{{{{.ID}}}}' | head -1)
fi
if [ -z "$IMG" ]; then
  echo "NO_IMAGE"
  exit 1
fi
TMP=/tmp/shuangxi-sync-$IMG.tar.gz
docker save "$IMG" | gzip > "$TMP"
scp $SCP_OPTS "$TMP" "$REMOTE:/tmp/shuangxi-sync.tar.gz"
ssh $SSH_OPTS "$REMOTE" 'gzip -dc /tmp/shuangxi-sync.tar.gz | docker load && rm -f /tmp/shuangxi-sync.tar.gz'
rm -f "$TMP"
rsync -az --delete-delay \\
  --exclude '.git' --exclude 'data/*.json' --exclude '__pycache__' --exclude '.venv' \\
  -e "ssh $SSH_OPTS" "$PROJECT/" "$REMOTE:$PROJECT/"
echo SYNC_OK
"""
    return run_ssh(script, server_id=local, on_long=on_long, detach=detach)
