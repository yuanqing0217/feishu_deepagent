#!/usr/bin/env bash
# 兼容习惯：服务器上请用本脚本或 update.sh，不要用裸 git pull。
exec "$(dirname "$0")/update.sh" "$@"
