from __future__ import annotations

import re
import shlex

SAFE_COMMANDS = {
    "ls",
    "pwd",
    "echo",
    "cat",
    "head",
    "tail",
    "mkdir",
    "touch",
    "date",
    "whoami",
    "id",
    "hostname",
    "uname",
    "uptime",
    "df",
    "du",
    "free",
    "wc",
    "stat",
    "file",
    "which",
    "type",
    "tree",
    "realpath",
    "readlink",
    "basename",
    "dirname",
    "grep",
    "egrep",
    "fgrep",
    "find",
    "cd",
    "true",
    "false",
    "test",
    "printf",
    "locale",
    "ps",
    "ss",
    "ip",
}

SAFE_GIT = {"status", "log", "diff", "branch", "show", "remote", "rev-parse"}
SAFE_DOCKER = {"ps", "images", "logs", "inspect", "version"}

DANGEROUS = re.compile(
    r"(?:^|[;\n|&])\s*(sudo|rm|reboot|shutdown|halt|poweroff|mkfs|fdisk|dd|passwd|"
    r"useradd|userdel|visudo|chmod|chown|chgrp|mv|kill|killall|pkill|iptables)\b"
    r"|[|]\s*(sh|bash|zsh|python|perl)\b"
    r"|curl\s+[^\n|;]*\|\s*(sh|bash)"
    r"|wget\s+[^\n|;]*\|\s*(sh|bash)"
    r"|-delete\b|-exec\b",
    re.I,
)


def has_unquoted_redirect(command: str) -> bool:
    quote = ""
    i = 0
    text = command or ""
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == "\\" and quote == '"' and i + 1 < len(text):
                i += 2
                continue
            if ch == quote:
                quote = ""
            i += 1
            continue
        if ch in {"'", '"'}:
            quote = ch
            i += 1
            continue
        if ch == ">":
            return True
        i += 1
    return False


def is_safe_command(command: str) -> bool:
    command = (command or "").strip()
    visible = _strip_heredocs(command)
    if not command or DANGEROUS.search(visible) or has_unquoted_redirect(visible):
        return False
    for part in _split_parts(visible):
        if not _safe_part(part):
            return False
    return True


def _strip_heredocs(command: str) -> str:
    return re.sub(r"<<-?\s*['\"]?(\w+)['\"]?.*?^\s*\1\s*$", "<<HEREDOC", command, flags=re.M | re.S)


def _split_parts(command: str) -> list[str]:
    chunks: list[str] = []
    buf = ""
    i = 0
    while i < len(command):
        pair = command[i : i + 2]
        if pair in {"&&", "||"}:
            if buf.strip():
                chunks.append(buf.strip())
            buf = ""
            i += 2
            continue
        if command[i] in {";", "|", "\n"}:
            if buf.strip():
                chunks.append(buf.strip())
            buf = ""
            i += 1
            continue
        buf += command[i]
        i += 1
    if buf.strip():
        chunks.append(buf.strip())
    return chunks


def _safe_part(part: str) -> bool:
    try:
        tokens = shlex.split(part, posix=True)
    except ValueError:
        return False
    while tokens and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[0]):
        tokens = tokens[1:]
    if not tokens:
        return False
    name = tokens[0].rsplit("/", 1)[-1]
    if name == "git":
        return len(tokens) >= 2 and tokens[1] in SAFE_GIT
    if name == "docker":
        return len(tokens) >= 2 and tokens[1] in SAFE_DOCKER
    return name in SAFE_COMMANDS


LONG_PATTERNS = (
    r"\bdocker\s+build\b",
    r"\bdocker\s+compose\b",
    r"\bdocker-compose\b",
    r"\bdocker\s+pull\b",
    r"\bdocker\s+load\b",
    r"\bapt(-get)?\s+install\b",
    r"\b(yum|dnf)\s+install\b",
    r"\bpip3?\s+install\b",
    r"\b(npm|pnpm|yarn)\s+(install|ci|build)\b",
    r"\bcargo\s+(build|install)\b",
    r"\bgo\s+build\b",
    r"\bmake\b",
    r"\bmvn\b",
    r"\bgradle\b",
    r"\bgit\s+clone\b",
)

MEDIUM_PATTERNS = (
    r"\bgit\s+(pull|fetch|submodule)\b",
    r"\brsync\b",
    r"\bwget\b",
    r"\bcurl\s+-[^\n]*\s+-[oOL]",
)

_LONG_RE = re.compile("|".join(LONG_PATTERNS), re.I)
_MEDIUM_RE = re.compile("|".join(MEDIUM_PATTERNS), re.I)


def command_timeout_sec(command: str) -> int:
    text = command or ""
    if _LONG_RE.search(text):
        return 1200
    if _MEDIUM_RE.search(text):
        return 180
    return 90


def is_long_running(command: str) -> bool:
    return command_timeout_sec(command) >= 180
