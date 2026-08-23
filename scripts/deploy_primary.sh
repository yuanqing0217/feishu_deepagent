#!/usr/bin/env bash
# 主服务器推荐部署方式：build → 同步备机 → 启动（避免只 up --build 不同步）。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

echo "[1/3] docker compose build ..."
docker compose build

echo "[2/3] sync to standby ..."
bash "$ROOT/scripts/sync_to_standby.sh"

echo "[3/3] docker compose up -d ..."
docker compose up -d

echo "done."
