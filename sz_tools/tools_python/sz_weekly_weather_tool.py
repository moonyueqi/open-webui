"""
title: 苏州一周天气预报
author: leadsee-webui-sz
version: 1.1.0
description: 调用苏州市气象局 7DaysForecast 接口，返回未来一周（白天/夜晚分时段）天气预报结构化数据。
"""

import re
import json
import time
import logging
import requests
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


log = logging.getLogger("sz_weekly_weather_tool")


class Tools:
    class Valves(BaseModel):
        api_url: str = Field(
            default="http://10.127.13.163:8080/wms/productInter/getWebContent.action?code=7DaysForecast",
            description="苏州市气象局一周预报接口 URL",
        )
        timeout_seconds: int = Field(default=10, description="HTTP 请求超时（秒）")
        cache_ttl_seconds: int = Field(
            default=1800,
            description=(
                "结果缓存有效期（秒）。一周预报通常一天更新一次，缓存可以避免模型"
                "短时间内反复调用给气象局接口造成压力；设为 0 关闭缓存。"
            ),
        )

    def __init__(self):
        self.valves = self.Valves()
        self.citation = True
        self._cache_result: Optional[str] = None
        self._cache_time: float = 0.0

    def get_suzhou_weekly_forecast(self) -> str:
        """
        查询苏州市气象局官方发布的未来一周天气预报（按日×白天/夜晚分时段）。
        当用户询问"苏州未来一周天气"、"苏州七天天气预报"、"苏州这周天气怎么样"、
        "苏州市气象局发布的天气预报"、"苏州周末天气"等问题时调用本工具。
        无需任何参数，直接调用即可。
        """
        cached = self._get_cached()
        if cached is not None:
            return cached

        try:
            resp = requests.get(
                self.valves.api_url,
                timeout=self.valves.timeout_seconds,
            )
            resp.raise_for_status()
        except requests.RequestException as e:
            return json.dumps(
                {"error": f"请求气象局接口失败：{e}"},
                ensure_ascii=False,
            )

        try:
            payload = resp.json()
        except ValueError:
            return json.dumps(
                {
                    "error": "气象局接口返回的不是有效 JSON",
                    "raw_preview": resp.text[:500],
                },
                ensure_ascii=False,
            )

        if payload.get("status") != "0":
            return json.dumps(
                {
                    "error": f"气象局接口返回异常状态：{payload.get('message', '未知错误')}",
                    "raw_payload": payload,
                },
                ensure_ascii=False,
            )

        data = payload.get("data", {})
        content: str = data.get("content", "")
        if not content.strip():
            return json.dumps(
                {"error": "气象局接口返回的 content 为空"},
                ensure_ascii=False,
            )

        days = _parse_weekly_content(content)
        if not days:
            return json.dumps(
                {
                    "error": "无法解析天气预报内容，返回原文供参考",
                    "raw_content": content,
                },
                ensure_ascii=False,
            )

        summary = _build_summary(data, days)

        suspect_dates = [d["date"] for d in days if d.get("parse_warning")]
        if suspect_dates:
            log.warning(
                "sz_weekly_weather_tool: 以下日期解析结果可能错位，请人工核实: %s",
                suspect_dates,
            )

        result: Dict[str, Any] = {
            "source": "苏州市气象局",
            "issued_at": data.get("time", ""),
            "issue_no": data.get("issue", ""),
            "doc_filename": data.get("filename", ""),
            "doc_url": data.get("word", ""),
            "days": days,
            "summary": summary,
            "disclaimer": "数据来源：苏州市气象局官方发布（7DaysForecast 接口）。",
        }
        if suspect_dates:
            result["parse_warning"] = (
                f"以下日期的解析结果未通过基本格式校验，可能存在错位，"
                f"请提醒用户以官方原文为准：{suspect_dates}"
            )

        result_str = json.dumps(result, ensure_ascii=False)
        self._set_cache(result_str)
        return result_str

    def _get_cached(self) -> Optional[str]:
        if self.valves.cache_ttl_seconds <= 0 or self._cache_result is None:
            return None
        if (time.time() - self._cache_time) > self.valves.cache_ttl_seconds:
            return None
        return self._cache_result

    def _set_cache(self, result_str: str) -> None:
        self._cache_result = result_str
        self._cache_time = time.time()


_PERCENT_RE = re.compile(r"^\d{1,3}%$")
_TEMP_RANGE_RE = re.compile(r"\d+\s*[～\-~]\s*\d+")
_WIND_HINT = "风"


