from __future__ import annotations

import copy
import os
import threading
import time
from datetime import datetime
from typing import Any

import httpx

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
CACHE_TTL_SEC = 600
WEEKDAYS = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
_SUFFIXES = ("特别行政区", "自治区", "自治州", "地区", "新区", "市", "区", "县", "省")
_RAIN_CODES = {51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99}
_SNOW_CODES = {71, 73, 75, 77, 85, 86}
_WIND = ["北风", "东北风", "东风", "东南风", "南风", "西南风", "西风", "西北风"]
_PLACE_CODES = {"PPLC", "PPLA", "PPLA2", "PPLA3", "PPLA4", "PPL", "PPLX", "STLMT"}
_MAJOR_CODES = {"PPLC", "PPLA", "PPLA2"}
# 地理编码对国外中文名经常只返回国内同名小地方，这些名字改查英文。
_FOREIGN = {
    "东京": "Tokyo",
    "大阪": "Osaka",
    "京都": "Kyoto",
    "名古屋": "Nagoya",
    "札幌": "Sapporo",
    "首尔": "Seoul",
    "釜山": "Busan",
    "纽约": "New York",
    "伦敦": "London",
    "巴黎": "Paris",
    "柏林": "Berlin",
    "罗马": "Rome",
    "莫斯科": "Moscow",
    "新加坡": "Singapore",
    "曼谷": "Bangkok",
    "吉隆坡": "Kuala Lumpur",
    "悉尼": "Sydney",
    "墨尔本": "Melbourne",
    "洛杉矶": "Los Angeles",
    "旧金山": "San Francisco",
    "西雅图": "Seattle",
    "温哥华": "Vancouver",
    "多伦多": "Toronto",
    "迪拜": "Dubai",
    "台北": "Taipei",
    "香港": "Hong Kong",
    "澳门": "Macau",
}
# 地理编码没有的区县，用所在城市的预报，地点名仍写区县。
_DISTRICTS = {
    "朝阳区": ("北京", "朝阳区"),
    "北京朝阳": ("北京", "朝阳区"),
    "浦东": ("上海", "浦东新区"),
    "浦东新区": ("上海", "浦东新区"),
    "上海浦东": ("上海", "浦东新区"),
}
# 裸地名同时对应一个区和一个地级市，先让用户选。
_BARE_CHOICES = {
    "朝阳": [
        {"name": "朝阳区", "admin": "北京市", "country": "中国", "query": "北京朝阳"},
        {"name": "朝阳市", "admin": "辽宁省", "country": "中国", "query": "朝阳市"},
    ],
}
_WEATHER_TEXT = {
    0: "晴",
    1: "大部晴朗",
    2: "多云",
    3: "阴",
    45: "雾",
    48: "雾凇",
    51: "小毛毛雨",
    53: "毛毛雨",
    55: "浓毛毛雨",
    56: "冻毛毛雨",
    57: "强冻毛毛雨",
    61: "小雨",
    63: "中雨",
    65: "大雨",
    66: "冻雨",
    67: "强冻雨",
    71: "小雪",
    73: "中雪",
    75: "大雪",
    77: "雪粒",
    80: "小阵雨",
    81: "阵雨",
    82: "强阵雨",
    85: "小阵雪",
    86: "大阵雪",
    95: "雷暴",
    96: "雷暴伴小冰雹",
    99: "雷暴伴大冰雹",
}

_lock = threading.Lock()
_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def default_city() -> str:
    return os.environ.get("WEATHER_DEFAULT_CITY", "").strip()


def query_weather(city: str, days: Any = 3, hourly: Any = False) -> dict[str, Any]:
    place_query = _clean_city(city)
    if not place_query:
        return _need_city()
    span = _days(days)
    want_hourly = _as_bool(hourly)
    key = f"{place_query}|{span}|{int(want_hourly)}"
    cached = _cache_get(key)
    if cached is not None:
        return cached
    print(f"weather city={place_query} days={span} hourly={want_hourly}")
    try:
        with httpx.Client(timeout=httpx.Timeout(12.0, connect=8.0)) as http:
            found = _resolve_place(http, place_query)
            if not found.get("ok"):
                if found.get("ambiguous"):
                    _cache_put(key, found)
                return found
            payload = _forecast(http, found["place"], span, want_hourly)
    except httpx.TimeoutException:
        return {"ok": False, "error": "天气服务暂时不可用（请求超时）。"}
    except httpx.HTTPError:
        return {"ok": False, "error": "天气服务暂时不可用。"}
    if payload.get("ok"):
        _cache_put(key, payload)
    return payload


