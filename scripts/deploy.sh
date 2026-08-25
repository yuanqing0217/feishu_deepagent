#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
mkdir -p "${ROOT}/data"
LOCK="${ROOT}/data/deploy.lock"
touch "$LOCK"
trap 'rm -f "$LOCK"' EXIT

echo "[1/5] docker compose build ..."
docker compose build

SYNC_TARGETS="$(python3 -c "
import json
c=json.load(open('data/servers.json'))
t=c.get('sync_targets') or []
print('yes' if t else 'no')
" 2>/dev/null || echo no)"

echo "[2/5] 检测并修复本机 HA .env ..."
if [ "$SYNC_TARGETS" = "yes" ]; then
  bash "$ROOT/scripts/fix_ha_env.sh" primary
else
  echo "  无 sync_targets，本机按备机角色检查（若误在备机跑 deploy）"
  bash "$ROOT/scripts/fix_ha_env.sh" standby || true
fi

if [ "$SYNC_TARGETS" = "yes" ]; then
  echo "[3/5] 同步到配置的目标服务器 ..."
  bash "$ROOT/scripts/sync_to_standby_host.sh"
else
  echo "[3/5] 未配置 sync_targets，跳过同步"
fi

echo "[4/5] docker compose up -d ..."
docker compose up -d

echo "[5/5] 安装/更新本机 cron ..."
if [ -f "$ROOT/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  source "$ROOT/.env"
  set +a
fi
if [ "$SYNC_TARGETS" = "yes" ]; then
  bash "$ROOT/scripts/install_cron.sh" primary
else
  echo "  未配置 sync_targets，跳过主机 coordinator cron（备机 cron 由同步脚本安装）"
fi

echo "deploy 完成"
