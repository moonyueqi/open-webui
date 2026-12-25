"""历史数据回放：按时间顺序逐帧重跑完整推送决策链，结果落盘、不发企业微信。

要点：
  · 复用 RadarPushWorker 与生产数据源，逐帧注入"当前最新 Z 文件"；
  · 每帧把 main 模块的 time.time() 冻结到帧观测时刻，使节流/里程碑/过期
    按历史真实间隔推进（否则秒级跑完所有帧会被节流误杀、回放失真）；
  · notifier 替换为落盘版：命中推送时写 文案.txt + 雷达图.png 到输出目录。

用法（沿用部署 .env）：
    python scripts/replay.py --from "2026-06-26 08:30" [--to ...] [--out DIR] [--show-text]
--from/--to 接受北京时 "YYYY-MM-DD HH:MM[:SS]" 或 14 位 UTC 时间戳，内部统一转 UTC 比较。
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time as _time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

_FNAME_RE = re.compile(r"^Mosaic(\d{14})_(Z|Cr|Et|TreRef)\.nc$")


class FileNotifier:
    """落盘版 notifier：接口与 WecomNotifier 一致，直接替换 worker.notifier。

    send_alert 写 {prefix}.txt / {prefix}.png，返回 True 使去重状态正常推进。
    """

    enabled = True

    def __init__(self, out_dir: str):
        self.out_dir = os.path.abspath(out_dir)
        os.makedirs(self.out_dir, exist_ok=True)
        self._cur_prefix = "alert"  # 由回放循环按帧观测时刻设置
        self.saved = []

    def set_prefix(self, prefix: str) -> None:
        self._cur_prefix = prefix

    def send_alert(self, text: str, png_bytes=None) -> bool:
        txt_path = os.path.join(self.out_dir, f"{self._cur_prefix}.txt")
        with open(txt_path, "w", encoding="utf-8") as f:
            f.write(text)
        png_path = None
        if png_bytes:
            png_path = os.path.join(self.out_dir, f"{self._cur_prefix}.png")
            with open(png_path, "wb") as f:
                f.write(png_bytes)
        self.saved.append((txt_path, png_path))
        print(f"    已保存: {txt_path}" + (f"  +  {png_path}" if png_path else "  (无图)"))
        return True


def _parse_user_time(s: str, tz: ZoneInfo) -> str:
    """把用户输入（北京时字符串 或 14位UTC时间戳）统一解析为 14 位 UTC 时间戳。"""
    s = s.strip()
    if re.fullmatch(r"\d{14}", s):
        return s  # 已是 UTC 时间戳
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y%m%d%H%M%S", "%Y%m%d%H%M"):
        try:
            dt_local = datetime.strptime(s, fmt).replace(tzinfo=tz)
            return dt_local.astimezone(timezone.utc).strftime("%Y%m%d%H%M%S")
        except ValueError:
            continue
    raise SystemExit(f"无法解析时间: {s!r}（用 'YYYY-MM-DD HH:MM' 北京时 或 14位UTC时间戳）")


def _parse_ts(ts: str) -> datetime:
    return datetime.strptime(ts, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)


def _date_dirs_for_range(ts_from: str, ts_to: str | None) -> list[str]:
    """覆盖 [from, to] 的 UTC 日期目录列表（YYYYMMDD），含端点当天。"""
    d0 = _parse_ts(ts_from).date()
    d1 = (_parse_ts(ts_to) if ts_to else datetime.now(timezone.utc)).date()
    out, cur = [], d0
    from datetime import timedelta
    while cur <= d1:
        out.append(cur.strftime("%Y%m%d"))
        cur += timedelta(days=1)
    return out


def _collect_frames(ds, rf_module, ts_from: str, ts_to: str | None):
    """用数据源枚举 [from, to] 区间内所有 Z 时次，按时间升序返回 RadarFile 列表。"""
    frames = []
    for date_dir in _date_dirs_for_range(ts_from, ts_to):
        for name in ds.list_dir(f"{date_dir}/Z"):
            m = _FNAME_RE.match(name)
            if not m or m.group(2) != "Z":
                continue
            ts = m.group(1)
            if ts < ts_from:
                continue
            if ts_to and ts > ts_to:
                continue
            frames.append(rf_module.RadarFile(
                timestamp=ts,
                dt_utc=_parse_ts(ts),
                date_dir=date_dir,
                z_rel_path=f"{date_dir}/Z/{name}",
                cr_rel_path=f"{date_dir}/Cr/Mosaic{ts}_Cr.nc",
                et_rel_path=f"{date_dir}/Et/Mosaic{ts}_Et.nc",
                treref_rel_path=f"{date_dir}/TreRef/Mosaic{ts}_TreRef.nc",
            ))
    frames.sort(key=lambda r: r.timestamp)
    return frames


def main() -> int:
    ap = argparse.ArgumentParser(description="历史 nc 数据回放（逐帧重跑推送逻辑）")
    ap.add_argument("--from", dest="ts_from", required=True,
                    help="起始时间（北京时 'YYYY-MM-DD HH:MM' 或 14位UTC时间戳），含")
    ap.add_argument("--to", dest="ts_to", default=None,
                    help="结束时间（同上格式，含）；不填则到最新")
    ap.add_argument("--out", default=None,
                    help="结果输出目录（存 文案.txt + 雷达图.png）；默认 ./replay_out")
    ap.add_argument("--show-text", action="store_true", help="推送时打印完整文案")
    ap.add_argument("--reset-state", action="store_true", help="回放前清空去重状态文件")
    args = ap.parse_args()

    # 回放只落盘、不发企业微信，也不上传 FTP。
    os.environ["WECOM_WEBHOOK_URL"] = ""
    os.environ["FTP_UPLOAD_ENABLED"] = "false"
    # 风掣等待置 0：time.time 被冻结后按分钟等待会无限重试卡死；
    # 回放下文件要么有要么永久没有，找不到即按超时放弃（风掣行省略）。
    os.environ["FENGCHE_WAIT_MINUTES"] = "0"

    from app import main as main_mod
    from app import radar_finder as rf_module

    worker = main_mod.RadarPushWorker()
    tz_local = worker.tz if isinstance(worker.tz, ZoneInfo) else ZoneInfo(str(worker.tz))

    out_dir = os.path.abspath(
        args.out or os.path.join(os.path.dirname(__file__), "..", "replay_out")
    )
    notifier = FileNotifier(out_dir)
    worker.notifier = notifier  # 替换为落盘版，复用全部决策逻辑

    ts_from = _parse_user_time(args.ts_from, tz_local)
    ts_to = _parse_user_time(args.ts_to, tz_local) if args.ts_to else None

    print("=" * 78)
    print(f"REPLAY  data_source={worker.ds.kind}  输出目录={out_dir}（不发企业微信）")
    print(f"区间(UTC时间戳): {ts_from} ~ {ts_to or '最新'}")
    print("=" * 78)

    if args.reset_state:
        try:
            if worker.dedup.path.exists():
                worker.dedup.path.unlink()
            worker.dedup.state = worker.dedup._load()
            print(f"已清空去重状态: {worker.dedup.path}")
        except Exception as e:
            print(f"清空状态失败（忽略）: {e}")

    print("枚举历史时次中 ...")
    frames = _collect_frames(worker.ds, rf_module, ts_from, ts_to)
    print(f"共发现 {len(frames)} 帧 Z 时次")
    if not frames:
        print("区间内无 Z 文件。请检查起止时间，以及数据源/目录是否正确。")
        return 1

    pushes_before = int(main_mod._runtime["pushes"])

    for i, rf in enumerate(frames, 1):
        observe_local = rf.dt_utc.astimezone(tz_local)
        frame_epoch = rf.dt_utc.timestamp()

        # 固定"当前最新文件"为这一帧；把 main 模块里的 time.time 冻结到帧观测时刻，
        # 使 dedup 的节流/里程碑/过期严格按历史真实间隔推进。
        main_mod.find_latest_z = lambda ds, now_utc=None, _rf=rf: _rf  # type: ignore
        main_mod.time.time = lambda _e=frame_epoch: _e  # type: ignore

        # 本帧若推送，落盘文件名前缀用观测时刻（北京时）。
        notifier.set_prefix(f"radar_{observe_local:%Y%m%d_%H%M}")

        worker._last_ts = None  # 防止"与上次相同"短路

        p0 = int(main_mod._runtime["pushes"])
        s0 = int(main_mod._runtime["dedup_suppressed"])
        t0 = int(main_mod._runtime["throttled"])

        header = f"[{i:>3}/{len(frames)}] {observe_local:%Y-%m-%d %H:%M} (北京时, ts={rf.timestamp})"
        try:
            worker.scan_once()
        except Exception as e:
            print(f"{header}  ERROR: {e}")
            continue

        pushed = int(main_mod._runtime["pushes"]) > p0
        throttled = int(main_mod._runtime["throttled"]) > t0
        suppressed = int(main_mod._runtime["dedup_suppressed"]) > s0

        if pushed:
            print(f"{header}  >>> 已推送")
            if args.show_text:
                last = main_mod._runtime["last_push"]
                if isinstance(last, dict):
                    print("    " + "-" * 60)
                    for ln in str(last.get("text", "")).splitlines():
                        print("    " + ln)
                    print("    " + "-" * 60)
        elif throttled:
            print(f"{header}  (节流抑制)")
        elif suppressed:
            print(f"{header}  (去重/覆盖抑制)")
        else:
            print(f"{header}  -")

    main_mod.time.time = _time.time  # type: ignore 恢复真实时间

    total = int(main_mod._runtime["pushes"]) - pushes_before
    print("=" * 78)
    print(f"回放结束：触发推送 {total} 次 / 共 {len(frames)} 帧；已保存 {len(notifier.saved)} 份到 {out_dir}")
    print(f"  节流抑制累计: {main_mod._runtime['throttled']}  "
          f"去重/覆盖抑制累计: {main_mod._runtime['dedup_suppressed']}")
    print("=" * 78)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
