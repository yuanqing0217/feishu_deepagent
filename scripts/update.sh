#!/usr/bin/env bash
# 服务器唯一更新入口：拉代码 + 部署。会丢弃对仓库文件的手改，避免 git pull 冲突。
# 用法: bash scripts/update.sh   （不要用 git pull，pull 遇到本地脏文件会失败）
# 仅 .env / data/servers.json 等本地配置不会被 git 覆盖（它们在 .gitignore 或仅存在于服务器）。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
BRANCH="${1:-master}"

if ! git diff --quiet HEAD 2>/dev/null || ! git diff --cached --quiet HEAD 2>/dev/null; then
  echo ">>> 检测到本地改动（常见于手改脚本或曾 chmod +x），将一并丢弃"
  git status -s || true
fi

echo ">>> git fetch origin"
git fetch origin

echo ">>> git reset --hard origin/${BRANCH}"
git reset --hard "origin/${BRANCH}"

echo ">>> deploy"
bash "$ROOT/scripts/deploy.sh"
