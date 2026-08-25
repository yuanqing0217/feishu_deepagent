#!/usr/bin/env bash
# 幂等安装/更新主备相关 crontab（带标记行，重复执行会覆盖旧条目）。
# 用法:
#   bash scripts/install_cron.sh primary   # 主机协调器
#   bash scripts/install_cron.sh standby   # 备机 watchdog
#   bash scripts/install_cron.sh both
#   bash scripts/install_cron.sh remove    # 移除本脚本安装的条目
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
mkdir -p "$ROOT/data"

ROLE="${1:-}"
if [ -z "$ROLE" ]; then
  echo "usage: $0 primary|standby|both|remove"
  exit 1
fi

COORD_MARK="# feishu_deepagent:primary_coordinator"
WATCH_MARK="# feishu_deepagent:standby_watchdog"

COORD_INTERVAL="${COORDINATOR_CRON:-*/1 * * * *}"
WATCH_INTERVAL="${WATCHDOG_CRON:-*/2 * * * *}"

COORD_LINE="${COORD_INTERVAL} ${ROOT}/scripts/primary_standby_coordinator.sh >> ${ROOT}/data/coordinator.log 2>&1 ${COORD_MARK}"
WATCH_LINE="${WATCH_INTERVAL} ${ROOT}/scripts/standby_watchdog.sh >> ${ROOT}/data/watchdog.log 2>&1 ${WATCH_MARK}"

ensure_cron_daemon() {
  if command -v systemctl >/dev/null 2>&1; then
    systemctl enable --now cron 2>/dev/null || systemctl enable --now crond 2>/dev/null || true
  fi
}

current_crontab() {
  crontab -l 2>/dev/null || true
}

strip_managed() {
  current_crontab | grep -vF "$COORD_MARK" | grep -vF "$WATCH_MARK" || true
}

install_lines() {
  local want_coord="$1" want_watch="$2"
  local tmp
  tmp="$(mktemp)"
  strip_managed > "$tmp"
  if [ "$want_coord" = "1" ]; then
    echo "$COORD_LINE" >> "$tmp"
  fi
  if [ "$want_watch" = "1" ]; then
    echo "$WATCH_LINE" >> "$tmp"
  fi
  # 去掉末尾空文件导致 crontab 报 empty
  if [ ! -s "$tmp" ]; then
    crontab -r 2>/dev/null || true
  else
    crontab "$tmp"
  fi
  rm -f "$tmp"
}

ensure_cron_daemon

case "$ROLE" in
  primary)
    install_lines 1 0
    echo "cron installed: primary coordinator (${COORD_INTERVAL})"
    ;;
  standby)
    install_lines 0 1
    echo "cron installed: standby watchdog (${WATCH_INTERVAL})"
    ;;
  both)
    install_lines 1 1
    echo "cron installed: primary + standby"
    ;;
  remove)
    install_lines 0 0
    echo "cron removed: feishu_deepagent markers"
    ;;
  *)
    echo "usage: $0 primary|standby|both|remove"
    exit 1
    ;;
esac

crontab -l 2>/dev/null | grep -F "feishu_deepagent:" || true
