#!/usr/bin/env bash
# 检查主→备同步前置条件，不执行同步。
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
OK=0
fail() { echo "[FAIL] $*"; OK=1; }
pass() { echo "[OK]   $*"; }

echo "=== 双席同步环境检查 $(date '+%F %T') ==="
echo "项目目录: $ROOT"

if [ -f "$ROOT/data/servers.json" ]; then
  pass "data/servers.json 存在"
  if grep -q '公网IP' "$ROOT/data/servers.json"; then
    fail "servers.json 仍有「公网IP」占位符，请改成真实 IP"
  else
    pass "servers.json 未发现 IP 占位符"
  fi
else
  fail "缺少 data/servers.json（从 config/servers.example.json 复制并填写）"
fi

if [ -f "$ROOT/.env" ]; then
  pass ".env 存在"
else
  fail "缺少 .env"
fi

command -v docker >/dev/null && pass "docker" || fail "未安装 docker"
command -v sshpass >/dev/null && pass "sshpass（宿主机）" || fail "宿主机未安装 sshpass → apt-get install -y sshpass"
command -v rsync >/dev/null && pass "rsync（宿主机）" || fail "宿主机未安装 rsync → apt-get install -y rsync"

if [ -x "$ROOT/scripts/sync_to_standby.sh" ]; then
  pass "scripts/sync_to_standby.sh"
else
  fail "缺少 scripts/sync_to_standby.sh（请更新代码或 git pull）"
fi

if docker compose ps -a 2>/dev/null | grep -q shuangxi-agent; then
  pass "shuangxi-agent 容器记录存在"
else
  echo "[WARN] 尚未 build/up，可先 docker compose build"
fi

# 从 servers.json 读备机（简单 grep，避免依赖 jq）
STANDBY_HOST="$(python3 -c "
import json,sys
try:
    d=json.load(open('data/servers.json'))
    s=d.get('servers',{}).get('standby',{})
    print(s.get('host',''))
except Exception as e:
    print('', end='')
" 2>/dev/null || true)"

STANDBY_PORT="$(python3 -c "
import json
try:
    d=json.load(open('data/servers.json'))
    print(d.get('servers',{}).get('standby',{}).get('port',22))
except Exception:
    print(22)
" 2>/dev/null || echo 22)"

if [ -n "$STANDBY_HOST" ] && [ "$STANDBY_HOST" != "备用服务器公网IP" ]; then
  pass "备机 host=$STANDBY_HOST port=$STANDBY_PORT"
  if [ -f "$ROOT/.env" ]; then set -a; source "$ROOT/.env"; set +a; fi
  if [ -n "${SSH_PASSWORD:-}" ]; then
    export SSHPASS="$SSH_PASSWORD"
    if sshpass -e ssh -p "$STANDBY_PORT" -o StrictHostKeyChecking=accept-new -o ConnectTimeout=8 \
      "root@${STANDBY_HOST}" echo ok 2>/dev/null; then
      pass "SSH 到备机成功"
    else
      fail "SSH 到备机失败（检查 IP/端口/NAT/密码）"
    fi
  else
    fail ".env 未设置 SSH_PASSWORD"
  fi
else
  fail "servers.json 备机 host 未配置"
fi

echo "---"
if [ "$OK" -eq 0 ]; then
  echo "检查通过。执行同步: bash scripts/sync_to_standby.sh"
else
  echo "请先修复上述 FAIL 项。"
fi
exit "$OK"
