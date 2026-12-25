"""过去1小时实况统计：滚动窗口累计降水（当前+前5份10分钟文件相加）与窗口内最大瞬时阵风。

口径约定：
  · 是否触发推送不受影响，仍只看 obs_trigger.py 的单站10分钟降水阈值；
  · 降水展示的区县范围沿用 trigger.trigger_districts，不另开"1小时达标区县"口径；
  · 站点参与降水累加要求 6 份连续文件（间隔恰为 step_minutes）里读数均有效：窗口
    未凑齐时全体站点判"数据不足"，单站任一份缺测只影响该站；不做"缺测按0"估算；
  · 窗口内缺的时刻由 backfill() 从数据源按时刻直接补读（生产能读到全部历史文件），
    不依赖进程内逐份攒；数据源里确实没有的文件才算缺；
  · 达标站数按 50/70/90 三档分别统计，互不排斥（同一站可同时计入多档）；
  · 阵风取窗口内最大值，只要求站点在窗口内至少一份文件有效（见 compute_gust_max）；
    结果同时供文案展示与 warn_calc.py 实况法复用。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np

from .obs_reader import ObsStation
from .obs_trigger import DistrictTrigger, StationRain10, wind_to_level

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Snapshot:
    file_dt_utc: datetime
    rain10_by_station: Dict[str, float]   # station_id -> 10分钟降水量（可能为 NaN）
    gust_by_station: Dict[str, float]      # station_id -> 该10分钟文件的瞬时阵风（可能为 NaN）


# 按时刻加载一份实况文件；文件不存在/读取失败返回 None（由调用方自行记日志）。
SnapshotLoader = Callable[[datetime], Optional[List[ObsStation]]]


class Obs10HourlyAccumulator:
    """以「最新一份文件时刻」为终点、往前共 N 份10分钟文件的窗口（N = ceil(60/step)，默认6）。

    快照按文件时刻存放，与 push 顺序无关：窗口 = 终点时刻往前逐 step 的 N 个时刻，
    全部有快照才算"就绪"。任一时刻缺快照可由 backfill() 从数据源按时刻直接补读
    （生产 worker 能读到全部历史文件，服务重启/漏处理一份都不该影响统计）；数据源里
    确实没有该文件时才是真正的"数据不足"。
    """

    def __init__(self, step_minutes: int = 10, window_minutes: int = 60):
        self.step_minutes = max(1, step_minutes)
        self.window_size = max(1, -(-window_minutes // self.step_minutes))  # ceil
        self._snaps: Dict[datetime, _Snapshot] = {}
        self._latest_dt: Optional[datetime] = None

    def push(self, file_dt_utc: datetime, stations: List[ObsStation]) -> None:
        """登记一份文件的快照。比当前终点更新时终点前移，并清掉窗口外的旧快照。"""
        self._snaps[file_dt_utc] = self._make_snapshot(file_dt_utc, stations)
        if self._latest_dt is None or file_dt_utc > self._latest_dt:
            self._latest_dt = file_dt_utc
        self._prune()

    def _prune(self) -> None:
        if self._latest_dt is None:
            return
        oldest_keep = self._latest_dt - timedelta(minutes=self.step_minutes * (self.window_size - 1))
        for dt in [d for d in self._snaps if d < oldest_keep]:
            del self._snaps[dt]

    def window_slots(self) -> List[datetime]:
        """当前窗口覆盖的全部时刻（从旧到新），终点为最新一份已 push 的文件时刻。"""
        if self._latest_dt is None:
            return []
        return [
            self._latest_dt - timedelta(minutes=self.step_minutes * k)
            for k in range(self.window_size - 1, -1, -1)
        ]

    def missing_slots(self) -> List[datetime]:
        """窗口内尚无快照的时刻（从旧到新）。"""
        return [dt for dt in self.window_slots() if dt not in self._snaps]

    def backfill(self, loader: SnapshotLoader) -> int:
        """把窗口内缺的时刻从数据源补读进来，返回成功补读的份数。

        loader 返回 None 表示该时刻文件不存在或读不出来，跳过；窗口仍不齐时
        compute() 照常返回空（"数据不足"）。
        """
        filled = 0
        for dt in self.missing_slots():
            try:
                stations = loader(dt)
            except Exception as e:  # loader 内部一般已兜住，这里只防万一
                log.warning("补读实况快照失败（跳过 %s）: %s", dt.isoformat(), e)
                continue
            if stations is None:
                continue
            self._snaps[dt] = self._make_snapshot(dt, stations)
            filled += 1
        return filled

    @staticmethod
    def _make_snapshot(file_dt_utc: datetime, stations: List[ObsStation]) -> _Snapshot:
        rain_by_id: Dict[str, float] = {}
        gust_by_id: Dict[str, float] = {}
        for s in stations:
            sid = s.station_id or s.name
            if not sid:
                continue
            rain_by_id[sid] = s.rain10_mm
            gust_by_id[sid] = s.gust_ms
        return _Snapshot(file_dt_utc=file_dt_utc, rain10_by_station=rain_by_id, gust_by_station=gust_by_id)

    def _window_ready(self) -> bool:
        """窗口内 window_size 个时刻是否全部有快照（等价于旧实现的"凑齐且连续"）。"""
        return self._latest_dt is not None and not self.missing_slots()

    def _ordered_snaps(self) -> List[_Snapshot]:
        return [self._snaps[dt] for dt in self.window_slots()]

    def compute(self) -> Dict[str, float]:
        """返回 station_id -> 过去1小时累计降水（mm），仅含"6份文件里读数均有效"的站点。

        窗口本身未凑齐时返回空字典（本轮对全体站点都判定为"数据不足"）。
        """
        if not self._window_ready():
            return {}
        snaps = self._ordered_snaps()
        result: Dict[str, float] = {}
        # 以最新一份文件出现过的站点为遍历基准，避免历史文件里已下线的站点混入。
        for station_id in snaps[-1].rain10_by_station:
            total = 0.0
            ok = True
            for snap in snaps:
                v = snap.rain10_by_station.get(station_id)
                if v is None or not np.isfinite(v):
                    ok = False
                    break
                total += v
            if ok:
                result[station_id] = total
        return result

    def compute_gust_max(self) -> Dict[str, float]:
        """返回 station_id -> 过去1小时窗口内最大瞬时阵风（m/s）。

        与降水累加不同，取最大值不受单份缺测影响：仅要求窗口已凑齐
        （同 _window_ready），站点在窗口内至少一份文件里有有效读数即可参与。
        """
        if not self._window_ready():
            return {}
        snaps = self._ordered_snaps()
        station_ids = set()
        for snap in snaps:
            station_ids.update(snap.gust_by_station.keys())

        result: Dict[str, float] = {}
        for station_id in station_ids:
            vals = [
                snap.gust_by_station.get(station_id)
                for snap in snaps
            ]
            valid = [v for v in vals if v is not None and np.isfinite(v)]
            if valid:
                result[station_id] = max(valid)
        return result


@dataclass(frozen=True)
class DistrictHourlyRain:
    code: str
    name: str
    max_rain1h_mm: Optional[float]     # None 表示该区本轮无任何站点凑齐1小时有效数据
    top_station_name: str                # max_rain1h_mm 为 None 时为空串
    tier_counts: List[int]               # 与 tiers 顺序一一对应的达标站数（互不排斥）


@dataclass(frozen=True)
class HourlyRainSummary:
    available: bool                       # False 表示本轮滚动窗口数据不足，整段"降水"另走提示文案
    city_max_rain1h_mm: Optional[float]
    city_top_district: str
    city_top_station: str
    districts: List[DistrictHourlyRain]   # 与 trigger.trigger_districts 一一对应，按1小时值从大到小排序
    tiers: Tuple[float, float, float]


def build_hourly_rain_summary(
    stations_rain10: List[StationRain10],
    trigger_districts: List[DistrictTrigger],
    hourly_map: Dict[str, float],
    tiers: Tuple[float, float, float],
) -> HourlyRainSummary:
    """按 trigger_districts 给定的区县范围，结合滚动1小时累计结果，产出展示用汇总。"""
    if not hourly_map:
        return HourlyRainSummary(
            available=False, city_max_rain1h_mm=None, city_top_district="",
            city_top_station="", districts=[], tiers=tiers,
        )

    # 按区县分组：只看已定位到该区县、且在本轮1小时结果里有效的站点。
    by_district: Dict[str, List[Tuple[str, float]]] = {}
    for sr in stations_rain10:
        if not sr.district_code:
            continue
        v = hourly_map.get(sr.station.station_id or sr.station.name)
        if v is None:
            continue
        label = sr.station.name or sr.station.station_id or "未知站"
        by_district.setdefault(sr.district_code, []).append((label, v))

    districts: List[DistrictHourlyRain] = []
    for d in trigger_districts:
        candidates = by_district.get(d.code, [])
        if not candidates:
            districts.append(
                DistrictHourlyRain(
                    code=d.code, name=d.name, max_rain1h_mm=None,
                    top_station_name="", tier_counts=[0, 0, 0],
                )
            )
            continue
        candidates.sort(key=lambda x: x[1], reverse=True)
        top_name, top_val = candidates[0]
        tier_counts = [sum(1 for _n, v in candidates if v >= th) for th in tiers]
        districts.append(
            DistrictHourlyRain(
                code=d.code, name=d.name, max_rain1h_mm=top_val,
                top_station_name=top_name, tier_counts=tier_counts,
            )
        )

    # 城市级最大值：本轮"数据不足"的区县天然被排除在候选之外（max_rain1h_mm=None）。
    districts.sort(key=lambda d: (d.max_rain1h_mm is None, -(d.max_rain1h_mm or 0.0)))

    top_valid = next((d for d in districts if d.max_rain1h_mm is not None), None)
    if top_valid is None:
        return HourlyRainSummary(
            available=True, city_max_rain1h_mm=None, city_top_district="",
            city_top_station="", districts=districts, tiers=tiers,
        )

    return HourlyRainSummary(
        available=True,
        city_max_rain1h_mm=top_valid.max_rain1h_mm,
        city_top_district=top_valid.name,
        city_top_station=top_valid.top_station_name,
        districts=districts,
        tiers=tiers,
    )


@dataclass(frozen=True)
class DistrictHourlyGust:
    code: str
    name: str
    max_gust_ms: float
    top_station_name: str
    stations: List[Tuple[str, float]]   # 区内过去1小时达到报告门槛的站点(name, gust_ms)，按数值从大到小排序


@dataclass(frozen=True)
class HourlyGustSummary:
    """阵风展示汇总：口径为过去1小时内最大瞬时阵风（compute_gust_max），与降水一致。"""
    available: bool                       # False 表示滚动窗口数据不足（同 HourlyRainSummary）
    city_max_gust_ms: Optional[float]      # 市域内所有站点里过去1小时的真实最大值（不受报告门槛限制）
    city_top_district: str
    city_top_station: str
    districts: List[DistrictHourlyGust]   # 仅含过去1小时内有站点达到报告门槛的区县，按最大值从大到小排序


def build_hourly_gust_summary(
    stations_rain10: List[StationRain10],
    hourly_gust_map: Dict[str, float],
    gust_trigger_level: int,
) -> HourlyGustSummary:
    """结合过去1小时最大瞬时阵风结果（compute_gust_max），产出展示用汇总。

    区县范围不沿用 obs_trigger 基于当前10分钟文件的 gust_districts，而是按
    1小时口径重新判定哪些区县达到报告门槛。
    """
    if not hourly_gust_map:
        return HourlyGustSummary(
            available=False, city_max_gust_ms=None, city_top_district="",
            city_top_station="", districts=[],
        )

    city_max: Optional[float] = None
    city_top_station = ""
    city_top_district = ""
    by_district: Dict[str, List[Tuple[str, float]]] = {}
    district_name_lookup: Dict[str, str] = {}
    for sr in stations_rain10:
        if not sr.in_city:
            continue
        v = hourly_gust_map.get(sr.station.station_id or sr.station.name)
        if v is None:
            continue
        label = sr.station.name or sr.station.station_id or "未知站"
        if city_max is None or v > city_max:
            city_max, city_top_station, city_top_district = v, label, sr.district_name
        if sr.district_code and wind_to_level(v) >= gust_trigger_level:
            by_district.setdefault(sr.district_code, []).append((label, v))
            district_name_lookup.setdefault(sr.district_code, sr.district_name)

    districts: List[DistrictHourlyGust] = []
    for code, hits in by_district.items():
        hits.sort(key=lambda x: x[1], reverse=True)
        districts.append(
            DistrictHourlyGust(
                code=code, name=district_name_lookup.get(code, code),
                max_gust_ms=hits[0][1], top_station_name=hits[0][0], stations=hits,
            )
        )
    districts.sort(key=lambda d: d.max_gust_ms, reverse=True)

    return HourlyGustSummary(
        available=True, city_max_gust_ms=city_max,
        city_top_district=city_top_district, city_top_station=city_top_station,
        districts=districts,
    )
