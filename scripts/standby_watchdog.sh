#!/usr/bin/env bash
# 在备用服务器宿主机上由 cron 定时执行（例如 */2 * * * *）。
# 兜底：主服务器 health 不可达且本机 agent 未运行时，连续失败后本地拉起。
# 主恢复后：health 连续正常则自动停止本机 agent（与主机 coordinator 停备双路径，避免双活）。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

if [ -z "${PRIMARY_HEALTH_URL:-}" ] && [ -f "$ROOT/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  source "$ROOT/.env"
  set +a
fi

PRIMARY_HEALTH_URL="${PRIMARY_HEALTH_URL:-}"
FAIL_THRESHOLD="${FAIL_THRESHOLD:-3}"
RECOVERY_THRESHOLD="${RECOVERY_THRESHOLD:-3}"
STATE_DIR="${STATE_DIR:-$ROOT/data}"
FAIL_FILE="$STATE_DIR/standby_fail_count"
RECOVER_FILE="$STATE_DIR/standby_recover_count"
LOG="$STATE_DIR/watchdog.log"

log() { echo "[$(date '+%F %T')] $*" | tee -a "$LOG"; }

# 被 ha_loop 重定向时，避免 tee 重复写同一文件
if [ -t 1 ]; then
  :
else
  log() { echo "[$(date '+%F %T')] $*"; }
fi

primary_healthy() {
  curl -fsS --max-time 8 "$PRIMARY_HEALTH_URL" 2>/dev/null | grep -q '"ok"[[:space:]]*:[[:space:]]*true'
}

agent_running() {
  docker ps --filter name=shuangxi-agent --format '{{.Status}}' 2>/dev/null | grep -q Up
}

if [ -z "$PRIMARY_HEALTH_URL" ]; then
  log "PRIMARY_HEALTH_URL not set"
  exit 1
fi

# --- 本机 agent 已在跑：主恢复则兜底停备，避免与主双活 ---
if agent_running; then
  if primary_healthy; then
    count=0
    if [ -f "$RECOVER_FILE" ]; then
      count="$(cat "$RECOVER_FILE" 2>/dev/null || echo 0)"
    fi
    count=$((count + 1))
    echo "$count" > "$RECOVER_FILE"
    rm -f "$FAIL_FILE"
    if [ "$count" -ge "$RECOVERY_THRESHOLD" ]; then
      log "primary healthy ($count/$RECOVERY_THRESHOLD), stopping local standby agent"
      bash "$ROOT/scripts/agent_ctl.sh" stop
      rm -f "$RECOVER_FILE"
      log "standby agent stopped (failback)"
    else
      log "primary healthy ($count/$RECOVERY_THRESHOLD), waiting before stop"
    fi
  else
    rm -f "$RECOVER_FILE"
    rm -f "$FAIL_FILE"
  fi
  exit 0
fi

rm -f "$RECOVER_FILE"

# --- 本机 agent 未跑：主不可用则累计失败，达阈值后拉起 ---
if primary_healthy; then
  rm -f "$FAIL_FILE"
  exit 0
fi

count=0
if [ -f "$FAIL_FILE" ]; then
  count="$(cat "$FAIL_FILE" 2>/dev/null || echo 0)"
fi
count=$((count + 1))
echo "$count" > "$FAIL_FILE"

if [ "$count" -lt "$FAIL_THRESHOLD" ]; then
  log "primary unhealthy ($count/$FAIL_THRESHOLD), waiting"
  exit 0
fi

log "primary unreachable, starting local agent (watchdog fallback)"
bash "$ROOT/scripts/agent_ctl.sh" start
rm -f "$FAIL_FILE"
log "watchdog start done"
