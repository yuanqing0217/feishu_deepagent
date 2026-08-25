#!/usr/bin/env bash
# 主机监测本机飞书 agent，主动通知备机启停。
# 稳态也会补偿：已是 down 仍会定期尝试拉起备机（避免只认边沿导致不动作）。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
STATE_DIR="${STATE_DIR:-$ROOT/data}"
STATE_FILE="$STATE_DIR/coordinator_primary_state"
DOWN_FILE="$STATE_DIR/coordinator_down_count"
LOG="$STATE_DIR/coordinator.log"
LOCK_FILE="$STATE_DIR/deploy.lock"

log() { echo "[$(date '+%F %T')] $*"; }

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

notify_standby_start() {
  log "primary feishu DOWN → remote standby START"
  if bash "$ROOT/scripts/remote_standby.sh" bash scripts/agent_ctl.sh start; then
    echo "down" > "$STATE_FILE"
    rm -f "$DOWN_FILE"
    log "standby start OK"
    return 0
  fi
  log "standby start FAILED (watchdog may take over)"
  return 1
}

notify_standby_stop() {
  log "primary feishu UP → remote standby STOP"
  if bash "$ROOT/scripts/remote_standby.sh" bash scripts/agent_ctl.sh stop; then
    echo "up" > "$STATE_FILE"
    rm -f "$DOWN_FILE"
    log "standby stop OK"
    return 0
  fi
  log "standby stop FAILED (standby watchdog may stop later)"
  echo "up" > "$STATE_FILE"
  return 1
}

DOWN_CONFIRM="${COORDINATOR_DOWN_CONFIRM:-2}"

if primary_feishu_up; then
  rm -f "$DOWN_FILE"
  current="up"
else
  current="down"
fi

last="unknown"
if [ -f "$STATE_FILE" ]; then
  last="$(tr -d '[:space:]' < "$STATE_FILE")"
fi

# --- 本机 up：通知备机停（边沿或首次）---
if [ "$current" = "up" ]; then
  if [ "$last" != "up" ]; then
    notify_standby_stop || true
  else
    echo "up" > "$STATE_FILE"
  fi
  exit 0
fi

# --- 本机 down：累计确认后拉起备机；已是 down 也定期重试 ---
count=0
if [ -f "$DOWN_FILE" ]; then
  count="$(cat "$DOWN_FILE" 2>/dev/null || echo 0)"
fi
count=$((count + 1))
echo "$count" > "$DOWN_FILE"

if [ "$count" -lt "$DOWN_CONFIRM" ]; then
  log "primary down ($count/$DOWN_CONFIRM), waiting confirm (last=$last)"
  exit 0
fi

# 已确认 down：无论 last 是 up/down/unknown，都尝试确保备机启动
notify_standby_start || true
