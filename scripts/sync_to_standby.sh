#!/usr/bin/env bash
# 主服务器宿主机：同步到备机 → 调用 sync_to_standby_host.sh
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
LOG="${ROOT}/data/sync.log"
mkdir -p "${ROOT}/data"
touch "$LOG"

echo "=== sync $(date '+%F %T') ===" >>"$LOG"
bash "$ROOT/scripts/sync_to_standby_host.sh" 2>&1 | tee -a "$LOG"
exit "${PIPESTATUS[0]}"
