#!/usr/bin/env bash
# 在宿主机直接同步到备机（不经过容器 SSH 绕回）。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
export ROOT
LOG="${ROOT}/data/sync.log"
mkdir -p "${ROOT}/data"

log() { echo "[$(date '+%F %T')] $*" | tee -a "$LOG"; }

log "=== sync_to_standby_host 开始 ==="

if [ ! -f "$ROOT/data/servers.json" ]; then
  log "ERROR: 缺少 data/servers.json"
  exit 1
fi
if [ ! -f "$ROOT/.env" ]; then
  log "ERROR: 缺少 .env"
  exit 1
fi

set -a
# shellcheck disable=SC1091
source "$ROOT/.env"
set +a

eval "$(python3 - "$ROOT" <<'PY'
import json, os, shlex, sys
root = sys.argv[1]
cfg = json.loads(open(f"{root}/data/servers.json", encoding="utf-8").read())
standby = cfg.get("servers", {}).get("standby") or {}
primary = cfg.get("servers", {}).get("primary") or {}
project = cfg.get("project_path") or "/root/feishu_deepagent"
host = (standby.get("host") or "").strip()
if not host or "公网IP" in host:
    raise SystemExit(f"echo ERROR_STANDBY_HOST; exit 1  # invalid host: {host!r}")
port = str(standby.get("port") or 22)
user = (standby.get("user") or "root").strip()
pwd = (standby.get("password") or "").strip()
if pwd in ("", "你的root密码"):
    pwd = os.environ.get("SSH_PASSWORD", "").strip()
if not pwd:
    raise SystemExit("echo ERROR_NO_PASSWORD; exit 1")
health = (primary.get("health_url") or "").strip()
remote = f"{user}@{host}"
for k, v in [
    ("PROJECT", project),
    ("STANDBY_HOST", host),
    ("STANDBY_PORT", port),
    ("STANDBY_USER", user),
    ("REMOTE", remote),
    ("SSHPASS", pwd),
    ("PRIMARY_HEALTH", health),
    ("STANDBY_ROLE", os.environ.get("STANDBY_SERVER_ROLE", "standby")),
]:
    print(f"export {k}={shlex.quote(str(v))}")
PY
)"

command -v sshpass >/dev/null || { log "ERROR: 宿主机未安装 sshpass"; exit 1; }
command -v rsync >/dev/null || { log "ERROR: 宿主机未安装 rsync"; exit 1; }
command -v docker >/dev/null || { log "ERROR: 未安装 docker"; exit 1; }

export SSHPASS
SSH="sshpass -e ssh -o StrictHostKeyChecking=accept-new -p ${STANDBY_PORT}"
SCP="sshpass -e scp -o StrictHostKeyChecking=accept-new -P ${STANDBY_PORT}"
RSYNC_SSH="sshpass -e ssh -o StrictHostKeyChecking=accept-new -p ${STANDBY_PORT}"

cd "$PROJECT"
log "项目: $PROJECT → $REMOTE"

IMG="$(docker compose images -q 2>/dev/null | head -1 || true)"
if [ -z "$IMG" ]; then
  IMG="$(docker images --format '{{.ID}}' | head -1 || true)"
fi
if [ -z "$IMG" ]; then
  log "ERROR: 找不到镜像，请先 docker compose build"
  exit 1
fi
log "镜像 ID: $IMG"

if $SSH "$REMOTE" "docker image inspect '$IMG' >/dev/null 2>&1"; then
  log "IMAGE_SKIP（备机已有同镜像）"
else
  TMP="/tmp/shuangxi-sync-${IMG}.tar.gz"
  log "导出并传输镜像..."
  docker save "$IMG" | gzip > "$TMP"
  $SCP "$TMP" "$REMOTE:/tmp/shuangxi-sync.tar.gz"
  $SSH "$REMOTE" 'gzip -dc /tmp/shuangxi-sync.tar.gz | docker load && rm -f /tmp/shuangxi-sync.tar.gz'
  rm -f "$TMP"
  log "IMAGE_SYNCED"
fi

log "同步项目文件..."
$SSH "$REMOTE" "mkdir -p '$PROJECT'"
rsync -az --delete-delay \
  --exclude '.git' --exclude 'data/tasks.json' --exclude '__pycache__' --exclude '.venv' \
  -e "$RSYNC_SSH" "$PROJECT/" "$REMOTE:$PROJECT/"

log "修正备机 .env 差异项..."
$SSH "$REMOTE" "PROJECT='$PROJECT' STANDBY_ROLE='$STANDBY_ROLE' PRIMARY_HEALTH='$PRIMARY_HEALTH' bash -s" <<'PATCH'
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

log "SYNC_OK"
exit 0