def _looks_like_percent(s: str) -> bool:
    return bool(_PERCENT_RE.match(s.strip()))


def _looks_like_wind(s: str) -> bool:
    return _WIND_HINT in s


def _looks_like_temp_range(s: str) -> bool:
    return bool(_TEMP_RANGE_RE.search(s))


def _parse_weekly_content(content: str) -> List[Dict[str, Any]]:
    """
    解析content 文本为结构化 days 列表。

    文本格式（每天两个时段）：
      DD日
      白天
      天气现象
      降水概率
      风向风力
      气温范围

      夜晚
      天气现象
      降水概率
      风向风力

    解析依赖固定的行偏移量，上游文本格式若有细微变化可能导致错位；每条结果会做一次
    启发式校验（降水概率形如 "NN%"、风力含"风"字、气温含数字范围），不通过时打
    `parse_warning: True` 标记，而不是静默返回错位数据。
    """
    lines = [ln.strip() for ln in content.splitlines()]
    lines = [ln for ln in lines if ln]

    days: List[Dict[str, Any]] = []
    i = 0
    while i < len(lines):
        if not re.match(r"^\d{1,2}日$", lines[i]):
            i += 1
            continue

        date_label = lines[i]

        # 白天块：日期行之后依次是 "白天" / 现象 / 概率 / 风 / 气温
        if i + 5 >= len(lines) or lines[i + 1] != "白天":
            i += 1
            continue

        day_info = {
            "phenomenon": lines[i + 2],
            "precip_prob": lines[i + 3],
            "wind": lines[i + 4],
            "temp_range": lines[i + 5],
        }
        i += 6

        day_ok = (
            _looks_like_percent(day_info["precip_prob"])
            and _looks_like_wind(day_info["wind"])
            and _looks_like_temp_range(day_info["temp_range"])
        )

        # 夜晚块：接下来找 "夜晚" 行，后跟 现象 / 概率 / 风
        night_info: Optional[Dict[str, str]] = None
        night_ok = True
        if i < len(lines) and lines[i] == "夜晚":
            if i + 3 < len(lines):
                night_info = {
                    "phenomenon": lines[i + 1],
                    "precip_prob": lines[i + 2],
                    "wind": lines[i + 3],
                }
                night_ok = _looks_like_percent(
                    night_info["precip_prob"]
                ) and _looks_like_wind(night_info["wind"])
                i += 4

        entry: Dict[str, Any] = {"date": date_label, "day": day_info}
        if night_info:
            entry["night"] = night_info
        if not (day_ok and night_ok):
            entry["parse_warning"] = True
        days.append(entry)

    return days


def _build_summary(data: Dict[str, Any], days: List[Dict[str, Any]]) -> str:
    """根据解析好的 days 自动生成中文天气概述。"""
    issued_at = data.get("time", "未知时间")

    if not days:
        return f"苏州市气象局 {issued_at} 发布的未来一周天气预报。"

    date_range = f"{days[0]['date']}~{days[-1]['date']}"

    temps: List[int] = []
    for d in days:
        temp_str = d["day"].get("temp_range", "")
        nums = re.findall(r"(\d+)", temp_str)
        temps.extend(int(n) for n in nums)

    temp_summary = ""
    if temps:
        temp_summary = f"气温区间 {min(temps)}~{max(temps)}℃"

    # 找出降水概率 >= 50% 的天气（需要关注的雨天）
    rain_days: List[str] = []
    for d in days:
        for period_key, period_name in [("day", "白天"), ("night", "夜晚")]:
            period = d.get(period_key)
            if not period:
                continue
            prob_str = period.get("precip_prob", "0%")
            prob_num = int(re.search(r"\d+", prob_str).group()) if re.search(r"\d+", prob_str) else 0
            if prob_num >= 50:
                rain_days.append(
                    f"{d['date']}{period_name}{period['phenomenon']}（概率{prob_str}）"
                )

    rain_summary = ""
    if rain_days:
        rain_summary = "；需关注降水：" + "、".join(rain_days)

    parts = [
        f"苏州市气象局 {issued_at} 发布的未来一周（{date_range}）天气预报",
    ]
    if temp_summary:
        parts[0] += f"：{temp_summary}"
    if rain_summary:
        parts[0] += rain_summary
    parts[0] += "。"

    return parts[0]
