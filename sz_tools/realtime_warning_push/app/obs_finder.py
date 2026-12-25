"""定位最新一份地面站点 10 分钟实况快照。

文件名时间戳为 UTC，逐 step_minutes（默认 10min）一份；从当前 UTC 向下取整到
step 边界后逐步回退，取首个已落盘文件。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Obs10File:
    relative_path: str
    file_dt_utc: datetime            # 命中文件对应的 UTC 时刻


def floor_to_step(dt_utc: datetime, step_minutes: int) -> datetime:
    step = max(1, step_minutes)
    floored_min = (dt_utc.minute // step) * step
    return dt_utc.replace(minute=floored_min, second=0, microsecond=0)


def format_relative_path(dt_utc: datetime, template: str) -> str:
    """按模板生成相对路径。占位符基于 **UTC** 时刻渲染。

    支持：{Y} {m} {d} {Ym} {ymd} {HH} {MM} {ymdHM}
    """
    return template.format(
        Y=dt_utc.strftime("%Y"),
        m=dt_utc.strftime("%m"),
        d=dt_utc.strftime("%d"),
        Ym=dt_utc.strftime("%Y%m"),
        ymd=dt_utc.strftime("%Y%m%d"),
        HH=dt_utc.strftime("%H"),
        MM=dt_utc.strftime("%M"),
        ymdHM=dt_utc.strftime("%Y%m%d%H%M"),
    )


def find_latest_obs10(
    ds,
    path_template: str,
    *,
    step_minutes: int = 10,
    max_lookback_minutes: int = 30,
    now_utc: Optional[datetime] = None,
) -> Optional[Obs10File]:
    """从当前 UTC 时刻向下取整，逐 step_minutes 回退查找首个已就绪的最新文件。"""
    now = now_utc or datetime.now(timezone.utc)
    end = floor_to_step(now, step_minutes)
    steps = max(1, max_lookback_minutes // max(1, step_minutes)) + 1
    for k in range(steps):
        cand = end - timedelta(minutes=step_minutes * k)
        rel = format_relative_path(cand, path_template)
        if ds.exists(rel):
            log.info("obs10 latest file hit: %s (utc=%s)", rel, cand.isoformat())
            return Obs10File(relative_path=rel, file_dt_utc=cand)
    log.warning(
        "no obs10 file found within %d min lookback from %s (template=%s)",
        max_lookback_minutes, end.isoformat(), path_template,
    )
    return None
