"""历史回放：按 10 分钟时次重跑实况告警判定，把命中的文案补写进产品目录。

生产 worker 只处理最新快照且不回头，停机期间的时次不会再产出文案；本脚本复用
RealtimeWarningWorker 的真实判定链补算指定区间，仅做三处注入：
  · 按 10 分钟步长枚举区间内已落盘文件，逐份喂给 worker._process_file；
  · 清空企业微信 webhook（只落盘、不推群）；风掣等待置 0。
文案按 obswarn_YYYYMMDD_HHMM.txt 写入 ARCHIVE_OUTPUT_DIR（挂给 open-webui 的产品目录）。
state.json 不会被改动，补算不影响实时链路。
注意：「预警信号发布情况」取接口当前生效预警（不支持按历史时刻查询），补算结果
反映的是现在而非当时，介意可加 --no-province 关掉整行。

用法（容器内，沿用部署环境变量）：
    python scripts/replay.py --from "2026-08-14 20:00" --to "2026-08-14 21:00"
    # 试跑：写临时目录并打印文案
    python scripts/replay.py --from ... --to ... --out /app/state/replay_out --show-text
时间参数：北京时 "YYYY-MM-DD HH:MM" 或 12/14 位 UTC 时间戳，区间含两端。
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))


def _parse_user_time(s: str, tz: ZoneInfo) -> datetime:
    """把用户输入（北京时字符串 或 12/14 位 UTC 时间戳）解析为 UTC 时刻。"""
    s = s.strip()
    if re.fullmatch(r"\d{12}", s):
        return datetime.strptime(s, "%Y%m%d%H%M").replace(tzinfo=timezone.utc)
    if re.fullmatch(r"\d{14}", s):
        return datetime.strptime(s, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y%m%d%H%M"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=tz).astimezone(timezone.utc)
        except ValueError:
            continue
    raise SystemExit(
        f"无法解析时间: {s!r}（用 'YYYY-MM-DD HH:MM' 北京时 或 12/14 位 UTC 时间戳）"
    )


def _collect_slots(ds, finder, path_template: str, step_minutes: int,
                   start_utc: datetime, end_utc: datetime):
    """枚举 [start, end] 区间内所有已落盘的 10 分钟实况文件，按时间升序返回。"""
    slots = []
    cur = finder.floor_to_step(start_utc, step_minutes)
    if cur < start_utc:
        cur += timedelta(minutes=step_minutes)
    while cur <= end_utc:
        rel = finder.format_relative_path(cur, path_template)
        if ds.exists(rel):
            slots.append(finder.Obs10File(relative_path=rel, file_dt_utc=cur))
        cur += timedelta(minutes=step_minutes)
    return slots


def main() -> int:
    ap = argparse.ArgumentParser(description="历史实况回放（逐 10 分钟重跑告警判定）")
    ap.add_argument("--from", dest="ts_from", required=True,
                    help="起始时间（北京时 'YYYY-MM-DD HH:MM' 或 UTC 时间戳），含")
    ap.add_argument("--to", dest="ts_to", default=None,
                    help="结束时间（同上格式，含）；不填则到当前时刻")
    ap.add_argument("--out", default=None,
                    help="文案输出目录（容器内路径），默认用 ARCHIVE_OUTPUT_DIR，"
                         "即挂给 open-webui 的产品目录")
    ap.add_argument("--show-text", action="store_true", help="触发时打印完整文案")
    ap.add_argument("--no-province", action="store_true",
                    help="不拉取「预警信号发布情况」（该接口只返回当前生效预警，"
                         "补算历史时段时这一行会失真）")
    args = ap.parse_args()

    # 只落盘不推群：三个 webhook 变量都要清（见 config._webhook_urls）。
    for name in ("WECOM_WEBHOOK_URL", "WECOM_WEBHOOK_URL_2", "WECOM_WEBHOOK_URLS"):
        os.environ[name] = ""
    # 历史时刻的风掣文件要么已就绪、要么永远不会有，不等待。
    os.environ["FENGCHE_WAIT_MINUTES"] = "0"
    if args.no_province:
        os.environ["PROVINCE_WARNING_ENABLED"] = "false"
    if args.out:
        os.environ["ARCHIVE_ENABLED"] = "true"
        os.environ["ARCHIVE_OUTPUT_DIR"] = args.out

    from app import main as main_mod
    from app import obs_finder

    worker = main_mod.RealtimeWarningWorker()
    if worker.obs_ds is None:
        print("OBS10_ENABLED=false 或实况数据源未配置，无法回放。")
        return 1

    tz_local = worker.tz if isinstance(worker.tz, ZoneInfo) else ZoneInfo(str(worker.tz))
    start_utc = _parse_user_time(args.ts_from, tz_local)
    end_utc = (
        _parse_user_time(args.ts_to, tz_local) if args.ts_to
        else datetime.now(timezone.utc)
    )
    if end_utc < start_utc:
        print("结束时间早于起始时间。")
        return 1

    obs10 = worker.settings.obs10
    out_dir = worker.settings.archive.output_dir if worker.archive.enabled else "（未启用归档）"

    print("=" * 78)
    print(f"REPLAY  obs10={obs10.source_kind}  文案输出={out_dir}（不发企业微信）")
    print(f"区间(北京时): {start_utc.astimezone(tz_local):%Y-%m-%d %H:%M}"
          f" ~ {end_utc.astimezone(tz_local):%Y-%m-%d %H:%M}")
    print("=" * 78)

    print("枚举历史时次中 ...")
    slots = _collect_slots(
        worker.obs_ds, obs_finder, obs10.path_template, obs10.step_minutes,
        start_utc, end_utc,
    )
    print(f"共发现 {len(slots)} 份实况快照")
    if not slots:
        print("区间内无实况文件。请检查起止时间，以及数据源目录/路径模板是否正确。")
        return 1

    # 预热滚动1小时窗口：把区间起点之前的 (窗口容量-1) 份实况文件按时间顺序先喂进
    # 累计器。生产 worker 是常驻进程、窗口天然有历史；回放冷启动若不补这段，起点后
    # 前 5 个时次会因"未攒够6份连续文件"而无法展示过去1小时统计（数据明明在盘上）。
    # 起点前文件缺档就跳过——窗口连续性检查会照常判"数据不足"，与生产语义一致。
    warm_needed = worker.hourly_acc.window_size - 1
    if warm_needed > 0:
        warmed = 0
        for k in range(warm_needed, 0, -1):
            cand = slots[0].file_dt_utc - timedelta(minutes=obs10.step_minutes * k)
            rel = obs_finder.format_relative_path(cand, obs10.path_template)
            if not worker.obs_ds.exists(rel):
                continue
            try:
                stations = worker._read_obs10_with_retry(rel, attempts=1)
            except Exception as e:
                print(f"预热读取失败（跳过 {rel}）: {e}")
                continue
            worker.hourly_acc.push(cand, stations)
            warmed += 1
        print(f"预热1小时统计窗口：补读起点前实况文件 {warmed}/{warm_needed} 份")

    # 回放不真发企业微信，_runtime["last_push"] 不会有文案，改在拼装函数处截获。
    captured: dict = {}
    _build_alert_text = main_mod.build_alert_text

    def _capture_text(*a, **kw):
        text = _build_alert_text(*a, **kw)
        captured["text"] = text
        return text

    main_mod.build_alert_text = _capture_text

    saved = 0
    for i, found in enumerate(slots, 1):
        observe_local = found.file_dt_utc.astimezone(tz_local)
        header = (f"[{i:>3}/{len(slots)}] {observe_local:%Y-%m-%d %H:%M} "
                  f"(北京时, {found.relative_path})")

        captured.clear()
        main_mod._runtime["last_archive"] = None
        t0 = int(main_mod._runtime["triggers"])
        try:
            worker._process_file(found)
        except Exception as e:
            print(f"{header}  ERROR: {e}")
            continue

        if int(main_mod._runtime["triggers"]) <= t0:
            print(f"{header}  -（未达触发门槛）")
            continue

        last_archive = main_mod._runtime["last_archive"]
        path = last_archive.get("path") if isinstance(last_archive, dict) else None
        if path:
            saved += 1
        print(f"{header}  >>> 已触发" + (f"，已保存: {path}" if path else "（未归档）"))
        if args.show_text and captured.get("text"):
            print("    " + "-" * 60)
            for ln in captured["text"].splitlines():
                print("    " + ln)
            print("    " + "-" * 60)

    print("=" * 78)
    print(f"回放结束：触发 {main_mod._runtime['triggers']} 次 / 共 {len(slots)} 份快照；"
          f"已保存 {saved} 份文案")
    print("=" * 78)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
