"""按天回退查找最近一次 AGSZ 起报批次。

AGSZ 每天只在 08 时（北京时）起报一次（与风掣「整点逐小时起报」不同），因此不用像
风掣那样逐小时回退，而是逐天回退，找到当天 08 时那批文件是否已经就绪。

判断"批次是否就绪"用一个探针文件（默认用 TMP 的 000-072 那份，逐时/逐3小时两套文件
总是同批产出，用其中一个探测即可代表整批可用）。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from .datasource import DataSource


log = logging.getLogger(__name__)


# 本地样例数据是平铺目录（不分日期子目录），与仓库内 data_samples/AGSZ/*.nc 一致。
DEFAULT_PATH_TEMPLATE = "GRID_JSQX_PUBC_{code}_AFJS_000_DT_{ymd}{HH}0000_{range}.nc"

# FTP 实测目录布局（2026-07-31 用 js_source 账号登录确认）：
# /2026/202607/20260730/GRID_JSQX_PUBC_TMP_AFJS_000_DT_20260730080000_000-072.nc
FTP_PATH_TEMPLATE = "{Y}/{Ym}/{ymd}/GRID_JSQX_PUBC_{code}_AFJS_000_DT_{ymd}{HH}0000_{range}.nc"

DEFAULT_ISSUE_HOUR = 8


@dataclass(frozen=True)
class ForecastBatch:
    issue_time: datetime
    days_back: int


def format_relative_path(
    dt: datetime,
    file_code: str,
    range_suffix: str,
    template: str = DEFAULT_PATH_TEMPLATE,
) -> str:
    """根据模板生成相对路径。

    支持的占位符：
      {Y}      年（4 位）          -> 2026
      {Ym}     年月（6 位）        -> 202607
      {ymd}    年月日（8 位）      -> 20260730
      {HH}     小时（2 位 0~23）   -> 08
      {code}   要素文件代码        -> TMP / RH2M / EDA / ...
      {range}  时效范围后缀        -> 000-072 / 000-240
    """
    return template.format(
        Y=dt.strftime("%Y"),
        Ym=dt.strftime("%Y%m"),
        ymd=dt.strftime("%Y%m%d"),
        HH=dt.strftime("%H"),
        code=file_code,
        range=range_suffix,
    )


def find_latest_batch(
    ds: DataSource,
    now_local: datetime,
    max_lookback_days: int = 3,
    path_template: str = DEFAULT_PATH_TEMPLATE,
    issue_hour: int = DEFAULT_ISSUE_HOUR,
    probe_file_code: str = "TMP",
    probe_range_suffix: str = "000-072",
) -> Optional[ForecastBatch]:
    """从今天的起报时刻开始逐天回退，找到第一个已就绪的批次。"""
    for days_back in range(0, max_lookback_days + 1):
        candidate_day = (now_local - timedelta(days=days_back)).date()
        issue_dt = datetime(
            candidate_day.year, candidate_day.month, candidate_day.day,
            issue_hour, 0, 0, tzinfo=now_local.tzinfo,
        )
        if issue_dt > now_local:
            # 今天的起报时刻还没到，跳过（只会发生在 days_back=0 且当前时间早于起报时）
            continue
        rel = format_relative_path(issue_dt, probe_file_code, probe_range_suffix, path_template)
        if ds.exists(rel):
            log.info("found AGSZ batch: issue=%s (days_back=%d, probe=%s)", issue_dt.isoformat(), days_back, rel)
            return ForecastBatch(issue_time=issue_dt, days_back=days_back)
    log.warning(
        "no AGSZ batch found within %d days from %s (template=%s)",
        max_lookback_days, now_local.isoformat(), path_template,
    )
    return None
