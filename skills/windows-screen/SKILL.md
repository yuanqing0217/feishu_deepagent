---
name: windows-screen
description: 通过 Windows 出站 Agent 截取桌面并回传到当前飞书会话。
---

# Windows 截屏

用户说「截屏 / 看我电脑屏幕 / Windows 桌面」时调用 `windows_screenshot`。

- Windows 无公网：本机需运行 `windows_agent`，主动连 bot 公网 health 端口。
- 图片直接发到当前聊天，不落盘。
- Agent 离线或超时要如实告知，不要假装成功。
