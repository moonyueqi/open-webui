"""用本地实况 xlsx 预览「实况提醒」行，核对小时雨量累加口径。

用法：
    python scripts/preview_realtime.py <实况根目录> <观测时刻> [回波移动方向]
例：
    python scripts/preview_realtime.py D:/obs "2026-08-14 21:12" 东

实况根目录按 OBS_PATH_TEMPLATE 的 {Y}/{m}/{d}/ 分层（可用环境变量覆盖成平铺模板）。
脚本打印窗口内命中的 6 个时次、新口径（十分钟累加）与旧口径（小时降水量列）的对比，
以及最终文案。当窗口结束时刻恰为整点时，额外做一次真值校验：整点文件的「小时降水量」
就是完整一小时的雨量，理论上应与十分钟累加值逐站相等。
"""

import io
import logging
import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pandas as pd

from app.datasource import LocalDataSource
from app.geo import GeoRegistry
from app.obs_finder import find_obs_window
from app.obs_reader import (
    COL_COUNTY,
    COL_NAME,
    COL_STATION_ID,
    MISSING_THRESHOLD,
    aggregate_window,
    read_obs_slot,
)
from app.obs_realtime import build_realtime_line

logging.basicConfig(level=logging.INFO, format="[%(name)s] %(message)s")

TEMPLATE = os.environ.get("OBS_PATH_TEMPLATE", "{Y}/{m}/{d}/PROCESSED_{ymdHM}.xlsx")
TZ = ZoneInfo(os.environ.get("DEFAULT_TIMEZONE", "Asia/Shanghai"))
COL_HOUR_RAIN = "小时降水量(mm)"


def _read_df(ds: LocalDataSource, relative_path: str) -> pd.DataFrame:
    return pd.read_excel(io.BytesIO(ds.open_binary(relative_path)))


def _clean(s: pd.Series) -> pd.Series:
    v = pd.to_numeric(s, errors="coerce")
    return v.where(v < MISSING_THRESHOLD)


def _old_style_max(df: pd.DataFrame) -> tuple:
    """旧口径：只读窗口结束时次的「小时降水量」列取最大值。"""
    v = _clean(df[COL_HOUR_RAIN])
    i = v.idxmax()
    return float(v.max()), f"{df.loc[i, COL_COUNTY]}{df.loc[i, COL_NAME]}"


def _ground_truth(df_end: pd.DataFrame, stations) -> None:
    """整点窗口专用：与整点文件的「小时降水量」逐站比对（该列此时正好是完整一小时）。"""
    truth = df_end.set_index(COL_STATION_ID)[COL_HOUR_RAIN]
    truth = _clean(truth)
    diffs = []
    for st in stations:
        if st.hour_rain_mm != st.hour_rain_mm or st.station_id not in truth.index:
            continue
        t = truth.loc[st.station_id]
        if t != t:
            continue
        diffs.append((abs(st.hour_rain_mm - float(t)), st, float(t)))
    if not diffs:
        print("\n真值校验：没有可比对的站点")
        return
    diffs.sort(key=lambda x: x[0], reverse=True)
    n_ok = sum(1 for d, _, _ in diffs if d < 0.05)
    print(f"\n真值校验（对比整点文件的「小时降水量」）：{len(diffs)} 站可比，"
          f"{n_ok} 站完全一致（误差<0.05mm），最大误差 {diffs[0][0]:.2f}mm")
    for d, st, t in diffs[:5]:
        if d < 0.05:
            break
        print(f"  差 {d:5.2f}mm  累加={st.hour_rain_mm:6.1f} 真值={t:6.1f}  "
              f"{st.city}{st.county}{st.name}")


def main() -> None:
    if len(sys.argv) < 3:
        print(__doc__)
        raise SystemExit(2)
    base_dir, time_text = sys.argv[1], sys.argv[2]
    direction = sys.argv[3] if len(sys.argv) > 3 else "东"

    ds = LocalDataSource(base_dir=base_dir)
    observe_time = datetime.strptime(time_text, "%Y-%m-%d %H:%M").replace(tzinfo=TZ)

    found = find_obs_window(ds, observe_time=observe_time, path_template=TEMPLATE)
    if found is None:
        print("窗口时次不齐，实况提醒整行省略（时段须与雷达时刻对齐，不挪窗口）")
        raise SystemExit(1)

    print(f"窗口 {found.window_start_local:%H:%M}-{found.window_end_local:%H:%M}，"
          f"命中 {len(found.slots)} 个时次：")
    for s in found.slots:
        print(f"  {s.slot_end_local:%H:%M} <- {s.relative_path}")

    slot_readings = [
        read_obs_slot(io.BytesIO(ds.open_binary(s.relative_path))) for s in found.slots
    ]
    stations = aggregate_window(slot_readings)

    top = sorted(
        (s for s in stations if s.hour_rain_mm == s.hour_rain_mm),
        key=lambda s: s.hour_rain_mm,
        reverse=True,
    )[:8]
    print("\n新口径（十分钟累加）全省前 8：")
    for s in top:
        print(f"  {s.hour_rain_mm:6.1f} mm  {s.city}{s.county}{s.name}")

    df_end = _read_df(ds, found.slots[-1].relative_path)
    old_val, old_loc = _old_style_max(df_end)
    print(f"\n旧口径（末时次「小时降水量」列）全省最大：{old_val:.1f} mm  {old_loc}")

    if found.window_end_local.minute == 0:
        _ground_truth(df_end, stations)

    line = build_realtime_line(
        stations=stations,
        geo=GeoRegistry(),
        direction=direction,
        window_start_local=found.window_start_local,
        window_end_local=found.window_end_local,
    )
    print("\n实况提醒行：")
    print(line or "（无达标站点，整行省略）")


if __name__ == "__main__":
    main()
