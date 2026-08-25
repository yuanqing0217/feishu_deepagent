#!/usr/bin/env bash
# 秒级循环：调用 coordinator / watchdog。由 systemd 或 install_cron 拉起，单实例 flock。
# 用法: bash scripts/ha_loop.sh primary|standby
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
ROLE="${1:-}"
mkdir -p "$ROOT/data"

if [ -f "$ROOT/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  source "$ROOT/.env"
  set +a
fi

case "$ROLE" in
  primary)
    INTERVAL="${COORDINATOR_INTERVAL_SEC:-10}"
    SCRIPT="$ROOT/scripts/primary_standby_coordinator.sh"
    LOCK="$ROOT/data/ha_loop_primary.lock"
    LOG="$ROOT/data/coordinator.log"
    ;;
  standby)
    INTERVAL="${WATCHDOG_INTERVAL_SEC:-30}"
    SCRIPT="$ROOT/scripts/standby_watchdog.sh"
    LOCK="$ROOT/data/ha_loop_standby.lock"
    LOG="$ROOT/data/watchdog.log"
    ;;
  *)
    echo "usage: $0 primary|standby"
    exit 1
    ;;
esac

exec 9>"$LOCK"
if ! flock -n 9; then
  echo "[$(date '+%F %T')] ha_loop ${ROLE} already running, exit" >>"$LOG"
  exit 0
fi

echo "[$(date '+%F %T')] ha_loop ${ROLE} start interval=${INTERVAL}s" >>"$LOG"
while true; do
  bash "$SCRIPT" >>"$LOG" 2>&1 || true
  sleep "$INTERVAL"
done
