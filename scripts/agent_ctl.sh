#!/usr/bin/env bash
# 本机 shuangxi-agent 启停（主/备均可调用）。start/stop 带 flock，避免主动/被动同时操作冲突。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
ACTION="${1:-status}"
LOCK="$ROOT/data/agent_ctl.lock"
mkdir -p "$ROOT/data"

agent_running() {
  docker ps --filter name=shuangxi-agent --format '{{.Status}}' 2>/dev/null | grep -q Up
}

health_ok() {
  local port="${HEALTH_PORT:-27979}"
  if [ -f "$ROOT/.env" ]; then
    set -a
    # shellcheck disable=SC1091
    source "$ROOT/.env"
    set +a
    port="${HEALTH_PORT:-27979}"
  fi
  curl -fsS --max-time 5 "http://127.0.0.1:${port}/health" 2>/dev/null | grep -q '"ok"[[:space:]]*:[[:space:]]*true'
}

do_start() {
  if agent_running && health_ok; then
    echo "agent already running and healthy"
    return 0
  fi
  if agent_running; then
    echo "agent up but unhealthy, leave running"
    return 0
  fi
  if ! docker compose images -q 2>/dev/null | grep -q .; then
    echo "WARN: no local image; compose may try to build"
  fi
  docker compose up -d --no-build 2>/dev/null || docker compose up -d
  echo "agent started"
}

do_stop() {
  if ! agent_running; then
    echo "agent not running"
    return 0
  fi
  docker compose down
  echo "agent stopped"
}

case "$ACTION" in
  start|stop)
    exec 8>"$LOCK"
    # 等最多 120s，避免主动 SSH start 与被动 watchdog start 交错把 compose 打乱
    if ! flock -w 120 8; then
      echo "ERROR: agent_ctl lock timeout"
      exit 1
    fi
    if [ "$ACTION" = "start" ]; then
      do_start
    else
      do_stop
    fi
    ;;
  status)
    if agent_running; then
      if health_ok; then
        echo "up healthy"
      else
        echo "up unhealthy"
      fi
    else
      echo "down"
    fi
    ;;
  *)
    echo "usage: $0 start|stop|status"
    exit 1
    ;;
esac
