from __future__ import annotations

import subprocess
from typing import Any

from agent.ssh import resolve_ssh_timeout, run_ssh


def test_resolve_ssh_timeout_uses_command_policy() -> None:
    assert resolve_ssh_timeout("ls") == 90
    assert resolve_ssh_timeout("git pull") == 180
    assert resolve_ssh_timeout("docker compose up -d") == 1200
    assert resolve_ssh_timeout("ls", timeout=15) == 15


def test_timeout_error_reports_actual_wait(monkeypatch: Any) -> None:
    seen: dict[str, Any] = {}

    def fake_run(*_args: Any, **kwargs: Any) -> None:
        seen["timeout"] = kwargs.get("timeout")
        raise subprocess.TimeoutExpired(cmd="ssh", timeout=kwargs.get("timeout") or 0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    result = run_ssh(
        "docker compose build",
        conn={
            "host": "example.invalid",
            "user": "root",
            "key_path": "/tmp/fake-key",
            "password": "",
            "port": "22",
        },
    )
    assert seen["timeout"] == 1200
    assert result["ok"] is False
    assert result["error"] == "SSH 超时（1200s）"


def test_explicit_timeout_is_kept(monkeypatch: Any) -> None:
    seen: dict[str, Any] = {}

    def fake_run(*_args: Any, **kwargs: Any) -> None:
        seen["timeout"] = kwargs.get("timeout")
        raise subprocess.TimeoutExpired(cmd="ssh", timeout=kwargs.get("timeout") or 0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    result = run_ssh(
        "ls",
        conn={
            "host": "example.invalid",
            "user": "root",
            "password": "x",
            "port": "22",
        },
        timeout=15,
    )
    assert seen["timeout"] == 15
    assert result["error"] == "SSH 超时（15s）"