def _need_city() -> dict[str, Any]:
    fallback = default_city()
    result: dict[str, Any] = {
        "ok": False,
        "need_city": True,
        "error": "用户没说城市。请追问要查哪里，不要猜测。",
    }
    if fallback:
        result["default_city"] = fallback
        result["error"] = f"用户没说城市。请追问；对方确认本地或同意后，再用 {fallback} 查询。"
    return result


def _resolve_place(http: httpx.Client, city: str) -> dict[str, Any]:
    key = _norm(city)
    if key in _BARE_CHOICES:
        return _ambiguous(copy.deepcopy(_BARE_CHOICES[key]))
    district = _DISTRICTS.get(key)
    if district:
        return _from_district(http, district[0], district[1])
    qualified = _match_qualified(http, key)
    if qualified is not None:
        return qualified
    results = _gather(http, key)
    if results:
        return _pick_place(key, results)
    split = _split_admin_name(http, key)
    if split is not None:
        return split
    return _missing(city)


def _from_district(http: httpx.Client, parent: str, label: str) -> dict[str, Any]:
    results = _gather(http, parent)
    if not results:
        return _missing(label)
    picked = _pick_place(parent, results)
    if picked.get("ok") and picked.get("place"):
        picked["place"]["name"] = label
    return picked


def _match_qualified(http: httpx.Client, key: str) -> dict[str, Any] | None:
    for bare, choices in _BARE_CHOICES.items():
        if not key.endswith(bare) or len(key) == len(bare):
            continue
        prefix = key[: -len(bare)]
        matched = [
            choice
            for choice in choices
            if prefix and (prefix in choice["admin"] or prefix in choice["name"] or prefix in choice["query"])
        ]
        if len(matched) == 1:
            return _resolve_place(http, matched[0]["query"])
        if len(matched) > 1:
            return _ambiguous(matched)
    return None


def _split_admin_name(http: httpx.Client, key: str) -> dict[str, Any] | None:
    if len(key) < 4:
        return None
    for size in (3, 2):
        if len(key) <= size:
            continue
        head, tail = key[:-size], key[-size:]
        if len(head) < 2:
            continue
        results = [item for item in _gather(http, tail) if _admin_hit(head, item)]
        if not results:
            continue
        return _pick_place(tail, results)
    return None


def _gather(http: httpx.Client, city: str) -> list[dict[str, Any]]:
    results = _geocode(http, city)
    alias = _FOREIGN.get(city)
    if alias:
        aliased: list[dict[str, Any]] = []
        for item in _geocode(http, alias):
            copied = dict(item)
            copied["_alias"] = True
            aliased.append(copied)
        return _merge(results, aliased)
    if _needs_city_suffix(city, results):
        return _merge(results, _geocode(http, f"{city}市"))
    return results


def _needs_city_suffix(city: str, results: list[dict[str, Any]]) -> bool:
    if city in _FOREIGN or city.endswith(("市", "区", "县")) or len(city) < 2:
        return False
    if not any("\u4e00" <= char <= "\u9fff" for char in city):
        return False
    return not any(_is_major(item) for item in results)


def _geocode(http: httpx.Client, city: str) -> list[dict[str, Any]]:
    for language in ("zh", "en"):
        resp = http.get(
            GEOCODE_URL,
            params={"name": city, "count": 10, "language": language, "format": "json"},
        )
        resp.raise_for_status()
        results = (resp.json() or {}).get("results") or []
        if results:
            return [item for item in results if isinstance(item, dict)]
    return []


def _pick_place(query: str, results: list[dict[str, Any]]) -> dict[str, Any]:
    places = [item for item in results if str(item.get("feature_code") or "") in _PLACE_CODES]
    pool = places or list(results)
    scored = [(score, item) for item in pool if (score := _score(query, item)) > 0]
    if not scored:
        scored = [(1, item) for item in pool]
    admin_hits = [(score, item) for score, item in scored if _admin_hit(query, item)]
    if admin_hits:
        scored = admin_hits
    best = max(score for score, _ in scored)
    chosen = _dedupe([item for score, item in scored if score == best])
    if not chosen:
        return _missing(query)
    if len(chosen) == 1:
        return {"ok": True, "place": _place(chosen[0], query)}
    dominant = _dominant(chosen)
    if dominant is not None:
        return {"ok": True, "place": _place(dominant, query)}
    majors = [item for item in chosen if _is_major(item)]
    if len(majors) == 1:
        return {"ok": True, "place": _place(majors[0], query)}
    options = majors or chosen
    options.sort(key=_population, reverse=True)
    return _ambiguous([_candidate(item) for item in options[:5]])


