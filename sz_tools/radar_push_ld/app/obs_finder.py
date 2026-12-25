"""定位覆盖目标时段的地面站点实况文件（逐十分钟快照）。

实况文件为「某一时刻的全省站点快照」，文件名时间戳为 **UTC**（与雷达 nc 一致）。
表里的「小时降水量」「最大瞬时风速」都是**整点归零的时内累计/时内最大**（:10 的文件
只统计 :01~:10 这十分钟，:00 的文件才是完整一小时），不能当滚动小时值用；真正可用的
是「10 分钟累积降水量(修正)」——它由相邻两个时次差值得到，只覆盖该时次前的十分钟。

因此一个滚动小时窗口需要 6 个时次文件：时次 T 的十分钟值覆盖 (T-10min, T]，
窗口 [end-1h, end] = 时次 end-50min、end-40min、…、end 这 6 个文件之和。

窗口规则（与雷达 observe_time 对齐，示例：观测 14:18 → 窗口 13:10-14:10）：
  · 窗口结束 = 观测时刻向下取整到最近的 10 分钟（:00/:10/:20/:30/:40/:50）；
  · 窗口 = [end - 1h, end]，需要 end-50min ~ end 共 6 个时次文件。

定位：窗口时段必须与雷达观测时刻严格对齐，**不做时间回退**——6 个时次全部存在才算命中，
缺任何一个就返回 None、实况提醒整行省略。挪窗口会让文案时段与雷达时刻脱节，宁缺不错。
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import List, Optional

log = logging.getLogger(__name__)


# 滚动窗口长度（分钟）。与文案「最大小时雨强」一致，固定 1 小时。
WINDOW_MINUTES = 60


@dataclass(frozen=True)
class ObsSlot:
    """窗口内的一个时次文件；其十分钟量覆盖 (slot_end_local - step, slot_end_local]。"""
    relative_path: str
    slot_end_local: datetime
    slot_end_utc: datetime


@dataclass(frozen=True)
class ObsWindow:
    """一个完整覆盖的滚动小时窗口。slots 按时间从早到晚排列。"""
    window_start_local: datetime    # 窗口起点 = end - 1h（本地时区）
    window_end_local: datetime      # 窗口结束时刻（本地时区）
    slots: List[ObsSlot]


def resolve_window_end(observe_time: datetime, step_minutes: int = 10) -> datetime:
    """观测时刻 → 实况窗口结束时刻（向下对齐到最近的 step_minutes 边界）。

    例：step_minutes=10 时，14:18 → 14:10，14:09 → 14:00。窗口 = [end-1h, end]。
    """
    step = max(1, step_minutes)
    floored_min = (observe_time.minute // step) * step
    return observe_time.replace(minute=floored_min, second=0, microsecond=0)


def format_relative_path(dt_utc: datetime, template: str) -> str:
    """按模板生成相对路径。占位符基于 **UTC** 时刻渲染。

    支持：
      {Y} 年(4位)  {m} 月(2位)  {d} 日(2位)  {HH} 时(2位)  {MM} 分(2位)
      {Ym} 年月(6位)  {ymd} 年月日(8位)  {ymdHM} = YYYYMMDDHHMM
    例：
      "{Y}/{m}/{d}/PROCESSED_{ymdHM}.xlsx"
        -> 2026/07/01/PROCESSED_202607010010.xlsx
      "PROCESSED_{ymdHM}.xlsx"  -> PROCESSED_202607010010.xlsx（平铺）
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


def _collect_slots(
    ds,
    window_end_local: datetime,
    path_template: str,
    step_minutes: int,
    n_slots: int,
) -> tuple[List[ObsSlot], Optional[str]]:
    """收集一个窗口的全部时次；返回 (slots, 首个缺失路径)。缺失时 slots 不完整。"""
    slots: List[ObsSlot] = []
    for i in range(n_slots - 1, -1, -1):
        slot_end_local = window_end_local - timedelta(minutes=step_minutes * i)
        slot_end_utc = slot_end_local.astimezone(timezone.utc)
        rel = format_relative_path(slot_end_utc, path_template)
        if not ds.exists(rel):
            return slots, rel
        slots.append(
            ObsSlot(
                relative_path=rel,
                slot_end_local=slot_end_local,
                slot_end_utc=slot_end_utc,
            )
        )
    return slots, None


def find_obs_window(
    ds,
    observe_time: datetime,
    path_template: str,
    *,
    obs_step_minutes: int = 10,
) -> Optional[ObsWindow]:
    """由雷达观测时刻定位与之对齐的滚动小时窗口，时次不齐则返回 None。

    observe_time 为带时区的本地时刻（如北京时）。窗口时段严格由观测时刻推出，不做回退：
    6 个时次缺任何一个都返回 None，调用方据此整行省略。
    """
    step = max(1, obs_step_minutes)
    n_slots = max(1, math.ceil(WINDOW_MINUTES / step))
    end_local = resolve_window_end(observe_time, step_minutes=step)
    start_local = end_local - timedelta(minutes=WINDOW_MINUTES)

    slots, missing = _collect_slots(ds, end_local, path_template, step, n_slots)
    if missing is not None:
        log.warning(
            "obs window %s~%s local 时次不齐（缺 %s，已命中 %d/%d），实况提醒整行省略",
            start_local.isoformat(), end_local.isoformat(),
            missing, len(slots), n_slots,
        )
        return None

    log.info(
        "obs window hit: %s~%s local, %d slots (%s ... %s)",
        start_local.isoformat(), end_local.isoformat(), len(slots),
        slots[0].relative_path, slots[-1].relative_path,
    )
    return ObsWindow(
        window_start_local=start_local,
        window_end_local=end_local,
        slots=slots,
    )
