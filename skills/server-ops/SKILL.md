---
name: server-ops
description: 多服务器 SSH 运维。通过公网控制任意已配置服务器；与飞书 bot 运行位置无关。
---

# 服务器运维

在 `data/servers.json` 注册服务器后，全部经 **公网 SSH**（host + port）控制，不走内网 `host.docker.internal`。

- `server_shell`：`server` 填 id/别名（如 primary、备机），或 `auto` 自动选机。
- `list_servers`：各机 SSH、容器、健康检查。
- `probe_servers`：多台比对路径。

`bot_server`：仅标记飞书 bot 跑在哪台（重建该机会断会话），**不等于**默认控制目标。

`sync_source` / `sync_targets`：部署后从 source 同步镜像与代码到目标机。

不要在没有输出的情况下声称已经成功。
