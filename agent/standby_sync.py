from __future__ import annotations

import shlex
from typing import Any, Callable

from agent.servers import (
    _resolve_password,
    get_server,
    is_compose_build,
    list_server_ids,
    local_id,
    primary_health_url,
    project_path,
    run_ssh,
    standby_role_env,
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
    if not host or "公网IP" in host:
        return {"ok": False, "error": f"备机 host 未配置或为占位符：{host or '(空)'}"}
    port = str(standby_item.get("port") or "22")
    user = str(standby_item.get("user") or "root")
    password = _resolve_password(standby_item)
    key = str(
        standby_item.get("host_key_path")
        or standby_item.get("sync_key_path")
        or standby_item.get("key_path")
        or ""
    ).strip()
    remote = f"{user}@{host}"
    health_url = primary_health_url()
    standby_role = standby_role_env()

    if password:
        auth_export = "export SSHPASS={pw}; ".format(pw=shlex.quote(password))
        ssh_base = f"sshpass -e ssh -o StrictHostKeyChecking=accept-new -p {port}"
        scp_base = f"sshpass -e scp -o StrictHostKeyChecking=accept-new -P {port}"
        rsync_ssh = f"sshpass -e ssh -o StrictHostKeyChecking=accept-new -p {port}"
    elif key:
        auth_export = ""
        ssh_base = f"ssh -o StrictHostKeyChecking=accept-new -p {port} -i {shlex.quote(key)}"
        scp_base = f"scp -o StrictHostKeyChecking=accept-new -P {port} -i {shlex.quote(key)}"
        rsync_ssh = f"ssh -o StrictHostKeyChecking=accept-new -p {port} -i {shlex.quote(key)}"
    else:
        return {"ok": False, "error": "备机同步需要 password 或密钥"}

    if on_long:
        on_long(f"开始同步到 {standby_item.get('label') or standby}（仅传变更文件与必要镜像）…")

    script = f"""
set -euo pipefail
{auth_export}
command -v sshpass >/dev/null || {{ echo "HOST_MISSING_SSHPASS"; exit 1; }}
command -v rsync >/dev/null || {{ echo "HOST_MISSING_RSYNC"; exit 1; }}
PROJECT={shlex.quote(project)}
REMOTE={shlex.quote(remote)}
STANDBY_ROLE={shlex.quote(standby_role)}
PRIMARY_HEALTH={shlex.quote(health_url)}
cd "$PROJECT"
IMG=$(docker compose images -q 2>/dev/null | head -1)
if [ -z "$IMG" ]; then
  IMG=$(docker images --format '{{{{.ID}}}}' | head -1)
fi
if [ -z "$IMG" ]; then
  echo NO_IMAGE
  exit 1
fi
if {ssh_base} "$REMOTE" "docker image inspect '$IMG' >/dev/null 2>&1"; then
  echo IMAGE_SKIP
else
  TMP=/tmp/shuangxi-sync-$IMG.tar.gz
  docker save "$IMG" | gzip > "$TMP"
  {scp_base} "$TMP" "$REMOTE:/tmp/shuangxi-sync.tar.gz"
  {ssh_base} "$REMOTE" 'gzip -dc /tmp/shuangxi-sync.tar.gz | docker load && rm -f /tmp/shuangxi-sync.tar.gz'
  rm -f "$TMP"
  echo IMAGE_SYNCED
fi
{ssh_base} "$REMOTE" "mkdir -p '$PROJECT'"
rsync -az --delete-delay \\
  --exclude '.git' --exclude 'data/tasks.json' --exclude '__pycache__' --exclude '.venv' \\
  -e "{rsync_ssh}" "$PROJECT/" "$REMOTE:$PROJECT/"
{ssh_base} "$REMOTE" "export PROJECT='$PROJECT' STANDBY_ROLE='$STANDBY_ROLE' PRIMARY_HEALTH='$PRIMARY_HEALTH' && bash -s" <<'PATCH'
set -euo pipefail
cd "$PROJECT"
if [ -f .env ]; then
  if grep -q '^SERVER_ROLE=' .env; then
    sed -i "s/^SERVER_ROLE=.*/SERVER_ROLE=${STANDBY_ROLE}/" .env
  else
    echo "SERVER_ROLE=${STANDBY_ROLE}" >> .env
  fi
  if [ -n "$PRIMARY_HEALTH" ]; then
    if grep -q '^PRIMARY_HEALTH_URL=' .env; then
      sed -i "s|^PRIMARY_HEALTH_URL=.*|PRIMARY_HEALTH_URL=${PRIMARY_HEALTH}|" .env
    else
      echo "PRIMARY_HEALTH_URL=${PRIMARY_HEALTH}" >> .env
    fi
  fi
fi
PATCH
echo SYNC_OK
"""
    return run_ssh(script, server_id=local, on_long=on_long, detach=detach)
