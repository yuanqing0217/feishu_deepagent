#!/usr/bin/env bash
# 在备用服务器宿主机上由 cron 定时执行（例如 */2 * * * *）。
# 主服务器双席正常时备机不启动 agent；连续探测失败后本地 docker compose up -d 接管飞书长连接。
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
STATE_DIR="${STATE_DIR:-$ROOT/data}"
FAIL_FILE="$STATE_DIR/standby_fail_count"

if docker ps --filter name=shuangxi-agent --format '{{.Status}}' 2>/dev/null | grep -q Up; then
  rm -f "$FAIL_FILE"
  exit 0
fi

if [ -z "$PRIMARY_HEALTH_URL" ]; then
  echo "PRIMARY_HEALTH_URL not set"
  exit 1
fi

if curl -fsS --max-time 8 "$PRIMARY_HEALTH_URL" >/dev/null 2>&1; then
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
  echo "primary unhealthy ($count/$FAIL_THRESHOLD), waiting"
  exit 0
fi

echo "primary down, starting standby agent"
cd "$ROOT"
if ! docker compose images -q 2>/dev/null | grep -q .; then
  echo "WARN: no local image; compose may try to build on standby"
fi
docker compose up -d --no-build 2>/dev/null || docker compose up -d
rm -f "$FAIL_FILE"
