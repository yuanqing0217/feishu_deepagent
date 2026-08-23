from __future__ import annotations

from io import BytesIO
from typing import Any


def decode_qr(data: bytes) -> dict[str, Any]:
    if not data:
        return {"ok": False, "error": "没有图片。"}
    try:
        from PIL import Image
        from pyzbar.pyzbar import decode
    except ImportError:
        return {
            "ok": False,
            "error": "容器里还没装解码库。请重新构建镜像后再试。",
        }
    try:
        image = Image.open(BytesIO(data))
    except Exception as exc:
        return {"ok": False, "error": f"打不开这张图：{exc}"}

    payloads: list[str] = []
    seen: set[str] = set()
    for variant in _variants(image):
        try:
            found = decode(variant)
        except Exception:
            continue
        for item in found:
            text = (item.data or b"").decode("utf-8", errors="replace").strip()
            if text and text not in seen:
                seen.add(text)
                payloads.append(text)
        if payloads:
            break
    if not payloads:
        return {
            "ok": False,
            "error": "没有解出二维码内容。图可能被裁切、反光，或不是标准二维码。",
        }
    return {"ok": True, "payloads": payloads, "text": payloads[0]}


def decode_images(images: list[dict[str, Any]]) -> dict[str, Any]:
    last_error = "会话里没有照片。"
    for item in reversed(images or []):
        raw = item.get("data")
        if not raw:
            continue
        result = decode_qr(raw)
        if result.get("ok"):
            return result
        last_error = str(result.get("error") or last_error)
    return {"ok": False, "error": last_error}


def _variants(image):
    base = image.convert("RGB") if image.mode not in {"RGB", "L"} else image
    yield base
    if base.mode != "L":
        yield base.convert("L")
    width, height = base.size
    if max(width, height) < 800:
        scale = 800 / max(width, height)
        yield base.resize((max(1, int(width * scale)), max(1, int(height * scale))))
