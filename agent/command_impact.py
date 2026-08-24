from __future__ import annotations

import json
import os
import re
from typing import Any, Literal

from agent.command_policy import _split_parts, _strip_heredocs, is_safe_command

Level = Literal["none", "restart", "fatal"]

CLASSIFY_SYSTEM = """你是双席的命令影响审查员，只判断这条宿主机命令对 Docker 服务 shuangxi-agent 的影响。
只输出一个 JSON 对象，不要 Markdown，不要解释。
{"level":"none","reason":"..."}
level 只能是 none / restart / fatal：
- none：不打断当前双席进程。写脚本、查看、git status、docker ps、compose build（只编镜像）都算 none。仅仅把 docker compose 写进文件、并不执行，也是 none。
- restart：会停掉或重建当前容器，但按这条命令服务能再起来。例如 docker compose up、up -d --build、compose restart、docker restart shuangxi-agent、执行含 compose up 的 deploy.sh、git pull && docker compose up。
- fatal：会让服务停掉且不会自动起来。例如 compose down 且没有随后的 up、docker stop/rm/kill shuangxi-agent 且没有再 start/up、systemctl stop docker、关机、删掉项目目录。
不确定时选 fatal。reason 不超过 40 字。
"""

COMPOSE_UP = {"up", "restart", "start"}
COMPOSE_DOWN = {"down", "stop", "kill", "rm", "remove"}
FATAL_HOST = re.compile(
    r"(?:^|[;\n|&])\s*(reboot|shutdown|halt|poweroff|mkfs|fdisk)\b"
    r"|\bdd\s+[^\n]*\bof=/dev/"
    r"|\brm\s+-[^\n]*\brf\b[^\n]*(feishu|shuangxi|compose|docker)",
    re.I,
)


def classify_command(command: str, server_id: str | None = None) -> dict[str, Any]:
    command = (command or "").strip()
    if not command:
        return {"level": "none", "reason": "空命令", "source": "rules"}
    if server_id and _is_remote_provision(command, server_id):
        return {
            "level": "none",
            "reason": "在远端服务器安装依赖，不影响本机正在跑的双席",
            "source": "rules",
            "confident": True,
        }
    ruled = classify_by_rules(command)
    if ruled and ruled["level"] == "fatal":
        return ruled
    if ruled and ruled["level"] in {"restart", "none"} and ruled.get("confident"):
        return ruled
    llm = classify_by_llm(command)
    if llm:
        if ruled and ruled["level"] == "fatal":
            return ruled
        if llm["level"] == "none" and ruled and ruled["level"] == "restart":
            return ruled
        return llm
    if ruled:
        return ruled
    visible = _strip_heredocs(command)
    if server_id:
        try:
            from agent.servers import is_self_host

            if not is_self_host(server_id):
                if _is_remote_provision(command, server_id):
                    return {"level": "none", "reason": "远端安装依赖", "source": "fallback"}
                # 远端操作，不确定时放行到确认流程，不要直接 fatal
                if re.search(r"\b(docker|systemctl|compose)\b", visible, re.I):
                    return {"level": "none", "reason": "远端运维，需确认后执行", "source": "fallback"}
        except Exception:
            pass
    if re.search(r"\b(docker|systemctl|reboot|shutdown|halt|poweroff|compose)\b", visible, re.I):
        return {"level": "fatal", "reason": "无法判断影响，已拦截", "source": "fallback"}
    return {"level": "none", "reason": "未识别为会影响双席服务", "source": "fallback"}


def needs_detach(command: str, server_id: str | None = None) -> bool:
    impact = classify_command(command, server_id)
    if str(impact.get("level") or "") != "restart":
        return False
    try:
        from agent.servers import is_self_host

        return is_self_host(server_id)
    except Exception:
        return True


def _is_remote_provision(command: str, server_id: str) -> bool:
    try:
        from agent.servers import is_self_host

        if is_self_host(server_id):
            return False
    except Exception:
        return False
    visible = _strip_heredocs(command)
    if re.search(r"\bapt(-get)?\s+install\b", visible, re.I):
        return True
    if re.search(r"\bsystemctl\s+(enable|start)\b", visible, re.I):
        return True
    if re.search(r"\bbash\s+[^\n]*install_standby_docker\.sh\b", visible, re.I):
        return True
    return False


