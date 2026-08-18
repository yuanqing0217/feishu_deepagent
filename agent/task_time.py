from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

TZ_FALLBACK = timezone(timedelta(hours=8))
WEEKDAYS = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
CN_NUM = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
}
WEEKDAY_INDEX = {
    "一": 0,
    "二": 1,
    "三": 2,
    "四": 3,
    "五": 4,
    "六": 5,
    "日": 6,
    "天": 6,
}
PERIOD_HOUR = {
    "清晨": 8,
    "早上": 9,
    "上午": 9,
    "中午": 12,
    "下午": 13,
    "午后": 13,
    "傍晚": 18,
    "晚上": 19,
    "今晚": 19,
}


def now_beijing() -> datetime:
    try:
        return datetime.now(ZoneInfo("Asia/Shanghai"))
    except (ZoneInfoNotFoundError, Exception):
        return datetime.now(TZ_FALLBACK)


def parse_due(text: str, now: datetime | None = None) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    now = now or now_beijing()
    if now.tzinfo is None:
        now = now.replace(tzinfo=TZ_FALLBACK)

    if re.fullmatch(r"\d{13}", raw):
        return _pack(datetime.fromtimestamp(int(raw) / 1000, tz=now.tzinfo), False)
    if re.fullmatch(r"\d{10}", raw):
        return _pack(datetime.fromtimestamp(int(raw), tz=now.tzinfo), False)

    iso = _parse_iso(raw, now)
    if iso:
        return iso

    day = _parse_day(raw, now)
    clock = _parse_clock(raw)
    period = _parse_period(raw)
    all_day = bool(re.search(r"全天|整天", raw))
    if clock is None and day is None and period is None and not all_day:
        return None

    if clock:
        hour, minute = clock
        if re.search(r"(下午|午后)", raw) and hour < 12:
            hour += 12
        elif re.search(r"(晚上|傍晚|今晚)", raw) and hour < 12:
            hour += 12
        elif re.search(r"中午", raw) and hour < 3:
            hour = 12
        elif re.search(r"(上午|早上|清晨)", raw) and hour == 12:
            hour = 0
        all_day = False
    elif all_day:
        hour, minute = 23, 59
    elif period is not None:
        hour, minute = period, 0
        all_day = False
    else:
        hour, minute = 9, 0
        all_day = False

    base = day or now
    due = base.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if not all_day and due <= now - timedelta(minutes=2):
        due += timedelta(days=1)
    return _pack(due, all_day)


