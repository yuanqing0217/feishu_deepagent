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
servers = cfg.get("servers") or {}
src = cfg.get("sync_source") or cfg.get("deploy_source") or cfg.get("default") or "primary"
targets = cfg.get("sync_targets") or [k for k in servers if k != src]
if not targets:
    raise SystemExit("echo ERROR_NO_SYNC_TARGETS; exit 1")
# 当前脚本在 sync_source 宿主机上执行，先同步第一个目标（可扩展为多目标）
tid = str(targets[0])
standby = servers.get(tid) or {}
primary = servers.get("primary") or servers.get(src) or {}
project = cfg.get("project_path") or "/root/feishu_deepagent"
host = (standby.get("host") or "").strip()
if not host or "公网IP" in host:
    raise SystemExit(f"echo ERROR_TARGET_HOST; exit 1  # {tid} host={host!r}")
port = str(standby.get("port") or 22)
user = (standby.get("user") or "root").strip()
pwd = (standby.get("password") or "").strip()
if pwd in ("", "你的root密码"):
    pwd = os.environ.get("SSH_PASSWORD", "").strip()
if not pwd:
    raise SystemExit("echo ERROR_NO_PASSWORD; exit 1")
health = (primary.get("health_url") or cfg.get("primary_health_url") or "").strip()
remote = f"{user}@{host}"
for k, v in [
    ("PROJECT", project),
    ("SYNC_TARGET", tid),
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
REMOTE_PATH='export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:${PATH}"'

REMOTE_DOCKER="$($SSH "$REMOTE" "${REMOTE_PATH}; command -v docker" 2>/dev/null || true)"
if [ -z "$REMOTE_DOCKER" ]; then
  log "ERROR: 备机 ${STANDBY_HOST} 未安装 Docker，或 SSH 非交互环境下找不到 docker 命令"
  log "备机必须先装 Docker，故障转移和 load 镜像都依赖它。在备机执行："
  log "  bash scripts/install_standby_docker.sh"
  log "装好后在主服务器再跑: bash scripts/update.sh"
  exit 1
fi
log "备机 Docker: $REMOTE_DOCKER"

cd "$PROJECT"
log "项目: $PROJECT → $REMOTE"

resolve_image_ref() {
  local ref id
  ref="$(docker compose images agent --format '{{.Repository}}:{{.Tag}}' 2>/dev/null | grep -v ':<none>' | grep -v '^:$' | head -1 || true)"
  if [ -n "$ref" ] && docker image inspect "$ref" >/dev/null 2>&1; then
    echo "$ref"
    return 0
  fi
  ref="$(docker inspect shuangxi-agent --format '{{.Config.Image}}' 2>/dev/null || true)"
  if [ -n "$ref" ] && docker image inspect "$ref" >/dev/null 2>&1; then
    echo "$ref"
    return 0
  fi
  ref="$(docker compose config --images 2>/dev/null | head -1 || true)"
  if [ -n "$ref" ] && docker image inspect "$ref" >/dev/null 2>&1; then
    echo "$ref"
    return 0
  fi
  id="$(docker compose images -q agent 2>/dev/null | head -1 || true)"
  if [ -z "$id" ]; then
    id="$(docker compose images -q 2>/dev/null | head -1 || true)"
  fi
  if [ -n "$id" ]; then
    id="${id#sha256:}"
    if docker image inspect "$id" >/dev/null 2>&1; then
      echo "$id"
      return 0
    fi
    if docker image inspect "sha256:$id" >/dev/null 2>&1; then
      echo "sha256:$id"
      return 0
    fi
  fi
  return 1
}

IMG="$(resolve_image_ref || true)"
if [ -z "$IMG" ]; then
  log "ERROR: 找不到可导出的镜像，请先 docker compose build"
  exit 1
fi
IMG_ID="$(docker image inspect "$IMG" --format '{{.Id}}' 2>/dev/null || echo "$IMG")"
log "镜像: $IMG ($IMG_ID)"

if $SSH "$REMOTE" "${REMOTE_PATH}; ${REMOTE_DOCKER} image inspect '$IMG_ID' >/dev/null 2>&1 || ${REMOTE_DOCKER} image inspect '$IMG' >/dev/null 2>&1"; then
  log "IMAGE_SKIP（备机已有同镜像）"
else
  SAFE_ID="${IMG_ID#sha256:}"
  SAFE_ID="${SAFE_ID:0:12}"
  TMP="/tmp/shuangxi-sync-${SAFE_ID}.tar.gz"
  log "导出并传输镜像..."
  docker save "$IMG" | gzip > "$TMP"
  $SCP "$TMP" "$REMOTE:/tmp/shuangxi-sync.tar.gz"
  $SSH "$REMOTE" "${REMOTE_PATH}; gzip -dc /tmp/shuangxi-sync.tar.gz | ${REMOTE_DOCKER} load && rm -f /tmp/shuangxi-sync.tar.gz"
  rm -f "$TMP"
  log "IMAGE_SYNCED"
fi

log "同步项目文件..."
$SSH "$REMOTE" "mkdir -p '$PROJECT'"
rsync -az --delete-delay \
  --exclude '.git' --exclude '.env' --exclude 'data/tasks.json' --exclude '__pycache__' --exclude '.venv' \
  -e "$RSYNC_SSH" "$PROJECT/" "$REMOTE:$PROJECT/"

log "对齐备机 git（rsync 后避免 git pull 报 local changes）..."
$SSH "$REMOTE" "PROJECT='$PROJECT' BRANCH='master' bash -s" <<'GITALIGN'
set -euo pipefail
cd "$PROJECT"
git rev-parse --git-dir >/dev/null 2>&1 || exit 0
if git fetch origin "$BRANCH" 2>/dev/null && git rev-parse "origin/${BRANCH}" >/dev/null 2>&1; then
  git reset --hard "origin/${BRANCH}"
else
  git add -A
  git reset --quiet HEAD
fi
GITALIGN

log "修正备机 .env 差异项并检测修复 HA 配置..."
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
# 统一检测修复：备机 PRIMARY_COORDINATOR=0、health/阈值
export PRIMARY_HEALTH_URL_OVERRIDE="${PRIMARY_HEALTH:-}"
bash scripts/fix_ha_env.sh standby
PATCH

log "核对备机关键项..."
$SSH "$REMOTE" "cd '$PROJECT' && grep -E '^(PRIMARY_COORDINATOR|PRIMARY_HEALTH_URL|FAIL_THRESHOLD|RECOVERY_THRESHOLD)=' .env || true"

log "安装备机 HA 监测（秒级循环）..."
$SSH "$REMOTE" "cd '$PROJECT' && WATCHDOG_INTERVAL_SEC='${WATCHDOG_INTERVAL_SEC:-30}' bash scripts/install_cron.sh standby"

log "SYNC_OK"
exit 0
