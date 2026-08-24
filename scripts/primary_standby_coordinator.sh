#!/usr/bin/env bash
# 在主服务器（sync_source）宿主机 cron 定时执行，例如 */1 * * * *
# 监测本机飞书 agent 状态变化，主动通知备机启停，避免双活冲突。
# 备机 watchdog 仍保留：主机宕机无法发指令时由备机自行探测拉起。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
STATE_DIR="${STATE_DIR:-$ROOT/data}"
STATE_FILE="$STATE_DIR/coordinator_primary_state"
DOWN_FILE="$STATE_DIR/coordinator_down_count"
LOG="$STATE_DIR/coordinator.log"
LOCK_FILE="$STATE_DIR/deploy.lock"

log() { echo "[$(date '+%F %T')] $*" | tee -a "$LOG"; }

if [ -f "$ROOT/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  source "$ROOT/.env"
  set +a
fi

if [ "${PRIMARY_COORDINATOR:-}" != "1" ]; then
  exit 0
fi

if [ -f "$LOCK_FILE" ]; then
  log "deploy lock present, skip"
  exit 0
fi

mkdir -p "$STATE_DIR"

primary_feishu_up() {
  if ! docker ps --filter name=shuangxi-agent --format '{{.Status}}' 2>/dev/null | grep -q Up; then
    return 1
  fi
  local port="${HEALTH_PORT:-27979}"
  curl -fsS --max-time 8 "http://127.0.0.1:${port}/health" 2>/dev/null | grep -q '"ok"[[:space:]]*:[[:space:]]*true'
}

DOWN_CONFIRM="${COORDINATOR_DOWN_CONFIRM:-2}"

if primary_feishu_up; then
  rm -f "$DOWN_FILE"
  current="up"
else
  current="down"
fi

if [ ! -f "$STATE_FILE" ]; then
  echo "$current" > "$STATE_FILE"
  log "bootstrap state=$current (no remote action)"
  exit 0
fi

last="$(tr -d '[:space:]' < "$STATE_FILE")"

if [ "$current" = "$last" ]; then
  exit 0
fi

# 状态边沿：down → 需连续确认若干次再通知备机启动（避免 deploy 短暂重启误触发）
if [ "$current" = "down" ] && [ "$last" = "up" ]; then
  count=1
  if [ -f "$DOWN_FILE" ]; then
    count="$(cat "$DOWN_FILE" 2>/dev/null || echo 1)"
    count=$((count + 1))
  fi
  echo "$count" > "$DOWN_FILE"
  if [ "$count" -lt "$DOWN_CONFIRM" ]; then
    log "primary down ($count/$DOWN_CONFIRM), waiting confirm"
    exit 0
  fi
  log "primary feishu DOWN → remote standby START"
  if bash "$ROOT/scripts/remote_standby.sh" bash scripts/agent_ctl.sh start; then
    echo "down" > "$STATE_FILE"
    rm -f "$DOWN_FILE"
    log "standby start OK"
  else
    log "standby start FAILED (watchdog may take over)"
  fi
  exit 0
fi

# 状态边沿：up → 立即通知备机停止，再记录本机已恢复
if [ "$current" = "up" ] && [ "$last" = "down" ]; then
  log "primary feishu UP → remote standby STOP"
  if bash "$ROOT/scripts/remote_standby.sh" bash scripts/agent_ctl.sh stop; then
    echo "up" > "$STATE_FILE"
    rm -f "$DOWN_FILE"
    log "standby stop OK"
  else
    log "standby stop FAILED (standby watchdog may stop later)"
    echo "up" > "$STATE_FILE"
  fi
  exit 0
fi

echo "$current" > "$STATE_FILE"
