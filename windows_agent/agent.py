"""Windows 出站截屏 Agent：主动连 bot 公网，领取任务并回传 PNG。"""

from __future__ import annotations

import argparse
import os
import socket
import sys
import time
from pathlib import Path

try:
    import httpx
except ImportError:
    print("请先安装依赖: pip install -r requirements.txt", file=sys.stderr)
    sys.exit(1)


def _load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    text = path.read_text(encoding="utf-8-sig")
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip().lstrip("\ufeff")
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


def capture_png(monitor: int | None = None) -> bytes:
    try:
        import mss
        from mss.tools import to_png
    except ImportError as exc:
        raise RuntimeError("缺少 mss，请 pip install mss") from exc

    with mss.mss() as sct:
        monitors = sct.monitors
        # monitors[0] = 虚拟全屏；1..n 为物理屏
        if monitor is None:
            idx = int(os.getenv("MONITOR", "1") or 1)
        else:
            idx = int(monitor) + 1 if monitor >= 0 else 1
        if idx < 1 or idx >= len(monitors):
            idx = 1 if len(monitors) > 1 else 0
        shot = sct.grab(monitors[idx])
        return to_png(shot.rgb, shot.size)


def main() -> int:
    root = Path(__file__).resolve().parent
    _load_dotenv(root / ".env")
    _load_dotenv(root / ".env.local")

    parser = argparse.ArgumentParser(description="Windows 出站截屏 Agent")
    parser.add_argument(
        "--base-url",
        default=os.getenv("BOT_BASE_URL", "").strip(),
        help="bot 公网地址，如 http://x.x.x.x:27979",
    )
    parser.add_argument(
        "--token",
        default=os.getenv("WIN_AGENT_TOKEN", "").strip(),
        help="与服务器 .env 中 WIN_AGENT_TOKEN 一致",
    )
    parser.add_argument("--name", default=os.getenv("AGENT_NAME", socket.gethostname()))
    parser.add_argument("--wait", type=float, default=float(os.getenv("POLL_WAIT_SEC", "25")))
    args = parser.parse_args()

    base = (args.base_url or "").rstrip("/")
    token = args.token
    if not base or not token:
        print(
            "请设置 BOT_BASE_URL 与 WIN_AGENT_TOKEN（环境变量、.env 或命令行参数）",
            file=sys.stderr,
        )
        return 1

    headers = {"Authorization": f"Bearer {token}"}
    print(f"windows_agent starting name={args.name} base={base}")

    with httpx.Client(timeout=httpx.Timeout(60.0, connect=15.0)) as http:
        try:
            reg = http.post(
                f"{base}/agent/win/register",
                headers=headers,
                json={"name": args.name, "hostname": socket.gethostname()},
            )
            print(f"register: {reg.status_code} {reg.text[:200]}")
            if reg.status_code == 401:
                print("token 错误", file=sys.stderr)
                return 1
        except Exception as exc:
            print(f"register failed: {exc}", file=sys.stderr)
            print("请确认能访问 bot 公网地址，且安全组放行 health 端口", file=sys.stderr)

        while True:
            try:
                resp = http.get(
                    f"{base}/agent/win/jobs",
                    headers=headers,
                    params={"wait": args.wait},
                )
            except Exception as exc:
                print(f"poll error: {exc}")
                time.sleep(5)
                continue

            if resp.status_code == 204:
                continue
            if resp.status_code == 401:
                print("unauthorized, check WIN_AGENT_TOKEN", file=sys.stderr)
                time.sleep(10)
                continue
            if resp.status_code >= 400:
                print(f"poll {resp.status_code}: {resp.text[:300]}")
                time.sleep(3)
                continue

            try:
                job = resp.json()
            except Exception:
                print("invalid job json")
                continue

            job_id = str(job.get("job_id") or "")
            if not job_id:
                continue
            mon = job.get("monitor")
            print(f"job {job_id} capture monitor={mon}")
            try:
                png = capture_png(int(mon) if mon is not None else None)
                put = http.post(
                    f"{base}/agent/win/jobs/{job_id}/result",
                    headers={
                        **headers,
                        "Content-Type": "image/png",
                    },
                    content=png,
                )
                print(f"result {put.status_code} bytes={len(png)} body={put.text[:200]}")
            except Exception as exc:
                print(f"capture/upload failed: {exc}")
                try:
                    http.post(
                        f"{base}/agent/win/jobs/{job_id}/result",
                        headers={
                            **headers,
                            "Content-Type": "application/json",
                            "X-Win-Agent-Error": str(exc)[:500],
                        },
                        json={"error": str(exc)},
                    )
                except Exception:
                    pass
                time.sleep(1)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("bye")
        raise SystemExit(0)