def parse_remind_minutes(text: str, parsed: dict[str, Any] | None) -> int | None:
    if not parsed:
        return None
    raw = text or ""
    half = re.search(r"提前(半小时|三十分钟|30\s*分钟)", raw)
    if half:
        return 30
    hour = re.search(r"提前\s*(\d+|[一二两三四五六七八九十]+)\s*小时", raw)
    if hour:
        n = _cn_or_int(hour.group(1))
        return (n or 1) * 60
    minute = re.search(r"提前\s*(\d+|[一二两三四五六七八九十]+)\s*分钟", raw)
    if minute:
        return _cn_or_int(minute.group(1)) or 0
    if parsed.get("is_all_day"):
        due = parsed["datetime"]
        nine = due.replace(hour=9, minute=0, second=0, microsecond=0)
        return max(int((due - nine).total_seconds() // 60), 0)
    return 0


def clean_summary(summary: str) -> str:
    text = (summary or "").strip()
    text = re.sub(
        r"^(请|帮我|给我)?(创建|新建|建一个|添加|加一个)?(一个)?(待办|任务)[:：,\s]*",
        "",
        text,
    )
    text = re.sub(r"提醒我(在|于)?", "", text)
    for pat in (
        r"睡醒后|起床后",
        r"提前(半小时|三十分钟|\d+\s*分钟|\d+\s*小时)",
        r"今[天儿]?|明[天儿]?|后[天儿]?|今晚|明早",
        r"下?(星期|周)[一二三四五六日天]",
        r"上午|中午|下午|傍晚|晚上|早上|清晨|凌晨|全天|整天",
        r"(\d{1,2}|[零〇一二两三四五六七八九十]+)点(半|(\d{1,2})分?)?",
        r"(?<!\d)\d{1,2}[:：]\d{2}(?!\d)",
        r"\d{4}-\d{1,2}-\d{1,2}([ T]\d{1,2}:\d{2}(:\d{2})?)?",
    ):
        text = re.sub(pat, " ", text)
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"^[的是:：，,]+", "", text)
    return text.strip(" ，,。.:：") or (summary or "").strip()


def format_due(parsed: dict[str, Any]) -> str:
    dt = parsed["datetime"]
    if parsed.get("is_all_day"):
        return f"{dt.year}年{dt.month}月{dt.day}日 {WEEKDAYS[dt.weekday()]}（全天）"
    return f"{dt.year}年{dt.month}月{dt.day}日 {WEEKDAYS[dt.weekday()]} {dt:%H:%M}"


def _pack(due: datetime, all_day: bool) -> dict[str, Any]:
    return {
        "datetime": due,
        "timestamp_ms": int(due.timestamp() * 1000),
        "is_all_day": all_day,
        "display": format_due({"datetime": due, "is_all_day": all_day}),
    }


def _parse_iso(raw: str, now: datetime) -> dict[str, Any] | None:
    found = re.search(
        r"(\d{4}-\d{1,2}-\d{1,2})(?:[ T](\d{1,2}:\d{2})(?::(\d{2}))?)?",
        raw,
    )
    if not found:
        return None
    date_s, time_s, sec_s = found.group(1), found.group(2), found.group(3)
    if time_s:
        fmt = "%Y-%m-%d %H:%M:%S" if sec_s else "%Y-%m-%d %H:%M"
        stamp = f"{date_s} {time_s}" + (f":{sec_s}" if sec_s else "")
        dt = datetime.strptime(stamp, fmt).replace(tzinfo=now.tzinfo)
        return _pack(dt, False)
    dt = datetime.strptime(date_s, "%Y-%m-%d").replace(tzinfo=now.tzinfo, hour=9, minute=0)
    if re.search(r"全天|整天", raw):
        return _pack(dt.replace(hour=23, minute=59), True)
    return _pack(dt, False)


def _parse_day(raw: str, now: datetime) -> datetime | None:
    if re.search(r"后天", raw):
        return now + timedelta(days=2)
    if re.search(r"明天|明早", raw):
        return now + timedelta(days=1)
    if re.search(r"今天|今晚|今儿", raw):
        return now
    week = re.search(r"(下)?(星期|周)([一二三四五六日天])", raw)
    if week:
        target = WEEKDAY_INDEX[week.group(3)]
        if week.group(1):
            return now + timedelta(days=7 - now.weekday() + target)
        delta = (target - now.weekday()) % 7
        if delta == 0:
            clock = _parse_clock(raw)
            hour = clock[0] if clock else 9
            minute = clock[1] if clock else 0
            if re.search(r"(下午|晚上|傍晚)", raw) and hour < 12:
                hour += 12
            if now.replace(hour=hour, minute=minute, second=0, microsecond=0) <= now:
                delta = 7
        return now + timedelta(days=delta)
    if re.search(r"下周", raw):
        return now + timedelta(days=7)
    return None


def _parse_period(raw: str) -> int | None:
    for word, hour in PERIOD_HOUR.items():
        if word in raw:
            return hour
    return None


def _parse_clock(raw: str) -> tuple[int, int] | None:
    hm = re.search(r"(?<!\d)(\d{1,2})[:：](\d{2})(?!\d)", raw)
    if hm:
        hour, minute = int(hm.group(1)), int(hm.group(2))
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return hour, minute
    point = re.search(
        r"(上午|中午|下午|傍晚|晚上|早上|清晨|凌晨)?"
        r"\s*(\d{1,2}|[零〇一二两三四五六七八九十]+)点(半|(\d{1,2})分?)?",
        raw,
    )
    if not point:
        return None
    hour = _cn_or_int(point.group(2))
    if hour is None or hour > 24:
        return None
    minute = 30 if point.group(3) == "半" else int(point.group(4) or 0)
    if hour == 24:
        hour = 0
    return hour, minute


def _cn_or_int(text: str) -> int | None:
    if text.isdigit():
        return int(text)
    if text in CN_NUM:
        return CN_NUM[text]
    if text == "十":
        return 10
    if text.startswith("十"):
        return 10 + CN_NUM.get(text[1:], 0)
    if "十" in text:
        left, right = text.split("十", 1)
        return CN_NUM.get(left, 1) * 10 + (CN_NUM.get(right, 0) if right else 0)
    return None
