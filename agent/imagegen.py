from __future__ import annotations

import base64
import os
import re
from typing import Any

import httpx

from agent.memory import image_to_data_url, sniff_mime

SIZE_MAP = {
    "1:1": "2048x2048",
    "square": "2048x2048",
    "16:9": "2560x1440",
    "9:16": "1440x2560",
    "2k": "2K",
    "3k": "3K",
    "4k": "4K",
    "1k": "1K",
}

PRO_HINT = re.compile(r"(精修|海报|印刷|包装|logo|高质量|超写实|商业摄影|封面|品牌)")
UHD_HINT = re.compile(r"(4k|8k|超清|印刷级)", re.I)
BATCH_HINT = re.compile(r"(一组|一套|多张|几张|四格|分镜|组图)")

FALLBACK_CHAIN = {
    "pro": ["pro", "lite", "uhd", "legacy"],
    "lite": ["lite", "uhd", "legacy"],
    "uhd": ["uhd", "lite", "legacy"],
    "legacy": ["legacy", "lite"],
}


def resolve_images_url(base: str) -> str:
    base = base.rstrip("/")
    if base.endswith("/images/generations"):
        return base
    if base.endswith("/chat/completions"):
        base = base[: -len("/chat/completions")]
    if base.endswith("/v1") or base.endswith("/v3"):
        return f"{base}/images/generations"
    return f"{base}/v3/images/generations"


def model_catalog() -> dict[str, str]:
    return {
        "lite": os.getenv("IMAGE_MODEL", "doubao-seedream-5-0-lite-260128").strip(),
        "pro": os.getenv("IMAGE_MODEL_PRO", "doubao-seedream-5-0-pro-260628").strip(),
        "uhd": os.getenv("IMAGE_MODEL_UHD", "doubao-seedream-4-5-251128").strip(),
        "legacy": os.getenv("IMAGE_MODEL_FALLBACK", "doubao-seedream-4-0-250828").strip(),
    }


def route_image_slot(
    prompt: str = "",
    quality: str = "auto",
    size: str = "2K",
    hint: str = "",
) -> str:
    quality = (quality or "auto").strip().lower()
    size_l = (size or "").strip().lower()
    text = f"{hint}\n{prompt}"
    if quality in {"4k", "uhd"} or size_l == "4k":
        return "uhd"
    if quality in {"pro", "high", "hq", "精修"}:
        return "uhd" if size_l == "4k" or UHD_HINT.search(text) else "pro"
    if quality in {"lite", "fast"}:
        return "lite"
    if UHD_HINT.search(text) or size_l == "4k":
        return "uhd"
    if BATCH_HINT.search(text):
        return "uhd"
    if PRO_HINT.search(text):
        return "pro"
    return "lite"


def pick_image_model(quality: str = "auto", prompt: str = "", size: str = "2K") -> str:
    slot = route_image_slot(prompt=prompt, quality=quality, size=size)
    return model_catalog().get(slot) or model_catalog()["lite"]


def normalize_size(size: str, slot: str = "lite") -> str:
    raw = (size or "2K").strip()
    mapped = SIZE_MAP.get(raw.lower(), raw) or "2K"
    if slot == "pro" and mapped in {"3K", "4K"}:
        return "2K"
    if slot == "lite" and mapped == "4K":
        return "3K"
    return mapped


def generate_image(
    prompt: str,
    quality: str = "auto",
    size: str = "2K",
    reference: bytes | None = None,
    reference_mime: str = "",
    hint: str = "",
) -> dict[str, Any]:
    prompt = (prompt or "").strip()
    if not prompt:
        return {"ok": False, "error": "没有画面描述，无法画图。"}
    api_key = os.getenv("LLM_API_KEY", "").strip()
    if not api_key:
        return {"ok": False, "error": "未配置 LLM_API_KEY。"}
    slot = route_image_slot(prompt=prompt, quality=quality, size=size, hint=hint)
    catalog = model_catalog()
    url = resolve_images_url(os.getenv("LLM_BASE_URL", "https://ark.cn-beijing.volces.com/api/v3"))
    last_error = ""
    tried: list[str] = []
    for current in FALLBACK_CHAIN.get(slot, ["lite"]):
        model = catalog.get(current) or ""
        if not model or model in tried:
            continue
        tried.append(model)
        payload: dict[str, Any] = {
            "model": model,
            "prompt": prompt[:800],
            "size": normalize_size(size, current),
            "response_format": "b64_json",
            "watermark": False,
        }
        if reference:
            mime = reference_mime or sniff_mime(reference)
            payload["image"] = image_to_data_url(reference, mime)
        timeout = 180.0 if current == "pro" else 90.0
        print(f"image gen slot={current} model={model} size={payload['size']}")
        try:
            with httpx.Client(timeout=timeout) as http:
                resp = http.post(
                    url,
                    headers={"Authorization": f"Bearer {api_key}"},
                    json=payload,
                )
        except httpx.TimeoutException:
            last_error = f"画图超时（{model}）。"
            continue
        if resp.status_code >= 400:
            detail = (resp.text or "").strip().replace("\n", " ")[:400]
            last_error = f"生图接口 {resp.status_code}，模型 {model}。{detail}"
            if _can_fallback(resp.status_code, detail):
                continue
            return {"ok": False, "error": last_error}
        data = resp.json()
        items = data.get("data") or []
        if not items:
            last_error = f"生图没有返回图片。模型 {model}。"
            continue
        item = items[0] or {}
        raw = _read_image_bytes(item)
        if not raw:
            last_error = "生图结果是空的。"
            continue
        return {
            "ok": True,
            "model": model,
            "slot": current,
            "mime": sniff_mime(raw),
            "data": raw,
            "size": payload["size"],
        }
    return {"ok": False, "error": last_error or "生图失败。"}


def _can_fallback(status: int, detail: str) -> bool:
    text = (detail or "").lower()
    if status in {404, 403}:
        return True
    keys = (
        "notfound",
        "invalidendpoint",
        "does not exist",
        "not exist",
        "unauthorized",
        "not authorized",
        "model not",
    )
    return any(key in text for key in keys)


def _read_image_bytes(item: dict[str, Any]) -> bytes:
    b64 = item.get("b64_json") or ""
    if b64:
        return base64.b64decode(b64)
    url = item.get("url") or ""
    if not url:
        return b""
    with httpx.Client(timeout=30.0) as http:
        got = http.get(url)
        got.raise_for_status()
        return got.content
