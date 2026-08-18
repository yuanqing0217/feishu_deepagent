---
name: server-ops
description: 宿主机运维。用户要用自然语言查看、创建、修改服务器上的文件或做连续操作时使用。
---

# 服务器运维

通过独立 SSH 操作已配置的那台宿主机。
`server_shell` 的 command 就是宿主机命令，不要再包 `ssh user@ip`。

低风险命令（ls、pwd、cat、mkdir、echo、git status 等）调用 `server_shell` 后会立即执行，根据输出继续下一步。
高风险命令（rm、mv、chmod、关机等）先展示给用户，等回复「确认」再执行。
会重建双席、但还能再起来的命令（`docker compose up --build`、跑 `deploy.sh`）确认后在宿主机后台执行，不跟当前容器绑在一起。
会让服务停掉且不会自己起来的命令不要执行。
不要在没有输出的情况下声称已经成功。
---
