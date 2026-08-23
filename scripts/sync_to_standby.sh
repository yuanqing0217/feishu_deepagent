#!/usr/bin/env bash
# 主服务器宿主机执行：把镜像与项目同步到备机（需已 build、已配置 data/servers.json）。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
LOG="${ROOT}/data/sync.log"
mkdir -p "${ROOT}/data"

{
  echo "=== sync $(date '+%F %T') ==="
  docker compose run --rm --no-deps \
    --env-file .env \
    -e DATA_DIR=/app/data \
    -v "${ROOT}/data:/app/data" \
    -v "${ROOT}/ssh:/run/ssh:ro" \
    agent python -u scripts/sync_standby.py
} >>"$LOG" 2>&1

tail -20 "$LOG"
