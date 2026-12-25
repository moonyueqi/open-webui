"""解析风掣 nc 字节流，取指定 lead_hour 帧的逐小时降水 tp、阵风 gs 网格。

nc 结构：维度 time=1 / step=N（1~24h）/ lat / lon；tp 为逐小时降水 mm（非累积），
gs 为 10 米阵风 m/s（缺则置 NaN）；step=n 对应时段 [issue+(n-1)h, issue+n)。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import numpy as np
from netCDF4 import Dataset

log = logging.getLogger(__name__)


# tp/gs <= 该值视为缺测填充（如 -128/-32768）置 NaN；介于此值与 0 间的微小负值视为噪声夹到 0。
MISSING_NEG_THRESHOLD = -1.0

# 风掣 nc 中阵风（极大风）变量的候选名，按优先级取第一个存在的。
GUST_VAR_CANDIDATES = ("gs", "gust", "fg10", "i10fg")


@dataclass(frozen=True)
class FengcheRainGrid:
    lat_arr: np.ndarray
    lon_arr: np.ndarray
    tp: np.ndarray            # (n_lat, n_lon) float32，目标 lead_hour 的逐小时降水 mm，缺测为 NaN
    gs: np.ndarray            # (n_lat, n_lon) float32，目标 lead_hour 的 10m 阵风 m/s，缺测/无该变量为 NaN
    lead_hour: int            # 实际命中的 step 对应小时


def _clean_frame(frame: np.ndarray) -> np.ndarray:
    """缺测/异常处理：NaN/Inf 与大负填充值 → NaN；微小负噪声 → 夹到 0。"""
    frame = np.where(np.isfinite(frame), frame, np.nan)
    frame = np.where(frame <= MISSING_NEG_THRESHOLD, np.nan, frame)
    frame = np.where((frame < 0) & np.isfinite(frame), 0.0, frame)
    return frame


def read_tp_at_lead(nc_bytes: bytes, lead_hour: int) -> FengcheRainGrid:
    """读取 step == lead_hour 帧的 tp/gs 网格。

    step 值匹配不到时按第 (lead_hour-1) 个索引兜底；阵风变量缺失时 gs 全置 NaN。
    """
    ds = Dataset("fengche.nc", mode="r", memory=nc_bytes)
    try:
        lat_arr = np.asarray(ds.variables["lat"][:], dtype=np.float64)
        lon_arr = np.asarray(ds.variables["lon"][:], dtype=np.float64)
        step_arr = np.atleast_1d(np.asarray(ds.variables["step"][:]))

        # 优先按 step 值匹配，匹配不到再按位置索引兜底
        k = None
        for idx, sv in enumerate(step_arr.tolist()):
            try:
                if int(sv) == int(lead_hour):
                    k = idx
                    break
            except Exception:
                continue
        if k is None:
            k = max(0, min(int(lead_hour) - 1, step_arr.size - 1))

        if "tp" not in ds.variables:
            raise KeyError("风掣 nc 中缺少 tp（逐小时降水）变量")

        # tp 维度 (time, step, lat, lon)
        tp_frame = _clean_frame(np.asarray(ds.variables["tp"][0, k, :, :], dtype=np.float32))

        # 阵风（极大风）：按候选名取第一个存在的变量；缺失则整帧 NaN（文案里该项省略）。
        gs_frame = np.full_like(tp_frame, np.nan)
        gust_name = next((n for n in GUST_VAR_CANDIDATES if n in ds.variables), None)
        if gust_name is not None:
            gs_frame = _clean_frame(np.asarray(ds.variables[gust_name][0, k, :, :], dtype=np.float32))
        else:
            log.warning("风掣 nc 中未找到阵风变量（候选 %s），极大风将省略", GUST_VAR_CANDIDATES)

        try:
            actual_lead = int(step_arr.tolist()[k])
        except Exception:
            actual_lead = int(lead_hour)

        return FengcheRainGrid(
            lat_arr=lat_arr,
            lon_arr=lon_arr,
            tp=tp_frame,
            gs=gs_frame,
            lead_hour=actual_lead,
        )
    finally:
        ds.close()
