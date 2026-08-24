#!/usr/bin/env bash
# 服务器唯一更新入口：拉代码 + 部署。会丢弃对仓库文件的手改，避免 git pull 冲突。
# 用法: bash scripts/update.sh
# 仅 .env / data/servers.json 等本地配置不会被 git 覆盖（它们在 .gitignore 或仅存在于服务器）。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
BRANCH="${1:-master}"

echo ">>> git fetch origin"
git fetch origin

echo ">>> git reset --hard origin/${BRANCH}  （放弃对代码文件的手改，解决 pull 冲突）"
git reset --hard "origin/${BRANCH}"

chmod +x "$ROOT"/scripts/*.sh 2>/dev/null || true

echo ">>> deploy"
bash "$ROOT/scripts/deploy.sh"
