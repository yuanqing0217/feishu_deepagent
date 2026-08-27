# Windows 出站截屏 Agent

Windows **无公网 IP** 时，在本机运行此 Agent，主动连接 Linux 飞书 bot 的公网 health 端口，领取截屏任务并回传 PNG；bot 用现有能力发到飞书当前聊天。

## 一键启动（推荐）

双击或在终端执行：

```powershell
cd windows_agent
.\start.bat
# 或
powershell -ExecutionPolicy Bypass -File .\start.ps1
```

脚本会自动：创建 `.venv` → 安装依赖 → 读取 `.env` → 前台运行 Agent。

## 前提

1. 服务器 `.env` 已设置相同的 `WIN_AGENT_TOKEN=...`（非空即启用 API）。
2. 云厂商安全组 / 防火墙放行 bot 公网 `HEALTH_PORT`（默认 **27979**）的入站（至少允许你当前出口 IP）。
3. 本机已安装 **Python 3.11+**。

## 安装与启动

```powershell
cd windows_agent
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
notepad .env
python agent.py
```

`.env` 示例：

```env
BOT_BASE_URL=http://160.x.x.x:27979
WIN_AGENT_TOKEN=你的长随机串
```

看到 `register: 200` 后，在飞书对机器人说「截一下我电脑屏幕」。

## 开机自启（推荐：登录后启动）

不要用 LocalSystem 服务跑截屏（容易黑屏）。用「当前用户登录后」启动：

1. `Win+R` → `shell:startup`
2. 新建快捷方式，目标例如：

```text
C:\path\to\windows_agent\.venv\Scripts\pythonw.exe C:\path\to\windows_agent\agent.py
```

工作目录设为 `windows_agent`。

## 限制

- **锁屏 / 未登录会话**：可能截到黑屏或失败。
- **主备切换**：第一版请把 `BOT_BASE_URL` 指当前跑飞书 bot 的那台公网地址；备机接管后需改 URL 或再配 failover（未做）。
- 仅截屏，无键鼠控制。

## 排查

| 现象 | 检查 |
|------|------|
| register 401 | token 与服务器不一致 |
| register / poll 超时 | 公网 IP、端口、安全组、本机能否 `curl http://IP:27979/health` |
| 飞书说 Agent 未在线 | Agent 进程是否在跑；轮询是否成功 |
| 有图但飞书没收到 | bot 是否开通「获取与上传图片」权限并发布 |