def classify_by_rules(command: str) -> dict[str, Any] | None:
    visible = _strip_heredocs(command)
    if FATAL_HOST.search(visible):
        return {
            "level": "fatal",
            "reason": "关机、毁盘或删除项目后，双席不会自己起来",
            "source": "rules",
            "confident": True,
        }
    saw_up = False
    saw_down = False
    saw_restart = False
    saw_deploy = False
    for part in _split_parts(visible):
        tokens = _tokens(part)
        if not tokens:
            continue
        name = tokens[0].rsplit("/", 1)[-1]
        rest = tokens[1:]
        if name in {"systemctl", "service"} and _has(rest, {"stop"}) and any(
            "docker" in t for t in rest
        ):
            return {
                "level": "fatal",
                "reason": "停掉 Docker 后容器不会自动回来",
                "source": "rules",
                "confident": True,
            }
        if name in {"systemctl", "service"} and _has(rest, {"restart"}) and any(
            "docker" in t for t in rest
        ):
            saw_restart = True
            continue
        kind = _docker_kind(name, rest)
        if kind == "fatal":
            saw_down = True
        elif kind == "restart":
            saw_up = True
        elif kind == "restart-only":
            saw_restart = True
        if name in {"bash", "sh"} and any(_is_deploy_script(t) for t in rest):
            saw_deploy = True
        if _is_deploy_script(name):
            saw_deploy = True
    if saw_down and not saw_up and not saw_restart:
        return {
            "level": "fatal",
            "reason": "会停掉双席且命令里没有再拉起",
            "source": "rules",
            "confident": True,
        }
    if saw_up or saw_restart or saw_deploy:
        return {
            "level": "restart",
            "reason": "会重建或重启容器，但按命令内容服务能再起来",
            "source": "rules",
            "confident": True,
        }
    if is_safe_command(command):
        return {"level": "none", "reason": "不影响正在运行的双席进程", "source": "rules", "confident": True}
    return None


def classify_by_llm(command: str) -> dict[str, Any] | None:
    api_key = os.getenv("LLM_API_KEY", "").strip()
    if not api_key:
        return None
    model = os.getenv("LLM_MODEL", "deepseek-chat").strip()
    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": CLASSIFY_SYSTEM},
            {"role": "user", "content": command[:4000]},
        ],
        "max_tokens": 120,
        "temperature": 0,
    }
    if "deepseek" in model.lower():
        payload["thinking"] = {"type": "disabled"}
    try:
        import httpx
    except ImportError:
        return None
    try:
        with httpx.Client(timeout=20.0) as http:
            resp = http.post(
                _chat_url(),
                headers={"Authorization": f"Bearer {api_key}"},
                json=payload,
            )
            if resp.status_code >= 400:
                print(f"command impact llm failed {resp.status_code}: {resp.text[:300]}")
                return None
            choice = (resp.json().get("choices") or [{}])[0].get("message") or {}
            text = _message_text(choice)
    except Exception as exc:
        print(f"command impact llm error: {exc}")
        return None
    parsed = _parse_level(text)
    if not parsed:
        return None
    parsed["source"] = "llm"
    return parsed


def _docker_kind(name: str, rest: list[str]) -> Level | str | None:
    if name == "docker-compose":
        args = rest
    elif name == "docker" and rest and rest[0] == "compose":
        args = rest[1:]
    elif name == "docker" and rest:
        action = rest[0]
        target = " ".join(rest[1:])
        mentions_self = (not rest[1:]) or any(
            word in target for word in ("shuangxi", "agent", "$(docker")
        )
        if action in {"stop", "kill", "rm"} and mentions_self:
            return "fatal"
        if action in {"restart", "start"} and mentions_self:
            return "restart-only"
        return None
    else:
        return None
    if _has(args, COMPOSE_DOWN) and not _has(args, COMPOSE_UP):
        return "fatal"
    if _has(args, COMPOSE_UP):
        return "restart"
    return None


def _is_deploy_script(token: str) -> bool:
    name = token.rsplit("/", 1)[-1].lower()
    return name.endswith(".sh") and any(
        word in name for word in ("deploy", "update", "rebuild", "restart")
    )


def _has(tokens: list[str], names: set[str]) -> bool:
    return any(token in names for token in tokens)


def _tokens(part: str) -> list[str]:
    import shlex

    try:
        tokens = shlex.split(part, posix=True)
    except ValueError:
        tokens = part.split()
    while tokens and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[0]):
        tokens = tokens[1:]
    return tokens


def _chat_url() -> str:
    base = os.getenv("LLM_BASE_URL", "https://api.deepseek.com").rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    if base.endswith("/v1") or base.endswith("/v3"):
        return f"{base}/chat/completions"
    return f"{base}/v1/chat/completions"


def _message_text(choice: dict[str, Any]) -> str:
    content = choice.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                parts.append(str(item.get("text") or ""))
        return "".join(parts).strip()
    return ""


def _parse_level(text: str) -> dict[str, Any] | None:
    raw = (text or "").strip()
    match = re.search(r"\{.*\}", raw, re.S)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    level = str(data.get("level") or "").strip().lower()
    if level not in {"none", "restart", "fatal"}:
        return None
    reason = str(data.get("reason") or "").strip()[:80]
    return {"level": level, "reason": reason or "已判定"}
