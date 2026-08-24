#!/usr/bin/env python3
"""从主服务器触发同步到备机。可在宿主机或 docker compose run 内执行。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.env import load_env
from agent.standby_sync import sync_standby


def main() -> int:
    load_env()
    result = sync_standby(detach=False)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result.get("stdout"):
        print(result["stdout"].strip())
    if result.get("stderr"):
        print(result["stderr"].strip(), file=sys.stderr)
    if result.get("error"):
        print(result["error"], file=sys.stderr)
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
