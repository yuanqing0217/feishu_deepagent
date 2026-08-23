---
name: server-ops
description: 主备服务器运维。查看/修改两台服务器文件、连续 shell 操作、比对路径、故障时操作另一台时使用。
---

# 服务器运维

通过 SSH 管控主、备两台服务器（内网不通，走公网 IP + 密钥）。

## 工具

- `server_shell`：执行 shell。`server` 可填 `primary` / `standby` / `主` / `备`，默认 `auto` 自动选机。
- `list_servers`：两台服务器的 SSH、双席容器、健康检查状态。
- `probe_servers`：比对某路径在两台服务器上是否存在。

未指明主备时（例如「看下 root 下 test 文件夹」），先用 `probe_servers` 或让 `server_shell` 的 `auto` 探测后再执行。

## 策略

低风险命令立即执行；高风险等用户「确认」。
在本机执行会重建双席的命令时，确认后在宿主机后台跑，避免跟当前容器绑死。
主服务器 `docker compose build` / `up --build` 成功后自动同步备机：rsync 增量传文件；镜像仅在备机没有相同 ID 时传输；`.env` 同步后自动改为 `SERVER_ROLE=standby` 与 `PRIMARY_HEALTH_URL`。不启动备机 agent。
备机由宿主机 `scripts/standby_watchdog.sh` 探测主机健康，主机挂掉后本地 `docker compose up -d` 接管飞书长连接。

不要在没有输出的情况下声称已经成功。
