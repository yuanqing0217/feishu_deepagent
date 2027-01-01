# 飞书 Deep Agent（双席）

飞书里的职场助手。用户发文字、照片、Word 或 PDF 后，进程用 OpenAI 兼容接口做工具调用，可以写云文档、建任务、查天气、生成图片，并在确认后通过 SSH 操作已配置的服务器。

这是自用机器人，不是公开演示。运行需要你自己的飞书应用和模型密钥。仓库里的示例配置只有占位符。

## 能做什么

- 飞书长连接收发文字、图片、文件和富文本
- 自定义工具循环，最多 8 轮
- 读取 Word / PDF / 文本 / Markdown，扫描件 PDF 会拒绝
- 创建并分享飞书文档，创建、列出、完成飞书任务
- 识图、解二维码、文生图
- 天气查询（Open-Meteo）
- 多服务器 SSH：低风险命令直接执行，其余命令要回复「确认」或「确认执行」
- 可选的 Windows 出站截屏
- 主备部署脚本

聊天记录、已上传文件正文和待确认命令写在 `DATA_DIR`（默认 `data/`）。照片字节仍只放在内存里。进程重启后，待确认命令还在，但仍要再回复「确认」才会执行。

## 本地运行

需要 Python 3.11+。

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

编辑 `.env`，至少填写：

- `FEISHU_APP_ID`
- `FEISHU_APP_SECRET`

要真正对话，再填写 `LLM_API_KEY`。识图需要 `VISION_MODEL`。生图、SSH、Windows 截屏都是可选的。

```bash
python scripts/feishu_ws.py
```

没有飞书 App ID 或 Secret 时，进程会直接退出。没有 `LLM_API_KEY` 时，长连接仍可启动，但不会调用模型。

## Docker

```bash
cp .env.example .env
docker compose up -d --build
```

Compose 会读取本地 `.env`，挂载 `./ssh` 和 `./data`，并映射健康检查端口。镜像会带上 `skills/**/*.md`，这样容器里的 Skill 说明和本地一致。

服务器更新用 `bash scripts/update.sh`。它会 `git reset --hard` 到远端分支，仓库里的手改会被丢掉。`.env` 和 `data/servers.json` 不在 git 里，不会被这次 reset 覆盖。

## 测试

这些测试不需要飞书、模型或 SSH 凭据：

```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

覆盖命令策略、确认/取消匹配、文件抽取、工具参数、消息去重、SSH 超时、文档写入失败和重启后的待确认命令。

## 配置说明

| 变量 | 作用 |
| --- | --- |
| `FEISHU_APP_ID` / `FEISHU_APP_SECRET` | 飞书应用凭据，必填 |
| `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` | OpenAI 兼容对话接口 |
| `VISION_MODEL` | 看图模型 |
| `IMAGE_MODEL*` | 文生图模型，可留空 |
| `DATA_DIR` | 任务缓存、聊天记录、待确认命令 |
| `HEALTH_PORT` | 健康检查和 Windows Agent 端口 |
| `SSH_*` 或 `data/servers.json` | 服务器连接。密码和密钥不要提交 |
| `WIN_AGENT_TOKEN` | 非空时启用 Windows 截屏接口 |

多机 SSH 示例见 `config/servers.example.json`。复制为 `data/servers.json` 后再填真实地址。

SSH 和 Windows 截屏会碰到你自己的机器，不要把真实主机、密码、token 写进仓库或聊天。

## 确认规则

- 立即执行的命令只包括查看类命令，以及不含重定向的少量写入（如 `mkdir`、`touch`）。
- `curl`、`env`、`printenv`，以及未加引号的 `>` / `>>`，都要确认。
- 只有「确认」和「确认执行」会执行待确认命令。「好的」、`ok`、`yes` 不会。
- 只有发起该命令的人可以确认或取消。
- 一次匹配到多台服务器时，需要确认的命令会要求先指定一台。
- 确认时会再判断一次命令影响；会让服务停掉且起不来的命令仍会被拒绝。

## 目录

- `scripts/feishu_ws.py`：飞书长连接入口
- `agent/`：运行时、工具、记忆、命令策略
- `skills/`：服务器运维、天气、Windows 截屏
- `windows_agent/`：Windows 本机截屏助手
- `scripts/`：部署和主备脚本
