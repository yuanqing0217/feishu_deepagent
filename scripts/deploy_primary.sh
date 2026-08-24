#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
mkdir -p "${ROOT}/data"

echo "[1/3] docker compose build ..."
docker compose build 2>&1 | tee -a "${ROOT}/data/sync.log"

echo "[2/3] sync to standby ..."
bash "$ROOT/scripts/sync_to_standby.sh"

echo "[3/3] docker compose up -d ..."
docker compose up -d

echo "完成。日志: ${ROOT}/data/sync.log"
