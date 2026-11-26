---
name: weather
description: 查询城市当前天气和未来几天预报。数据来自 Open-Meteo，无需 API Key。
---

# 天气查询

用户问天气、气温、降雨、穿衣时调用 `get_weather`。

- 没说城市就追问。`WEATHER_DEFAULT_CITY` 只作为可询问的默认地，不自动查询。
- 同名地点返回候选。下一次调用把候选里的 `query` 当作 city。
- 回复写地点、日期、现象、气温和降水。不要编造预警或空气质量。
