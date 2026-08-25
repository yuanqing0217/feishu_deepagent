#!/usr/bin/env bash
# 检测并修复主/备 .env 中与主备协调相关的项（幂等）。
# 用法: bash scripts/fix_ha_env.sh primary|standby
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
ROLE="${1:-}"
ENV_FILE="${ROOT}/.env"

if [ "$ROLE" != "primary" ] && [ "$ROLE" != "standby" ]; then
  echo "usage: $0 primary|standby"
  exit 1
fi

if [ ! -f "$ENV_FILE" ]; then
  echo "ERROR: missing .env"
  exit 1
fi

set_kv() {
  local key="$1" val="$2"
  if grep -q "^${key}=" "$ENV_FILE"; then
    local cur
    cur="$(grep "^${key}=" "$ENV_FILE" | head -1 | cut -d= -f2-)"
    if [ "$cur" = "$val" ]; then
      echo "  OK  ${key}=${val}"
      return 0
    fi
    sed -i "s|^${key}=.*|${key}=${val}|" "$ENV_FILE"
    echo "  FIX ${key}: '${cur}' -> '${val}'"
  else
    echo "${key}=${val}" >> "$ENV_FILE"
    echo "  ADD ${key}=${val}"
  fi
}

ensure_primary_health() {
  local url="${1:-}"
  if [ -z "$url" ]; then
    if [ -f "$ROOT/data/servers.json" ]; then
      url="$(python3 -c "
import json
c=json.load(open('data/servers.json'))
print((c.get('primary_health_url') or '').strip())
" 2>/dev/null || true)"
      if [ -z "$url" ]; then
        url="$(python3 -c "
import json
c=json.load(open('data/servers.json'))
s=(c.get('servers') or {}).get('primary') or {}
print((s.get('health_url') or '').strip())
" 2>/dev/null || true)"
      fi
    fi
  fi
  if [ -n "$url" ]; then
    set_kv PRIMARY_HEALTH_URL "$url"
  else
    if grep -q '^PRIMARY_HEALTH_URL=' "$ENV_FILE"; then
      echo "  OK  PRIMARY_HEALTH_URL 已存在"
    else
      echo "  WARN 无法自动写入 PRIMARY_HEALTH_URL（servers.json 未配 primary_health_url）"
    fi
  fi
}

echo "fix_ha_env: role=${ROLE}"

case "$ROLE" in
  primary)
    set_kv PRIMARY_COORDINATOR 1
    if ! grep -q '^COORDINATOR_DOWN_CONFIRM=' "$ENV_FILE"; then
      set_kv COORDINATOR_DOWN_CONFIRM 2
    else
      echo "  OK  COORDINATOR_DOWN_CONFIRM=$(grep '^COORDINATOR_DOWN_CONFIRM=' "$ENV_FILE" | head -1 | cut -d= -f2-)"
    fi
    ;;
  standby)
    set_kv PRIMARY_COORDINATOR 0
    ensure_primary_health "${PRIMARY_HEALTH_URL_OVERRIDE:-}"
    if ! grep -q '^FAIL_THRESHOLD=' "$ENV_FILE"; then
      set_kv FAIL_THRESHOLD 3
    else
      echo "  OK  FAIL_THRESHOLD=$(grep '^FAIL_THRESHOLD=' "$ENV_FILE" | head -1 | cut -d= -f2-)"
    fi
    if ! grep -q '^RECOVERY_THRESHOLD=' "$ENV_FILE"; then
      set_kv RECOVERY_THRESHOLD 3
    else
      echo "  OK  RECOVERY_THRESHOLD=$(grep '^RECOVERY_THRESHOLD=' "$ENV_FILE" | head -1 | cut -d= -f2-)"
    fi
    ;;
esac
