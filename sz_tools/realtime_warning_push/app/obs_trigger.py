"""由最新10分钟实况快照判断是否触发推送。

触发口径：苏州市域内（不含周边城市）任一站点 10 分钟降水量 >= rain10_trigger_mm
即触发；触发时按区县汇总达标站点（降水达标、阵风达 gust_trigger_level 级）供文案列出。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Dict, List, Optional

import numpy as np

from .obs_reader import ObsStation

log = logging.getLogger(__name__)

_BEAUFORT_MIN_MS = [
    0.0, 0.3, 1.6, 3.4, 5.5, 8.0, 10.8, 13.9, 17.2, 20.8, 24.5, 28.5, 32.7,
]


def wind_to_level(ms: float) -> int:
    """风速(m/s) -> 蒲福风级（整数）。缺测/非有限值返回 0，超过 12 级按 12 计。"""
    if not np.isfinite(ms):
        return 0
    lvl = 0
    for i, lo in enumerate(_BEAUFORT_MIN_MS):
        if ms >= lo:
            lvl = i
    return lvl


@dataclass(frozen=True)
class StationRain10:
    station: ObsStation
    rain10_mm: float           # 即 station.rain10_mm（10分钟累积降水量(修正)）
    in_city: bool
    district_code: str          # 市域内站点对应的区县 code（市外为空串）
    district_name: str


@dataclass(frozen=True)
class StationHit:
    """区县内一个达标站点的读数（供文案里逐站列出/同值合并）。"""
    name: str
    value: float


@dataclass(frozen=True)
class DistrictTrigger:
    code: str
    name: str
    max_rain10_mm: float
    stations: List[StationHit]      # 区内所有10分钟降水量达标站点，按数值从大到小排序


@dataclass(frozen=True)
class DistrictGust:
    code: str
    name: str
    max_gust_ms: float
    stations: List[StationHit]      # 区内所有阵风达到上报门槛的站点（value为风速m/s），按数值从大到小排序


@dataclass(frozen=True)
class TriggerResult:
    triggered: bool
    trigger_districts: List[DistrictTrigger]     # 按区内最大10分钟降水量从大到小排序，仅含达标区县
    gust_districts: List[DistrictGust]              # 按区内最大阵风从大到小排序，仅含达上报门槛的区县
    max_gust_ms: Optional[float]                   # 市域内最大实况阵风（无有效数据为 None，供 /health 展示）
    max_gust_district: str                          # 最大阵风所在区县名（定位不到为空串）
    max_gust_station: str                            # 最大阵风所在站名（定位不到为空串）
    stations_rain10: List[StationRain10]            # 全量站点（含10分钟降水量），供 warn_calc 累加用


def evaluate_trigger(
    stations: List[ObsStation],
    geo,
    *,
    rain10_trigger_mm: float = 10.0,
    gust_trigger_level: int = 7,
) -> TriggerResult:
    """判定市域触发 + 按区县汇总达标站点（含站名） + 市域最大实况阵风。"""
    stations_rain10: List[StationRain10] = []
    max_gust_ms: Optional[float] = None
    max_gust_district = ""
    max_gust_station = ""

    district_rain_hits: Dict[str, List[StationHit]] = {}
    district_rain_name: Dict[str, str] = {}
    district_gust_hits: Dict[str, List[StationHit]] = {}
    district_gust_name: Dict[str, str] = {}

    for s in stations:
        in_city, in_buffer, _up = geo.locate_point(s.lon, s.lat)
        dcode, dname = "", ""
        if in_city:
            found = geo.locate_district(s.lon, s.lat)
            if found is not None:
                dcode, dname = found
        rain10 = s.rain10_mm
        stations_rain10.append(
            StationRain10(
                station=s, rain10_mm=rain10, in_city=in_city,
                district_code=dcode, district_name=dname,
            )
        )

        if not in_city:
            continue

        station_label = s.name or s.station_id or "未知站"

        if np.isfinite(rain10) and rain10 >= rain10_trigger_mm and dcode:
            district_rain_hits.setdefault(dcode, []).append(StationHit(station_label, rain10))
            district_rain_name[dcode] = dname

        if np.isfinite(s.gust_ms) and (max_gust_ms is None or s.gust_ms > max_gust_ms):
            max_gust_ms = s.gust_ms
            max_gust_district = dname
            max_gust_station = station_label

        if np.isfinite(s.gust_ms) and dcode and wind_to_level(s.gust_ms) >= gust_trigger_level:
            district_gust_hits.setdefault(dcode, []).append(StationHit(station_label, s.gust_ms))
            district_gust_name[dcode] = dname

    def _sorted_hits(hits: List[StationHit]) -> List[StationHit]:
        return sorted(hits, key=lambda h: h.value, reverse=True)

    trigger_districts = sorted(
        (
            DistrictTrigger(
                code=code, name=district_rain_name[code],
                max_rain10_mm=max(h.value for h in hits),
                stations=_sorted_hits(hits),
            )
            for code, hits in district_rain_hits.items()
        ),
        key=lambda d: d.max_rain10_mm, reverse=True,
    )
    triggered = bool(trigger_districts)

    gust_districts = sorted(
        (
            DistrictGust(
                code=code, name=district_gust_name[code],
                max_gust_ms=max(h.value for h in hits),
                stations=_sorted_hits(hits),
            )
            for code, hits in district_gust_hits.items()
        ),
        key=lambda d: d.max_gust_ms, reverse=True,
    )

    if triggered:
        log.info(
            "obs10 触发：%s",
            "、".join(f"{d.name}{d.max_rain10_mm:.1f}mm({len(d.stations)}站)" for d in trigger_districts),
        )
    else:
        log.info("obs10 未触发：市域内无站点10分钟降水量>=%.0fmm", rain10_trigger_mm)

    return TriggerResult(
        triggered=triggered,
        trigger_districts=trigger_districts,
        gust_districts=gust_districts,
        max_gust_ms=max_gust_ms,
        max_gust_district=max_gust_district,
        max_gust_station=max_gust_station,
        stations_rain10=stations_rain10,
    )
