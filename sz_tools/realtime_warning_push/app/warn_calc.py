"""预警等级计算：预报法与实况法两条独立路径按区县取 OR，任一法先达标即可。

预报法（风掣格点累加）：
  · 降水：站点「未来1小时预计降水」= 10分钟实况降水 + 最近风掣格点 tp；区县取区内最大值。
  · 阵风：纯风掣 gs 格点（不叠加实况），区县取区内格点最大值。
  · 暴雨 >=40/65/90mm -> 黄/橙/红（RAINSTORM_*_MM，国标 50/75/100 下移 10mm）；强对流 降水>=20mm 且
    阵风>=17.2/24.5/32.7 m/s（8/10/12级）-> 黄/橙/红。风掣未就绪/异常时该路径整体不可用。
实况法（不依赖风掣，入参来自 obs_hourly.py 滚动窗口）：
  · 降水：区县取区内站点过去1小时累计降水最大值；阵风：过去1小时最大瞬时阵风。
  · 暴雨 >=40/65/90mm -> 黄/橙/红（REALTIME_RAINSTORM_*_MM，独立配置）；
    强对流复用预报法同一套阈值。

取 OR 规则：同一区县 rain_level / conv_level 各自取两法中更高档；展示数值取达到
最终档位那一法的读数，两法同档优先预报法；强对流的降水与阵风必成对来自同一法。
只列出至少一类预警达标的区县，两类预警互相独立取各自最高档。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Dict, List, Optional

import numpy as np

from .config import WarnThresholds
from .fengche_reader import FengcheRainGrid
from .obs_trigger import StationRain10, wind_to_level

log = logging.getLogger(__name__)

_KM_PER_DEG_LAT = 111.32
_KM_PER_DEG_LON = 111.32 * np.cos(np.deg2rad(31.3))

# 预警等级顺序（用于比较"是否更高档"），空串表示未达标。
_LEVEL_ORDER = {"": 0, "yellow": 1, "orange": 2, "red": 3}
_LEVEL_COLOR_TEXT = {"yellow": "黄色", "orange": "橙色", "red": "红色"}


def level_color_text(level: str) -> str:
    return _LEVEL_COLOR_TEXT.get(level, "")


def _rainstorm_level(rain_mm: float, th: WarnThresholds) -> str:
    """预报法暴雨档位（RAINSTORM_*_MM，默认40/65/90，国标下移 10mm）。"""
    if not np.isfinite(rain_mm):
        return ""
    if rain_mm >= th.rainstorm_red_mm:
        return "red"
    if rain_mm >= th.rainstorm_orange_mm:
        return "orange"
    if rain_mm >= th.rainstorm_yellow_mm:
        return "yellow"
    return ""


def _rainstorm_level_realtime(rain_mm: float, th: WarnThresholds) -> str:
    """实况法暴雨档位（REALTIME_RAINSTORM_*_MM，默认40/65/90，独立于预报法配置）。"""
    if not np.isfinite(rain_mm):
        return ""
    if rain_mm >= th.realtime_rainstorm_red_mm:
        return "red"
    if rain_mm >= th.realtime_rainstorm_orange_mm:
        return "orange"
    if rain_mm >= th.realtime_rainstorm_yellow_mm:
        return "yellow"
    return ""


def _convective_level(rain_mm: float, gust_ms: float, th: WarnThresholds) -> str:
    """强对流档位：预报法与实况法复用同一套阈值（CONV_RAIN_MIN_MM / CONV_GUST_*_MS）。"""
    if not (np.isfinite(rain_mm) and np.isfinite(gust_ms)):
        return ""
    if rain_mm < th.conv_rain_min_mm:
        return ""
    if gust_ms >= th.conv_gust_red_ms:
        return "red"
    if gust_ms >= th.conv_gust_orange_ms:
        return "orange"
    if gust_ms >= th.conv_gust_yellow_ms:
        return "yellow"
    return ""


#: rainstorm_source / conv_source 取值："forecast"（预报法）/ "realtime"（实况法），
#: 标注展示数值来自哪条路径，templates.py 据此选动词（可达/已达）。
_SOURCE_FORECAST = "forecast"
_SOURCE_REALTIME = "realtime"


@dataclass(frozen=True)
class DistrictWarn:
    code: str
    name: str
    # 暴雨展示用降水量：取实际驱动 rain_level 达标那一法的读数（同档优先预报法）。
    rainstorm_rain_mm: float
    rainstorm_source: str            # "forecast" / "realtime" / ""（rain_level 为空时）
    # 强对流展示用读数：可能与暴雨来自不同一法，但 conv_rain_mm 与 conv_gust_ms 必成对同法。
    conv_rain_mm: float
    conv_gust_ms: float
    conv_source: str                  # "forecast" / "realtime" / ""（conv_level 为空时）
    rain_level: str                    # "" / "yellow" / "orange" / "red"
    conv_level: str


@dataclass(frozen=True)
class WarnResult:
    districts: List[DistrictWarn]   # 仅含达标（rain_level或conv_level非空）区县，按"最严重读数"从大到小排序
    rainstorm_level: str              # 全市建议暴雨预警最高档（""表示不建议）
    conv_level: str                    # 全市建议强对流预警最高档
    # 预报法命中的 step；纯实况法生效（grid=None）时为 None。
    lead_hour: Optional[int]

    @property
    def any_warning(self) -> bool:
        return bool(self.rainstorm_level or self.conv_level)


def _build_grid_index(grid: FengcheRainGrid):
    """把风掣格点摊平建 KDTree，供"每个站点查最近格点"用（简单等距投影，局部范围足够精确）。"""
    from scipy.spatial import cKDTree

    lon_grid, lat_grid = np.meshgrid(grid.lon_arr, grid.lat_arr)
    x = lon_grid.ravel() * _KM_PER_DEG_LON
    y = lat_grid.ravel() * _KM_PER_DEG_LAT
    pts = np.stack([x, y], axis=1)
    tree = cKDTree(pts)
    return tree, grid.tp.ravel()


def _district_accum_rain(
    grid: FengcheRainGrid,
    stations_rain10: List[StationRain10],
) -> Dict[str, float]:
    """按区县聚合"实况站点+最近格点预报"的累加降水，取区内站点最大值（预报法专用）。"""
    tree, tp_flat = _build_grid_index(grid)

    district_rain: Dict[str, float] = {}
    for sr in stations_rain10:
        # 只统计市域内、已成功定位到某个区县的站点（市外站点/定位失败的站点跳过）
        if not sr.district_code:
            continue
        x = sr.station.lon * _KM_PER_DEG_LON
        y = sr.station.lat * _KM_PER_DEG_LAT
        _dist, idx = tree.query([x, y], k=1)
        tp_val = float(tp_flat[idx])
        tp_val = tp_val if np.isfinite(tp_val) else 0.0
        rain10 = sr.rain10_mm if np.isfinite(sr.rain10_mm) else 0.0
        total = tp_val + rain10

        cur = district_rain.get(sr.district_code)
        if cur is None or total > cur:
            district_rain[sr.district_code] = total
    return district_rain


@dataclass(frozen=True)
class _DistrictCandidate:
    """单一路径（预报法或实况法）算出的区县候选值，供 compute_warn 里两法取 OR 用。"""
    rain_mm: float
    gust_ms: float
    rain_level: str
    conv_level: str


def _realtime_district_candidates(
    stations_rain10: List[StationRain10],
    hourly_rain1h: Dict[str, float],
    hourly_gust1h: Dict[str, float],
    thresholds: WarnThresholds,
) -> Dict[str, _DistrictCandidate]:
    """实况法候选：区县降水 = 区内站点过去1小时累计最大值，阵风 = 过去1小时最大瞬时阵风。

    hourly_rain1h/hourly_gust1h 为空时返回空字典（该路径本轮不可用），不影响预报法。
    """
    by_code_rain: Dict[str, float] = {}
    by_code_gust: Dict[str, float] = {}
    for sr in stations_rain10:
        if not sr.district_code:
            continue
        sid = sr.station.station_id or sr.station.name
        rv = hourly_rain1h.get(sid)
        if rv is not None:
            cur = by_code_rain.get(sr.district_code)
            if cur is None or rv > cur:
                by_code_rain[sr.district_code] = rv
        gv = hourly_gust1h.get(sid)
        if gv is not None:
            cur = by_code_gust.get(sr.district_code)
            if cur is None or gv > cur:
                by_code_gust[sr.district_code] = gv

    out: Dict[str, _DistrictCandidate] = {}
    for code, rain_mm in by_code_rain.items():
        gust_ms = by_code_gust.get(code, float("nan"))
        rain_level = _rainstorm_level_realtime(rain_mm, thresholds)
        conv_level = _convective_level(rain_mm, gust_ms, thresholds)
        if not rain_level and not conv_level:
            continue
        out[code] = _DistrictCandidate(
            rain_mm=rain_mm, gust_ms=gust_ms, rain_level=rain_level, conv_level=conv_level,
        )
    return out


def compute_warn(
    grid: Optional[FengcheRainGrid],
    masks,
    stations_rain10: List[StationRain10],
    thresholds: WarnThresholds,
    *,
    hourly_rain1h: Optional[Dict[str, float]] = None,
    hourly_gust1h: Optional[Dict[str, float]] = None,
) -> WarnResult:
    """入口：预报法（grid/masks 非 None）与实况法（hourly_* 非空）取 OR，按区县聚合。

    grid=None 表示预报法本轮不可用，仅依据实况法；两条路径均不可用时调用方应直接
    返回 None 走"暂不作判断"分支，不应调用本函数。
    """
    forecast_by_code: Dict[str, _DistrictCandidate] = {}
    if grid is not None and masks is not None:
        district_rain = _district_accum_rain(grid, stations_rain10)
        for code, dmask in masks.districts.items():
            if code not in district_rain:
                continue
            district_total_rain = district_rain[code]
            gust_vals = grid.gs[dmask] if grid.gs is not None else np.array([])
            gust_vals = gust_vals[np.isfinite(gust_vals)] if gust_vals.size else gust_vals
            district_gust = float(gust_vals.max()) if gust_vals.size else float("nan")
            rain_level = _rainstorm_level(district_total_rain, thresholds)
            conv_level = _convective_level(district_total_rain, district_gust, thresholds)
            if not rain_level and not conv_level:
                continue
            forecast_by_code[code] = _DistrictCandidate(
                rain_mm=district_total_rain, gust_ms=district_gust,
                rain_level=rain_level, conv_level=conv_level,
            )

    realtime_by_code = _realtime_district_candidates(
        stations_rain10, hourly_rain1h or {}, hourly_gust1h or {}, thresholds,
    )

    # 区县名优先用 masks（更全）；grid/masks 为 None 时退回 stations_rain10 自带名称。
    name_lookup: Dict[str, str] = dict(masks.district_names) if masks is not None else {}
    for sr in stations_rain10:
        if sr.district_code and sr.district_code not in name_lookup:
            name_lookup[sr.district_code] = sr.district_name

    districts: List[DistrictWarn] = []
    rainstorm_best = ""
    conv_best = ""
    for code in sorted(set(forecast_by_code) | set(realtime_by_code)):
        fc = forecast_by_code.get(code)
        rc = realtime_by_code.get(code)

        # 暴雨：两法取更高档；同档/预报法更高时展示预报法读数，source 记录来源。
        f_rain_level = fc.rain_level if fc else ""
        r_rain_level = rc.rain_level if rc else ""
        if _LEVEL_ORDER[r_rain_level] > _LEVEL_ORDER[f_rain_level]:
            rain_level, rainstorm_rain_mm, rainstorm_source = r_rain_level, rc.rain_mm, _SOURCE_REALTIME
        elif fc is not None:
            rain_level, rainstorm_rain_mm, rainstorm_source = f_rain_level, fc.rain_mm, _SOURCE_FORECAST
        elif rc is not None:
            rain_level, rainstorm_rain_mm, rainstorm_source = r_rain_level, rc.rain_mm, _SOURCE_REALTIME
        else:
            rain_level, rainstorm_rain_mm, rainstorm_source = "", float("nan"), ""

        # 强对流：同上取更高档；降水与阵风必成对来自同一法。
        f_conv_level = fc.conv_level if fc else ""
        r_conv_level = rc.conv_level if rc else ""
        if _LEVEL_ORDER[r_conv_level] > _LEVEL_ORDER[f_conv_level]:
            conv_level, conv_rain_mm, conv_gust_ms, conv_source = (
                r_conv_level, rc.rain_mm, rc.gust_ms, _SOURCE_REALTIME,
            )
        elif fc is not None:
            conv_level, conv_rain_mm, conv_gust_ms, conv_source = (
                f_conv_level, fc.rain_mm, fc.gust_ms, _SOURCE_FORECAST,
            )
        elif rc is not None:
            conv_level, conv_rain_mm, conv_gust_ms, conv_source = (
                r_conv_level, rc.rain_mm, rc.gust_ms, _SOURCE_REALTIME,
            )
        else:
            conv_level, conv_rain_mm, conv_gust_ms, conv_source = "", float("nan"), float("nan"), ""

        if not rain_level and not conv_level:
            continue

        name = name_lookup.get(code, code)
        districts.append(
            DistrictWarn(
                code=code, name=name,
                rainstorm_rain_mm=rainstorm_rain_mm, rainstorm_source=rainstorm_source,
                conv_rain_mm=conv_rain_mm, conv_gust_ms=conv_gust_ms, conv_source=conv_source,
                rain_level=rain_level, conv_level=conv_level,
            )
        )
        if _LEVEL_ORDER[rain_level] > _LEVEL_ORDER[rainstorm_best]:
            rainstorm_best = rain_level
        if _LEVEL_ORDER[conv_level] > _LEVEL_ORDER[conv_best]:
            conv_best = conv_level

    def _sort_key(d: DistrictWarn) -> float:
        vals = [v for v in (d.rainstorm_rain_mm, d.conv_rain_mm) if np.isfinite(v)]
        return max(vals) if vals else -1.0

    districts.sort(key=_sort_key, reverse=True)

    if districts:
        log.info(
            "warn_calc: %d个区县达标，暴雨建议=%s，强对流建议=%s：%s",
            len(districts), rainstorm_best or "无", conv_best or "无",
            "、".join(
                f"{d.name}(暴雨{d.rainstorm_rain_mm:.1f}mm/强对流{d.conv_rain_mm:.1f}mm+"
                f"{wind_to_level(d.conv_gust_ms)}级)"
                for d in districts
            ),
        )
    else:
        log.info("warn_calc: 本轮预报法+实况法均无区县达到预警标准")

    return WarnResult(
        districts=districts,
        rainstorm_level=rainstorm_best,
        conv_level=conv_best,
        lead_hour=grid.lead_hour if grid is not None else None,
    )
