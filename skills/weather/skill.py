from __future__ import annotations

from typing import Any

from agent.weather import query_weather

NAME = "weather"

SYSTEM = """已加载 Skill「天气查询」。
用户问某地天气、气温、会不会下雨、穿什么时，调用 get_weather。
city 填用户说的城市或区县。没说城市就留空并追问，不要猜。若返回 default_city，先问要不要查那里。
返回 ambiguous 时把 candidates 列给用户选，不要自己挑。下一次 city 用候选里的 query。
hourly 只在用户问具体时段（几点下雨、今天下午、傍晚）时设为 true。
用中文短答：地点、日期、天气现象、气温、降水，并带上 advice。不要贴原始 JSON，不要编造工具没返回的数字。
失败或超时时照实说天气服务暂时不可用。这是预报，不是气象预警。
"""

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "查询某城市的当前天气和未来几天预报。没说城市时不要猜测。",
            "parameters": {
                "type": "object",
                "properties": {
                    "city": {
                        "type": "string",
                        "description": "城市或区县，如北京、上海浦东、东京。用户没说城市时留空。",
                    },
                    "days": {
                        "type": "integer",
                        "description": "预报天数，1到7，默认3。问明天传2（含今天）。问周末要覆盖到周日。",
                    },
                    "hourly": {
                        "type": "boolean",
                        "description": "仅当用户问具体时段（几点下雨、今天下午）时为 true。",
                    },
                },
                "required": [],
            },
        },
    }
]


def bind(ctx: dict[str, Any]) -> dict[str, Any]:
    on_long = ctx.get("on_long")

    def get_weather(city: str = "", days: int = 3, hourly: bool = False, **_kw: Any) -> dict[str, Any]:
        place = str(city or "").strip()
        if place and on_long:
            on_long(f"正在查{place}的天气…")
        return query_weather(place, days=days, hourly=hourly)

    return {"get_weather": get_weather}
