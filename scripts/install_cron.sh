#!/usr/bin/env bash
# 安装主备监测：秒级循环守护（systemd 优先；否则 nohup + @reboot）。
# 用法: bash scripts/install_cron.sh primary|standby|both|remove
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
mkdir -p "$ROOT/data"

ROLE="${1:-}"
if [ -z "$ROLE" ]; then
  echo "usage: $0 primary|standby|both|remove"
  exit 1
fi

if [ -f "$ROOT/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  source "$ROOT/.env"
  set +a
fi

COORD_INTERVAL="${COORDINATOR_INTERVAL_SEC:-10}"
WATCH_INTERVAL="${WATCHDOG_INTERVAL_SEC:-30}"

OLD_COORD_MARK="# feishu_deepagent:primary_coordinator"
OLD_WATCH_MARK="# feishu_deepagent:standby_watchdog"
LOOP_MARK="# feishu_deepagent:ha_loop_reboot"

strip_old_cron() {
  local tmp
  tmp="$(mktemp)"
  (crontab -l 2>/dev/null || true) \
    | grep -vF "$OLD_COORD_MARK" \
    | grep -vF "$OLD_WATCH_MARK" \
    | grep -vF "$LOOP_MARK" \
    | grep -vF "primary_standby_coordinator.sh" \
    | grep -vF "standby_watchdog.sh" \
    | grep -vF "ha_loop.sh" \
    >"$tmp" || true
  if [ -s "$tmp" ]; then
    crontab "$tmp"
  else
    crontab -r 2>/dev/null || true
  fi
  rm -f "$tmp"
}

write_unit() {
  local name="$1" role="$2" interval="$3"
  local unit="/etc/systemd/system/${name}.service"
  cat >"$unit" <<EOF
[Unit]
Description=Feishu DeepAgent HA ${role} monitor (${interval}s)
After=network-online.target docker.service
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=${ROOT}
EnvironmentFile=-${ROOT}/.env
ExecStart=/bin/bash ${ROOT}/scripts/ha_loop.sh ${role}
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  systemctl enable --now "$name"
  echo "systemd: ${name} enabled (every ${interval}s)"
}

stop_unit() {
  local name="$1"
  systemctl disable --now "$name" 2>/dev/null || true
  rm -f "/etc/systemd/system/${name}.service"
}

kill_loop() {
  local role="$1"
  pkill -f "scripts/ha_loop.sh ${role}" 2>/dev/null || true
}

start_nohup() {
  local role="$1"
  kill_loop "$role"
  nohup bash "$ROOT/scripts/ha_loop.sh" "$role" >/dev/null 2>&1 &
  echo "nohup: ha_loop ${role} started (pid $!)"
}

ensure_reboot_cron() {
  local role="$1"
  local line="@reboot /bin/bash ${ROOT}/scripts/ha_loop.sh ${role} ${LOOP_MARK}"
  local tmp
  tmp="$(mktemp)"
  (crontab -l 2>/dev/null || true) | grep -vF "$LOOP_MARK" >"$tmp" || true
  echo "$line" >>"$tmp"
  crontab "$tmp"
  rm -f "$tmp"
  echo "cron: @reboot ha_loop ${role}"
}

install_role() {
  local role="$1" interval="$2"
  if command -v systemctl >/dev/null 2>&1 && [ "$(id -u)" -eq 0 ]; then
    write_unit "feishu-ha-${role}" "$role" "$interval"
  else
    start_nohup "$role"
    ensure_reboot_cron "$role"
  fi
}

remove_all() {
  strip_old_cron
  if command -v systemctl >/dev/null 2>&1; then
    stop_unit feishu-ha-primary
    stop_unit feishu-ha-standby
    systemctl daemon-reload 2>/dev/null || true
  fi
  kill_loop primary
  kill_loop standby
  echo "HA monitors removed"
}

strip_old_cron

case "$ROLE" in
  primary)
    install_role primary "$COORD_INTERVAL"
    ;;
  standby)
    install_role standby "$WATCH_INTERVAL"
    ;;
  both)
    install_role primary "$COORD_INTERVAL"
    install_role standby "$WATCH_INTERVAL"
    ;;
  remove)
    remove_all
    ;;
  *)
    echo "usage: $0 primary|standby|both|remove"
    exit 1
    ;;
esac
