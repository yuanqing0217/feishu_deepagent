#!/usr/bin/env bash
# 服务器唯一部署入口：build →（主服务器）同步备机 → up
# 不要直接用 docker compose up --build，否则不会同步备机。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
mkdir -p "${ROOT}/data"

if [ -f "$ROOT/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  source "$ROOT/.env"
  set +a
fi
ROLE="${SERVER_ROLE:-primary}"

echo "[1/3] docker compose build ..."
docker compose build

if [ "$ROLE" = "primary" ]; then
  echo "[2/3] 同步到备机 ..."
  bash "$ROOT/scripts/sync_to_standby_host.sh"
else
  echo "[2/3] 备机跳过同步"
fi

echo "[3/3] docker compose up -d ..."
docker compose up -d

echo "deploy 完成（角色: $ROLE）"