def _dominant(items: list[dict[str, Any]]) -> dict[str, Any] | None:
    ranked = sorted(items, key=_population, reverse=True)
    top = _population(ranked[0])
    second = _population(ranked[1]) if len(ranked) > 1 else 0
    if top >= 1_000_000 and (second == 0 or top >= second * 20):
        return ranked[0]
    return None


def _is_major(item: dict[str, Any]) -> bool:
    if str(item.get("feature_code") or "") in _MAJOR_CODES:
        return True
    return _population(item) >= 100_000


def _population(item: dict[str, Any]) -> int:
    try:
        return int(item.get("population") or 0)
    except (TypeError, ValueError):
        return 0


def _merge(left: list[dict[str, Any]], right: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged = list(left)
    for item in right:
        lat = _float(item.get("latitude"))
        lon = _float(item.get("longitude"))
        if lat is None or lon is None:
            continue
        if any(
            abs(lat - (_float(old.get("latitude")) or 999)) < 0.2
            and abs((lon or 0) - (_float(old.get("longitude")) or 999)) < 0.2
            for old in merged
        ):
            continue
        merged.append(item)
    return merged


def _missing(city: str) -> dict[str, Any]:
    return {"ok": False, "error": f"没找到「{city}」。换个城市或区县名再试。"}


def _ambiguous(candidates: list[dict[str, str]]) -> dict[str, Any]:
    return {
        "ok": False,
        "ambiguous": True,
        "error": "有多个同名地点，请让用户选一个。选定后用候选里的 query 再查。",
        "candidates": candidates,
    }


def _forecast(
    http: httpx.Client,
    place: dict[str, Any],
    days: int,
    want_hourly: bool,
) -> dict[str, Any]:
    params: dict[str, Any] = {
        "latitude": place["latitude"],
        "longitude": place["longitude"],
        "current": ",".join(
            [
                "temperature_2m",
                "relative_humidity_2m",
                "apparent_temperature",
                "weather_code",
                "wind_speed_10m",
                "wind_direction_10m",
                "precipitation",
            ]
        ),
        "daily": ",".join(
            [
                "weather_code",
                "temperature_2m_max",
                "temperature_2m_min",
                "precipitation_probability_max",
                "precipitation_sum",
                "sunrise",
                "sunset",
                "uv_index_max",
            ]
        ),
        "timezone": "auto",
        "forecast_days": days,
        "wind_speed_unit": "kmh",
        "precipitation_unit": "mm",
    }
    if want_hourly:
        params["hourly"] = "temperature_2m,precipitation_probability,weather_code"
    resp = http.get(FORECAST_URL, params=params)
    resp.raise_for_status()
    data = resp.json()
    if not isinstance(data, dict):
        return {"ok": False, "error": "天气服务暂时不可用。"}
    current = _current(data.get("current") or {})
    daily = _daily(data.get("daily") or {})
    if not current and not daily:
        return {"ok": False, "error": "天气服务没有返回可用数据。"}
    result: dict[str, Any] = {
        "ok": True,
        "source": "Open-Meteo",
        "cached": False,
        "place": place,
        "current": current,
        "daily": daily,
        "advice": _advice(current, daily),
    }
    if want_hourly:
        result["hourly"] = _hourly(data.get("hourly") or {}, daily)
    return result


def _current(raw: dict[str, Any]) -> dict[str, Any]:
    if not raw:
        return {}
    code = _code(raw.get("weather_code"))
    return {
        "time": raw.get("time") or "",
        "temperature_c": _num(raw.get("temperature_2m")),
        "feels_like_c": _num(raw.get("apparent_temperature")),
        "humidity_pct": _int(raw.get("relative_humidity_2m")),
        "wind_kmh": _num(raw.get("wind_speed_10m")),
        "wind_direction": _wind_direction(raw.get("wind_direction_10m")),
        "precipitation_mm": _num(raw.get("precipitation")),
        "text": _weather_text(code),
        "code": code,
    }


def _daily(raw: dict[str, Any]) -> list[dict[str, Any]]:
    dates = raw.get("time") or []
    rows: list[dict[str, Any]] = []
    for index, date in enumerate(dates):
        code = _code(_at(raw.get("weather_code"), index))
        day = str(date)[:10]
        rows.append(
            {
                "date": day,
                "weekday": _weekday(day),
                "text": _weather_text(code),
                "code": code,
                "temp_min_c": _num(_at(raw.get("temperature_2m_min"), index)),
                "temp_max_c": _num(_at(raw.get("temperature_2m_max"), index)),
                "precip_probability_pct": _int(_at(raw.get("precipitation_probability_max"), index)),
                "precip_mm": _num(_at(raw.get("precipitation_sum"), index)),
                "sunrise": _clock(_at(raw.get("sunrise"), index)),
                "sunset": _clock(_at(raw.get("sunset"), index)),
                "uv_index": _num(_at(raw.get("uv_index_max"), index)),
            }
        )
    return rows


def _hourly(raw: dict[str, Any], daily: list[dict[str, Any]]) -> list[dict[str, Any]]:
    dates = {row["date"] for row in daily[:2]}
    times = raw.get("time") or []
    rows: list[dict[str, Any]] = []
    for index, stamp in enumerate(times):
        text = str(stamp)
        day, _, clock = text.partition("T")
        if dates and day not in dates:
            continue
        hour = _hour(clock)
        if hour is None or hour < 7 or hour > 21:
            continue
        code = _code(_at(raw.get("weather_code"), index))
        rows.append(
            {
                "time": f"{day[5:]} {clock[:5]}".strip(),
                "temperature_c": _num(_at(raw.get("temperature_2m"), index)),
                "precip_probability_pct": _int(_at(raw.get("precipitation_probability"), index)),
                "text": _weather_text(code),
            }
        )
        if len(rows) >= 30:
            break
    return rows


def _advice(current: dict[str, Any], daily: list[dict[str, Any]]) -> str:
    today = daily[0] if daily else {}
    code = today.get("code")
    if code is None:
        code = current.get("code")
    kind = _kind(code if isinstance(code, int) else -1)
    parts: list[str] = []
    pop = today.get("precip_probability_pct") or 0
    if kind == "snow":
        parts.append("有雪，注意防滑保暖")
    elif kind == "rain" or pop >= 50:
        parts.append("可能下雨，出门带伞")
    tmin = today.get("temp_min_c")
    tmax = today.get("temp_max_c")
    if isinstance(tmin, (int, float)) and tmin <= 0:
        parts.append("最低到零下，穿厚外套")
    elif isinstance(tmax, (int, float)) and tmax >= 30:
        parts.append("白天炎热，短袖并注意防晒")
    elif isinstance(tmax, (int, float)) and tmax >= 24:
        parts.append("适合短袖")
    elif isinstance(tmin, (int, float)) and tmin < 8:
        parts.append("早晚偏凉，加件外套")
    elif isinstance(tmax, (int, float)) and tmax < 18:
        parts.append("穿长袖")
    uv = today.get("uv_index")
    if isinstance(uv, (int, float)) and uv >= 7 and kind == "dry":
        parts.append("紫外线强")
    later_wet = any(
        (row.get("precip_probability_pct") or 0) >= 60 or _kind(row.get("code") or -1) in {"rain", "snow"}
        for row in daily[1:]
    )
    if later_wet and not any("伞" in part or "雪" in part for part in parts):
        parts.append("后面几天可能有降水")
    if not parts:
        return "天气平稳，按体感增减衣物。"
    return "；".join(parts[:3]) + "。"


def _score(query: str, item: dict[str, Any]) -> int:
    if item.get("_alias") and _is_major(item):
        return 100
    raw = _norm(query)
    name = _norm(str(item.get("name") or ""))
    name_core = _core(name)
    if not raw or not name_core:
        return 0
    query_core = _core(raw)
    if name == raw or name_core in {raw, query_core}:
        return 100
    admin_cores = _admin_cores(item)
    admin_in = any(admin and admin in raw for admin in admin_cores)
    if name_core in raw and raw.endswith(name_core) and admin_in:
        return 96
    if name_core in raw and admin_in:
        return 90
    if name_core in raw or raw in name:
        return 80
    blob = "".join(admin_cores) + name
    if query_core and query_core in blob:
        return 60
    return 0


def _admin_hit(query: str, item: dict[str, Any]) -> bool:
    raw = _norm(query)
    for admin in _admin_cores(item):
        if admin and admin in raw:
            return True
    country = _norm(str(item.get("country") or ""))
    return bool(country and country in raw and country not in {"中国", "中华人民共和国"})


def _admin_cores(item: dict[str, Any]) -> list[str]:
    cores = [_core(str(item.get("admin1") or "")), _core(str(item.get("admin2") or ""))]
    return [core for core in cores if core]


def _dedupe(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ordered = sorted(items, key=_population, reverse=True)
    kept: list[dict[str, Any]] = []
    for item in ordered:
        lat = _float(item.get("latitude"))
        lon = _float(item.get("longitude"))
        if lat is None or lon is None:
            continue
        if any(
            abs(lat - (_float(old.get("latitude")) or 0)) < 0.25
            and abs(lon - (_float(old.get("longitude")) or 0)) < 0.25
            for old in kept
        ):
            continue
        kept.append(item)
    return kept


def _place(item: dict[str, Any], query: str = "") -> dict[str, Any]:
    name = str(item.get("name") or "")
    if query and not _same_place_name(query, name):
        name = query
    return {
        "name": name,
        "admin": _admin_label(item),
        "country": item.get("country") or "",
        "latitude": round(float(item["latitude"]), 4),
        "longitude": round(float(item["longitude"]), 4),
        "timezone": item.get("timezone") or "",
    }


def _candidate(item: dict[str, Any]) -> dict[str, str]:
    name = str(item.get("name") or "")
    admin1 = str(item.get("admin1") or "")
    suggest = name
    if admin1 and _core(admin1) not in name:
        suggest = f"{admin1}{name}"
    return {
        "name": name,
        "admin": _admin_label(item),
        "country": str(item.get("country") or ""),
        "query": suggest,
    }


def _admin_label(item: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in ("admin1", "admin2"):
        value = str(item.get(key) or "").strip()
        if not value:
            continue
        if any(value == old or _core(value) == _core(old) for old in parts):
            continue
        parts.append(value)
    return " ".join(parts)


def _same_place_name(query: str, name: str) -> bool:
    left = _core(query)
    right = _core(name)
    if not left or not right:
        return False
    return left in right or right in left or left in _norm(name) or right in _norm(query)


def _clean_city(city: str) -> str:
    text = _norm(city)
    for suffix in ("的天气怎么样", "天气怎么样", "的天气", "天气", "气温", "温度"):
        if text.endswith(suffix) and len(text) > len(suffix):
            return text[: -len(suffix)]
    return text


def _norm(value: str) -> str:
    return "".join(str(value or "").split()).replace("·", "")


def _core(name: str) -> str:
    text = _norm(name)
    for suffix in _SUFFIXES:
        if text.endswith(suffix) and len(text) - len(suffix) >= 2:
            return text[: -len(suffix)]
    return text


def _days(value: Any) -> int:
    try:
        days = int(value)
    except (TypeError, ValueError):
        days = 3
    return min(7, max(1, days))


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "y", "是"}
    return False


def _code(value: Any) -> int | None:
    number = _int(value)
    return number


def _weather_text(code: int | None) -> str:
    if code is None:
        return "未知"
    return _WEATHER_TEXT.get(code, f"天气代码{code}")


def _kind(code: int) -> str:
    if code in _SNOW_CODES:
        return "snow"
    if code in _RAIN_CODES:
        return "rain"
    return "dry"


def _wind_direction(value: Any) -> str:
    degrees = _float(value)
    if degrees is None:
        return ""
    index = int((degrees + 22.5) // 45) % 8
    return _WIND[index]


def _weekday(day: str) -> str:
    try:
        parsed = datetime.strptime(day, "%Y-%m-%d")
    except ValueError:
        return ""
    return WEEKDAYS[parsed.weekday()]


def _clock(value: Any) -> str:
    text = str(value or "")
    if "T" in text:
        return text.split("T", 1)[1][:5]
    return text[:5]


def _hour(clock: str) -> int | None:
    if len(clock) < 2 or not clock[:2].isdigit():
        return None
    return int(clock[:2])


def _at(values: Any, index: int) -> Any:
    if not isinstance(values, list) or index >= len(values):
        return None
    return values[index]


def _num(value: Any) -> float | None:
    number = _float(value)
    if number is None:
        return None
    return round(number, 1)


def _int(value: Any) -> int | None:
    number = _float(value)
    if number is None:
        return None
    return int(round(number))


def _float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _cache_get(key: str) -> dict[str, Any] | None:
    now = time.monotonic()
    with _lock:
        item = _cache.get(key)
        if item is None:
            return None
        expires, payload = item
        if expires <= now:
            _cache.pop(key, None)
            return None
        data = copy.deepcopy(payload)
    data["cached"] = True
    return data


def _cache_put(key: str, payload: dict[str, Any]) -> None:
    with _lock:
        _cache[key] = (time.monotonic() + CACHE_TTL_SEC, copy.deepcopy(payload))
