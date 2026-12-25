"""读取 AGSZ 网格 .nc 文件（每个要素单独一个文件），取最近格点并按分辨率合并成序列。

与风掣的 nc_reader 不同：
- AGSZ 一个要素一个文件，维度是 (time, lat, lon)（没有风掣那种 (time, step, lat, lon)）。
- 一次请求可能要打开多个文件（比如同时要 t2m 和 tp 就要开 TMP + TP1H/TP3H 两个文件）。
- 额外支持"周期要素"（TMAX/TMIN 逐24小时），步长与主序列不同，单独返回在
  period_summary 里，不混入逐小时/逐3小时的 forecast 主列表。
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import numpy as np
from netCDF4 import Dataset

from .datasource import DataSource
from .forecast_finder import format_relative_path
from .var_meta import (
    CANONICAL_VARS,
    DEFAULT_VARIABLES,
    PERIOD_DEFAULT_VARIABLES,
    PERIOD_VARS,
    RESOLUTIONS,
    file_code_for,
    nc_var_for,
    ptype_label,
    ww_label,
)


class AgszReadError(RuntimeError):
    pass


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    R = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R * math.asin(math.sqrt(a))


def _clean(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    if math.isnan(f):
        return None
    return round(f, 4)


def _fetch_dataset(
    datasource: DataSource,
    issue_time: datetime,
    file_code: str,
    range_suffix: str,
    path_template: str,
) -> tuple[Dataset, str]:
    rel = format_relative_path(issue_time, file_code, range_suffix, path_template)
    try:
        raw_io = datasource.open_binary(rel)
    except FileNotFoundError as e:
        raise AgszReadError(f"文件未找到：{rel}") from e
    raw = raw_io.read() if hasattr(raw_io, "read") else raw_io
    return Dataset(f"inmem_{file_code}.nc", mode="r", memory=raw), datasource.describe(rel)


def read_forecast(
    datasource: DataSource,
    issue_time: datetime,
    resolution: str,
    path_template: str,
    lat: float,
    lon: float,
    variables: Optional[List[str]] = None,
    period_variables: Optional[List[str]] = None,
    max_hours: Optional[int] = None,
    include_period_summary: bool = True,
) -> Dict[str, Any]:
    """解析所需 .nc 文件，返回结构化字典（forecast / period_summary / coverage 等）。"""
    if resolution not in RESOLUTIONS:
        raise AgszReadError(f"未知分辨率 resolution={resolution}")
    range_suffix = RESOLUTIONS[resolution]["range_suffix"]

    requested_raw = variables if variables else list(DEFAULT_VARIABLES)
    requested = [v for v in requested_raw if v in CANONICAL_VARS]
    variables_not_found = [v for v in requested_raw if v not in CANONICAL_VARS]

    # 汇总本次需要打开的主序列文件（按 file_code 去重；derived 变量不直接开文件）
    needed_file_codes: Dict[str, str] = {}  # file_code -> nc_var（同一文件里可能只取一个变量名，足够）
    for v in requested:
        meta = CANONICAL_VARS[v]
        if meta.get("derived"):
            continue
        fc = file_code_for(v, CANONICAL_VARS, resolution)
        nv = nc_var_for(v, CANONICAL_VARS, resolution)
        if fc and nv:
            needed_file_codes.setdefault(fc, nv)
    # ws / wd 需要 U、V，即使调用方没显式要 u10m/v10m 也要打开 EDA
    if any(CANONICAL_VARS[v].get("derived") in ("wind_speed", "wind_dir") for v in requested):
        needed_file_codes.setdefault("EDA", "U")

    if not needed_file_codes:
        return {
            "error": "unknown_variables",
            "variables_not_found": variables_not_found,
        }

    opened: Dict[str, Dataset] = {}
    source_files: List[str] = []
    try:
        for fc in needed_file_codes:
            ds, uri = _fetch_dataset(datasource, issue_time, fc, range_suffix, path_template)
            opened[fc] = ds
            source_files.append(uri)

        first_ds = next(iter(opened.values()))
        lat_arr = np.asarray(first_ds.variables["lat"][:])
        lon_arr = np.asarray(first_ds.variables["lon"][:])
        time_arr = np.asarray(first_ds.variables["time"][:]).astype(int)

        coverage = {
            "lat": [float(lat_arr.min()), float(lat_arr.max())],
            "lon": [float(lon_arr.min()), float(lon_arr.max())],
        }
        if not (
            coverage["lat"][0] <= lat <= coverage["lat"][1]
            and coverage["lon"][0] <= lon <= coverage["lon"][1]
        ):
            return {"out_of_coverage": True, "coverage": coverage}

        i = int(np.argmin(np.abs(lat_arr - lat)))
        j = int(np.argmin(np.abs(lon_arr - lon)))
        grid_lat = float(lat_arr[i])
        grid_lon = float(lon_arr[j])
        distance_km = round(_haversine_km(lat, lon, grid_lat, grid_lon), 3)

        # 逐要素取该格点的完整时间序列
        raw_series: Dict[str, np.ndarray] = {}
        for fc, nv in needed_file_codes.items():
            ds = opened[fc]
            if nv not in ds.variables:
                raise AgszReadError(f"{fc} 文件里没有变量 {nv}")
            raw_series[fc] = np.asarray(ds.variables[nv][:, i, j], dtype=np.float64)
            # EDA 文件同时含 U、V，两个都取，供 wd/ws 使用
            if fc == "EDA":
                for extra in ("U", "V"):
                    if extra in ds.variables:
                        raw_series[f"EDA:{extra}"] = np.asarray(ds.variables[extra][:, i, j], dtype=np.float64)

        def series_for(var_key: str) -> np.ndarray:
            meta = CANONICAL_VARS[var_key]
            if meta.get("derived") == "wind_speed":
                u = raw_series["EDA:U"]
                v = raw_series["EDA:V"]
                return np.sqrt(u ** 2 + v ** 2)
            if meta.get("derived") == "wind_dir":
                u = raw_series["EDA:U"]
                v = raw_series["EDA:V"]
                # 气象风向：风的来向，正北=0/360，顺时针
                return (np.degrees(np.arctan2(u, v)) + 180.0) % 360.0
            fc = file_code_for(var_key, CANONICAL_VARS, resolution)
            if fc == "EDA":
                nv = nc_var_for(var_key, CANONICAL_VARS, resolution)
                return raw_series[f"EDA:{nv}"]
            return raw_series[fc]

        var_series = {v: series_for(v) for v in requested}

        forecast: List[Dict[str, Any]] = []
        for k, lead_h in enumerate(time_arr.tolist()):
            valid_time = issue_time + timedelta(hours=int(lead_h))
            values: Dict[str, Any] = {}
            for v in requested:
                values[v] = _clean(var_series[v][k])
            row: Dict[str, Any] = {
                "lead_hour": int(lead_h),
                "valid_time": valid_time.isoformat(),
                "values": values,
            }
            if "ww" in requested:
                row["ww_label"] = ww_label(values.get("ww"))
            if "ptype" in requested:
                row["ptype_label"] = ptype_label(values.get("ptype"))
            forecast.append(row)
        forecast.sort(key=lambda r: r["lead_hour"])
        if max_hours is not None and max_hours > 0:
            forecast = [r for r in forecast if r["lead_hour"] <= max_hours]

        result: Dict[str, Any] = {
            "out_of_coverage": False,
            "resolution": resolution,
            "step_hours": RESOLUTIONS[resolution]["step_hours"],
            "issue_time": issue_time.isoformat(),
            "grid_point": {"lat": grid_lat, "lon": grid_lon, "distance_km": distance_km},
            "available_variables": list(CANONICAL_VARS.keys()),
            "returned_variables": requested,
            "variables_not_found": variables_not_found,
            "forecast": forecast,
            "coverage": coverage,
            "step_interpretation": "lead hours after issue time (e.g. lead_hour=3 means issue+3h)",
            "source_files": source_files,
        }

        if resolution == "3h" and include_period_summary:
            period_summary, period_source_files = _read_period_summary(
                datasource, issue_time, range_suffix, path_template,
                i, j, period_variables, max_hours,
            )
            result["period_summary"] = period_summary
            result["source_files"].extend(period_source_files)

        return result
    finally:
        for ds in opened.values():
            try:
                ds.close()
            except Exception:
                pass


def _read_period_summary(
    datasource: DataSource,
    issue_time: datetime,
    range_suffix: str,
    path_template: str,
    i: int,
    j: int,
    period_variables: Optional[List[str]],
    max_hours: Optional[int],
) -> "tuple[Dict[str, Any], List[str]]":
    """TMAX/TMIN（逐24小时）等非规则步长要素，单独汇总。"""
    requested_raw = period_variables if period_variables else list(PERIOD_DEFAULT_VARIABLES)
    requested = [v for v in requested_raw if v in PERIOD_VARS]
    not_found = [v for v in requested_raw if v not in PERIOD_VARS]

    out: Dict[str, Any] = {"variables_not_found": not_found, "note": (
        "TMAX/TMIN 的时间步长与主 forecast 序列不同（24小时一档），"
        "因此单独列在这里，lead_start~lead_end 表示该统计窗口相对起报时刻的小时区间。"
    )}
    source_files: List[str] = []

    for v in requested:
        meta = PERIOD_VARS[v]
        fc = meta["file_code"]
        nv = meta["nc_var"]
        period_hours = meta["period_hours"]
        try:
            ds, uri = _fetch_dataset(datasource, issue_time, fc, range_suffix, path_template)
            source_files.append(uri)
        except AgszReadError:
            out[v] = {"error": "file_not_found", "file_code": fc}
            continue
        try:
            if nv not in ds.variables:
                out[v] = {"error": "var_not_found_in_file", "file_code": fc}
                continue
            time_arr = np.asarray(ds.variables["time"][:]).astype(int)
            series = np.asarray(ds.variables[nv][:, i, j], dtype=np.float64)
            entries: List[Dict[str, Any]] = []
            for k, lead_end in enumerate(time_arr.tolist()):
                lead_end = int(lead_end)
                if max_hours is not None and max_hours > 0 and lead_end > max_hours:
                    continue
                lead_start = lead_end - period_hours
                entry: Dict[str, Any] = {
                    "lead_start": lead_start,
                    "lead_end": lead_end,
                    "valid_time_start": (issue_time + timedelta(hours=lead_start)).isoformat(),
                    "valid_time_end": (issue_time + timedelta(hours=lead_end)).isoformat(),
                }
                entry["value"] = _clean(series[k])
                entries.append(entry)
            entries.sort(key=lambda e: e["lead_end"])
            out[v] = entries
        finally:
            ds.close()

    return out, source_files
