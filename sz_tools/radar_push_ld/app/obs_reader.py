"""解析地面站点实况 xlsx（PROCESSED_YYYYMMDDHHMM.xlsx）并按小时窗口聚合。

文件为某一时刻的全省（江苏-上海一带）站点观测快照，每行一个站。表头固定，按**精确列名**
取数（不做模糊匹配：列名对不上说明拿到的不是这套固定产品，宁可报错也不猜别的列）：
  · 站点ID / 站点名称 / 城市 / 区县 / 纬度 / 经度
  · 10分钟累积降水量(修正) —— 该时次前十分钟的雨量，逐时次累加才是滚动小时雨量
  · 最大瞬时风速(m/s)      —— 极大风（恒 >= 表里的「最大阵风风速」）

注意：表里的「小时降水量(mm)」是**整点归零的时内累计**（:10 的文件只累计了十分钟），
「最大瞬时风速」同理是时内最大，都不能直接当滚动小时值用，故本模块不读小时降水量列。

缺测填充值为 999999（及以上），统一置 NaN。缺测**不按 0 处理**——0 和缺测含义不同，
把缺测当 0 会把雨量算小。聚合时取各时次站点的交集，某要素只要有一个时次缺测，
该站该要素即置 NaN、不参与后续极值筛选。
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import Dict, List, Sequence

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)


# 缺测填充阈值：数值 >= 此值视为缺测（表内为 999999）。
MISSING_THRESHOLD = 999990.0

# 固定表头列名（PROCESSED_*.xlsx 产品规范）。缺列即视为数据源异常。
COL_STATION_ID = "站点ID"
COL_NAME = "站点名称"
COL_CITY = "城市"
COL_COUNTY = "区县"
COL_LAT = "纬度"
COL_LON = "经度"
COL_RAIN_10MIN = "10分钟累积降水量(修正)"
COL_GUST = "最大瞬时风速(m/s)"

_REQUIRED_COLS = (
    COL_STATION_ID, COL_NAME, COL_CITY, COL_COUNTY,
    COL_LAT, COL_LON, COL_RAIN_10MIN, COL_GUST,
)


@dataclass(frozen=True)
class ObsStation:
    """按小时窗口聚合后的站点实况（供文案层使用）。"""
    station_id: str
    name: str
    city: str               # 城市（如「苏州市」「无锡市」「上海市」）
    county: str             # 区县（如「吴中区」「宜兴市」）
    lat: float
    lon: float
    hour_rain_mm: float     # 窗口内各时次雨量之和；有时次缺测则为 NaN
    gust_ms: float          # 窗口内极大风最大值；有时次缺测则为 NaN


@dataclass(frozen=True)
class ObsSlotReading:
    """单个时次（10 分钟）的站点读数。"""
    station_id: str
    name: str
    city: str
    county: str
    lat: float
    lon: float
    rain_10min_mm: float    # 该时次前十分钟雨量，缺测为 NaN
    gust_ms: float          # 该时次极大风，缺测为 NaN


def _num(series: pd.Series) -> np.ndarray:
    arr = np.array(
        pd.to_numeric(series, errors="coerce").to_numpy(dtype=float),
        dtype=float,
        copy=True,
    )
    arr[arr >= MISSING_THRESHOLD] = np.nan
    return arr


def read_obs_slot(path_or_bytes) -> List[ObsSlotReading]:
    """读取单个时次的实况 xlsx，返回站点读数列表（缺测字段为 NaN）。

    表头列名固定，缺任何必需列直接抛 ValueError（调用方据此整行省略并记日志）。
    """
    df = pd.read_excel(path_or_bytes)
    if df.empty:
        return []

    missing = [c for c in _REQUIRED_COLS if c not in df.columns]
    if missing:
        raise ValueError(f"实况表缺少必需列 {missing}，表头与固定产品规范不一致")

    lat = _num(df[COL_LAT])
    lon = _num(df[COL_LON])
    rain = _num(df[COL_RAIN_10MIN])
    gust = _num(df[COL_GUST])

    def _txt(col: str, i: int) -> str:
        v = df[col].iloc[i]
        return "" if pd.isna(v) else str(v).strip()

    out: List[ObsSlotReading] = []
    for i in range(len(df)):
        if not (np.isfinite(lat[i]) and np.isfinite(lon[i])):
            continue
        out.append(
            ObsSlotReading(
                station_id=_txt(COL_STATION_ID, i),
                name=_txt(COL_NAME, i),
                city=_txt(COL_CITY, i),
                county=_txt(COL_COUNTY, i),
                lat=float(lat[i]),
                lon=float(lon[i]),
                rain_10min_mm=float(rain[i]),
                gust_ms=float(gust[i]),
            )
        )
    log.info("obs xlsx parsed: %d stations", len(out))
    return out


def _station_key(r: ObsSlotReading) -> str:
    """站点唯一键：优先站点ID，缺失时退回站名+经纬度。"""
    if r.station_id:
        return r.station_id
    return f"{r.name}@{r.lat:.4f},{r.lon:.4f}"


def aggregate_window(
    slot_readings: Sequence[Sequence[ObsSlotReading]],
) -> List[ObsStation]:
    """把窗口内各时次读数聚合成站点小时值：雨量累加、极大风取最大。

    slot_readings 需按时间从早到晚排列（站名/经纬度以最新时次为准）。
    口径：只保留在**全部时次都出现**的站点（各时次站点集合取交集）；某要素只要有一个时次
    缺测，该要素即为 NaN，不参与后续极值筛选——缺测绝不按 0 累加，否则雨量会偏小。
    """
    n_slots = len(slot_readings)
    if n_slots == 0:
        return []

    acc: Dict[str, dict] = {}
    for readings in slot_readings:
        for r in readings:
            key = _station_key(r)
            entry = acc.get(key)
            if entry is None:
                entry = {"present": 0, "rain": 0.0, "rain_n": 0,
                         "gust": -math.inf, "gust_n": 0}
                acc[key] = entry
            entry["meta"] = r
            entry["present"] += 1
            if math.isfinite(r.rain_10min_mm):
                entry["rain"] += r.rain_10min_mm
                entry["rain_n"] += 1
            if math.isfinite(r.gust_ms):
                entry["gust"] = max(entry["gust"], r.gust_ms)
                entry["gust_n"] += 1

    out: List[ObsStation] = []
    dropped_absent = 0
    rain_incomplete = 0
    gust_incomplete = 0
    for entry in acc.values():
        if entry["present"] < n_slots:
            dropped_absent += 1
            continue
        meta: ObsSlotReading = entry["meta"]
        if entry["rain_n"] == n_slots:
            hour_rain = float(entry["rain"])
        else:
            hour_rain = math.nan
            rain_incomplete += 1
        if entry["gust_n"] == n_slots:
            gust = float(entry["gust"])
        else:
            gust = math.nan
            gust_incomplete += 1
        out.append(
            ObsStation(
                station_id=meta.station_id,
                name=meta.name,
                city=meta.city,
                county=meta.county,
                lat=meta.lat,
                lon=meta.lon,
                hour_rain_mm=hour_rain,
                gust_ms=gust,
            )
        )
    log.info(
        "obs window aggregated: %d 站可用（%d 时次交集），"
        "剔除时次缺席 %d 站，雨量有缺测 %d 站，风有缺测 %d 站",
        len(out), n_slots, dropped_absent, rain_incomplete, gust_incomplete,
    )
    return out
