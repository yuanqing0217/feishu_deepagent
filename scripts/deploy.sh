#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
mkdir -p "${ROOT}/data"
LOCK="${ROOT}/data/deploy.lock"
touch "$LOCK"
trap 'rm -f "$LOCK"' EXIT

echo "[1/3] docker compose build ..."
docker compose build

SYNC_TARGETS="$(python3 -c "
import json
c=json.load(open('data/servers.json'))
t=c.get('sync_targets') or []
print('yes' if t else 'no')
" 2>/dev/null || echo no)"

if [ "$SYNC_TARGETS" = "yes" ]; then
  echo "[2/3] 同步到配置的目标服务器 ..."
  bash "$ROOT/scripts/sync_to_standby_host.sh"
else
  echo "[2/3] 未配置 sync_targets，跳过同步"
fi

echo "[3/3] docker compose up -d ..."
docker compose up -d

echo "deploy 完成"
