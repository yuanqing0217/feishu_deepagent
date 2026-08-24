#!/usr/bin/env bash
# 从 sync_source 宿主机 SSH 到 sync_targets[0]，在备机执行命令。
# 例: bash scripts/remote_standby.sh bash scripts/agent_ctl.sh start
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

if [ $# -lt 1 ]; then
  echo "usage: $0 <remote-command...>"
  exit 1
fi

if [ ! -f "$ROOT/data/servers.json" ]; then
  echo "ERROR: missing data/servers.json"
  exit 1
fi
if [ ! -f "$ROOT/.env" ]; then
  echo "ERROR: missing .env"
  exit 1
fi

set -a
# shellcheck disable=SC1091
source "$ROOT/.env"
set +a

eval "$(python3 - "$ROOT" <<'PY'
import json, os, shlex, sys
root = sys.argv[1]
cfg = json.loads(open(f"{root}/data/servers.json", encoding="utf-8").read())
servers = cfg.get("servers") or {}
src = cfg.get("sync_source") or cfg.get("deploy_source") or cfg.get("default") or "primary"
targets = cfg.get("sync_targets") or [k for k in servers if k != src]
if not targets:
    raise SystemExit("echo ERROR_NO_SYNC_TARGETS; exit 1")
tid = str(targets[0])
standby = servers.get(tid) or {}
project = cfg.get("project_path") or "/root/feishu_deepagent"
host = (standby.get("host") or "").strip()
if not host or "公网IP" in host:
    raise SystemExit(f"echo ERROR_TARGET_HOST; exit 1  # {tid}")
port = str(standby.get("port") or 22)
user = (standby.get("user") or "root").strip()
pwd = (standby.get("password") or "").strip()
if pwd in ("", "你的root密码"):
    pwd = os.environ.get("SSH_PASSWORD", "").strip()
if not pwd:
    raise SystemExit("echo ERROR_NO_PASSWORD; exit 1")
remote = f"{user}@{host}"
for k, v in [
    ("PROJECT", project),
    ("SYNC_TARGET", tid),
    ("STANDBY_HOST", host),
    ("STANDBY_PORT", port),
    ("REMOTE", remote),
    ("SSHPASS", pwd),
]:
    print(f"export {k}={shlex.quote(str(v))}")
PY
)"

command -v sshpass >/dev/null || { echo "ERROR: sshpass not installed"; exit 1; }

REMOTE_CMD="$*"
export SSHPASS
SSH="sshpass -e ssh -o StrictHostKeyChecking=accept-new -p ${STANDBY_PORT}"
REMOTE_PATH='export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:${PATH}"'

$SSH "$REMOTE" "${REMOTE_PATH}; cd '${PROJECT}' && ${REMOTE_CMD}"
