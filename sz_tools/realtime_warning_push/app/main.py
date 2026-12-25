"""主入口：调度循环（周期扫描最新10分钟实况文件）+ FastAPI /health。

推送流程：单站10分钟实况触发（RAIN10_TRIGGER_MM）-> 过去1小时实况展示（obs_hourly.py）
-> 预警信号建议（预报法与实况法取 OR，见 warn_calc.py）-> 周边预警信号发布情况。
与 radar_push_ld 独立进程/独立 webhook。
"""

from __future__ import annotations

import io
import json
import logging
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Optional
from zoneinfo import ZoneInfo

from fastapi import FastAPI

from . import __version__
from .archive import ProductArchive
from .config import load_settings
from .datasource import build_fengche_datasource, build_obs10_datasource
from .fengche_finder import find_forecast_for_target, resolve_target_start
from .fengche_reader import read_tp_at_lead
from .geo import GeoRegistry
from .notifier import WecomNotifier
from .obs_finder import find_latest_obs10, format_relative_path
from .obs_hourly import Obs10HourlyAccumulator, build_hourly_gust_summary, build_hourly_rain_summary
from .obs_reader import read_obs10_xlsx
from .obs_trigger import evaluate_trigger
from .province_warning import fetch_province_warnings
from .templates import build_alert_text
from .warn_calc import compute_warn

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s - %(message)s",
)
log = logging.getLogger("realtime_warning_push")


SETTINGS = load_settings()
app = FastAPI(title="Realtime Warning Push Service", version=__version__)

_runtime: Dict[str, object] = {
    "last_scan": None,
    "last_processed_utc": None,
    "scans": 0,
    "triggers": 0,
    "pushes": 0,
    "last_error": None,
    "last_trigger": None,     # 最近一次触发判断结果摘要
    "last_push": None,        # 最近一次实际推送文本
    "archive_saves": 0,       # 本地产品目录归档成功次数
    "last_archive": None,     # 最近一次归档结果
}


class _StateStore:
    """极简持久化：仅记录"最近已处理的10分钟文件时刻"，避免重启后重复推送同一份文件。"""

    def __init__(self, state_dir: str):
        self.path = Path(state_dir) / "state.json"

    def load_last_processed(self) -> Optional[datetime]:
        if not self.path.exists():
            return None
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            ts = data.get("last_processed_utc")
            return datetime.fromisoformat(ts) if ts else None
        except Exception as e:
            log.warning("状态文件读取失败，忽略: %s", e)
            return None

    def save_last_processed(self, dt_utc: datetime) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps({"last_processed_utc": dt_utc.isoformat()}), encoding="utf-8",
        )
        import os
        os.replace(tmp, self.path)


class RealtimeWarningWorker:
    def __init__(self):
        self.settings = SETTINGS
        self.obs_ds = build_obs10_datasource(self.settings) if self.settings.obs10.enabled else None
        self.fengche_ds = (
            build_fengche_datasource(self.settings.fengche)
            if self.settings.fengche.enabled
            else None
        )
        self.geo = GeoRegistry()
        self.notifier = WecomNotifier(self.settings.wecom_webhook_urls)
        self.archive = ProductArchive(self.settings.archive)
        # 滚动1小时窗口（见 obs_hourly.py）：每处理一份新10分钟文件都 push 一次作为
        # 缓存；窗口内缺的时刻在触发时由 _backfill_hourly_window 从数据源补读。
        self.hourly_acc = Obs10HourlyAccumulator(step_minutes=self.settings.obs10.step_minutes)
        self.tz = ZoneInfo(self.settings.timezone)
        self.state = _StateStore(self.settings.state_dir)
        self._last_processed_utc: Optional[datetime] = self.state.load_last_processed()
        self._stop = threading.Event()

    def run_forever(self):
        log.info(
            "RealtimeWarningWorker started (interval=%ds, obs10=%s, fengche=%s)",
            self.settings.scan_interval_sec,
            self.settings.obs10.enabled, self.settings.fengche.enabled,
        )
        while not self._stop.is_set():
            try:
                self.scan_once()
            except Exception as e:
                log.exception("scan_once failed: %s", e)
                _runtime["last_error"] = f"{datetime.now(self.tz).isoformat()}: {e}"
            self._stop.wait(self.settings.scan_interval_sec)

    def stop(self):
        self._stop.set()

    def scan_once(self):
        _runtime["scans"] = int(_runtime["scans"]) + 1
        _runtime["last_scan"] = datetime.now(self.tz).isoformat()

        if self.obs_ds is None:
            return

        obs10 = self.settings.obs10
        found = find_latest_obs10(
            self.obs_ds, obs10.path_template,
            step_minutes=obs10.step_minutes,
            max_lookback_minutes=obs10.max_lookback_minutes,
        )
        if found is None:
            return
        if self._last_processed_utc is not None and found.file_dt_utc <= self._last_processed_utc:
            return

        self._process_file(found)
        self._last_processed_utc = found.file_dt_utc
        _runtime["last_processed_utc"] = found.file_dt_utc.isoformat()
        self.state.save_last_processed(found.file_dt_utc)

    def _process_file(self, found) -> None:
        obs10 = self.settings.obs10
        stations_cur = self._read_obs10_with_retry(found.relative_path)
        # 无论是否触发都 push：正常连续运行时窗口天然齐，触发时不用再读盘。
        self.hourly_acc.push(found.file_dt_utc, stations_cur)

        trigger = evaluate_trigger(
            stations_cur, self.geo,
            rain10_trigger_mm=obs10.rain10_trigger_mm,
            gust_trigger_level=obs10.gust_trigger_level,
        )
        _runtime["last_trigger"] = {
            "time": datetime.now(self.tz).isoformat(),
            "file_utc": found.file_dt_utc.isoformat(),
            "triggered": trigger.triggered,
            "districts": [
                f"{d.name}{d.max_rain10_mm:.1f}mm" for d in trigger.trigger_districts
            ],
        }
        if not trigger.triggered:
            log.info("obs10 未触发 at %s，本轮不推送", found.file_dt_utc.isoformat())
            return

        _runtime["triggers"] = int(_runtime["triggers"]) + 1
        observe_time = found.file_dt_utc.astimezone(self.tz)

        # 生产能读到全部历史文件：窗口里缺的时刻（服务刚重启、或某一份因等风掣超时
        # 被 scan_once 跳过）直接从数据源按时刻补读，不靠进程内逐份攒。
        self._backfill_hourly_window()

        # 滚动1小时降水/阵风只算一遍，展示汇总与 _build_warn 的实况法共用。
        hourly_rain1h = self.hourly_acc.compute()
        hourly_gust1h = self.hourly_acc.compute_gust_max()

        hourly_rain = build_hourly_rain_summary(
            trigger.stations_rain10, trigger.trigger_districts, hourly_rain1h,
            (obs10.rain1h_tier1_mm, obs10.rain1h_tier2_mm, obs10.rain1h_tier3_mm),
        )
        hourly_gust = build_hourly_gust_summary(
            trigger.stations_rain10, hourly_gust1h, obs10.gust_trigger_level,
        )

        warn = self._build_warn(observe_time, trigger, hourly_rain1h, hourly_gust1h)

        try:
            province_warnings = fetch_province_warnings(self.settings.province, observe_time)
        except Exception as e:
            log.warning("周边预警信号获取失败（已忽略，本行退化）: %s", e)
            province_warnings = []

        text = build_alert_text(
            observe_time=observe_time,
            trigger=trigger,
            rain10_trigger_mm=obs10.rain10_trigger_mm,
            hourly_rain=hourly_rain,
            hourly_gust=hourly_gust,
            warn=warn,
            province_warnings=province_warnings,
        )
        log.info("PUSH at %s:\n%s", found.file_dt_utc.isoformat(), text)

        # 先归档再推送：企业微信多次失败会抛异常中断本轮，文案不能因此丢失
        if self.archive.enabled:
            base_name = f"obswarn_{observe_time.strftime('%Y%m%d_%H%M')}"
            try:
                saved = self.archive.save_text(base_name=base_name, text=text)
                _runtime["last_archive"] = {
                    "time": datetime.now(self.tz).isoformat(),
                    "file_utc": found.file_dt_utc.isoformat(),
                    "path": saved,
                }
                if saved:
                    _runtime["archive_saves"] = int(_runtime["archive_saves"]) + 1
            except Exception as e:
                log.exception("产品归档异常（已忽略，不影响推送）: %s", e)

        pushed = self._send_with_retry(text)
        if pushed:
            _runtime["pushes"] = int(_runtime["pushes"]) + 1
            _runtime["last_push"] = {
                "time": datetime.now(self.tz).isoformat(),
                "file_utc": found.file_dt_utc.isoformat(),
                "text": text,
            }

    def _send_with_retry(
        self, text: str, *, attempts: int = 3, delay_sec: float = 5.0
    ) -> bool:
        """带重试地推送企业微信文本，返回是否实际推送成功。

        webhook 未配置时为本地调试模式（仅打日志），不算失败、不重试。已配置但
        多次推送失败则向上抛出，使 scan_once 不推进已处理位点，下轮重新拾取同一
        文件重试，避免告警被静默丢弃。
        """
        if not self.notifier.enabled:
            self.notifier.send_text(text)
            return False

        last_err: Optional[Exception] = None
        for i in range(attempts):
            try:
                if self.notifier.send_text(text):
                    return True
                last_err = RuntimeError("企业微信返回失败（errcode非0或请求异常，详见上方日志）")
            except Exception as e:
                last_err = e
            if i < attempts - 1:
                log.warning(
                    "企业微信推送失败（第 %d/%d 次，%.0fs 后重试）: %s",
                    i + 1, attempts, delay_sec, last_err,
                )
                time.sleep(delay_sec)
        raise RuntimeError(f"企业微信推送多次失败，本轮不推进已处理位点以便下轮重试: {last_err}")

    def _backfill_hourly_window(self) -> None:
        """把滚动1小时窗口内缺的时刻从实况数据源补读进累计器。

        文件不存在直接跳过；读取失败只重试 1 次（历史文件不存在"上游还在写"的情况，
        失败多半是文件本身坏了）。补完仍缺的时刻由 compute() 判"数据不足"。
        """
        missing = self.hourly_acc.missing_slots()
        if not missing:
            return
        obs10 = self.settings.obs10

        def _load(dt_utc: datetime):
            rel = format_relative_path(dt_utc, obs10.path_template)
            if not self.obs_ds.exists(rel):
                log.info("补读1小时窗口：%s 不存在，跳过", rel)
                return None
            try:
                return self._read_obs10_with_retry(rel, attempts=2, delay_sec=1.0)
            except Exception as e:
                log.warning("补读1小时窗口：%s 读取失败，跳过: %s", rel, e)
                return None

        filled = self.hourly_acc.backfill(_load)
        log.info(
            "补读1小时窗口：缺 %d 份，补到 %d 份%s",
            len(missing), filled,
            "" if filled == len(missing) else f"（仍缺 {len(self.hourly_acc.missing_slots())} 份）",
        )

    def _read_obs10_with_retry(self, relative_path: str, *, attempts: int = 3, delay_sec: float = 3.0):
        """带重试地下载并解析实况 xlsx。

        上游落盘非原子写入，偶发抓到未写完的半成品文件（解析报格式错误）；等待
        数秒后重新下载+解析即可自愈。多次仍失败才向上抛出，本轮不推进已处理位点。
        """
        obs10 = self.settings.obs10
        last_err: Optional[Exception] = None
        for i in range(attempts):
            try:
                raw = self.obs_ds.open_binary(relative_path)
                return read_obs10_xlsx(
                    io.BytesIO(raw),
                    gust_col_key=obs10.gust_column or None,
                    rain10_col_key=obs10.rain10_column or None,
                )
            except Exception as e:
                last_err = e
                log.warning(
                    "实况文件解析失败（第 %d/%d 次，%s，疑似上游写入未完成，%.0fs 后重试）: %s",
                    i + 1, attempts, relative_path, delay_sec, e,
                )
                if i < attempts - 1:
                    time.sleep(delay_sec)
        assert last_err is not None
        raise last_err

    def _build_warn(self, observe_time: datetime, trigger, hourly_rain1h, hourly_gust1h):
        """预报法（风掣格点累加）与实况法（过去1小时实况）取 OR 计算预警等级；
        两条路径都不可用时返回 None（文案走"暂不作判断"分支）。

        hourly_rain1h/hourly_gust1h 由调用方传入（本轮只算一遍，与展示汇总共用）。
        实况法不依赖风掣，风掣未就绪/异常时仍独立生效；只要有一条路径可用即返回
        正常 WarnResult——"判断为无需预警"与"没有依据判断"是两种语义，不混淆。

        风掣未就绪时按 FENGCHE_WAIT_MINUTES 在本调用内轮询等待（0 不等待），会
        阻塞当前 scan_once（worker 独立线程，不影响 /health）。
        """
        grid = None
        masks = None
        if self.fengche_ds is not None:
            fc = self.settings.fengche
            target_start = resolve_target_start(observe_time, fc.boundary_minute)
            deadline = time.monotonic() + max(0, fc.wait_minutes) * 60
            poll_interval_sec = 30.0
            try:
                ff = None
                while True:
                    ff = find_forecast_for_target(
                        self.fengche_ds, target_start=target_start,
                        path_template=fc.path_template, max_lookback_hours=fc.max_lookback_hours,
                    )
                    if ff is not None:
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or self._stop.is_set():
                        log.info(
                            "风掣文件未就绪（target=%s，已等待%d分钟），预警判断将只依据实况法（如可用）",
                            target_start.isoformat(), fc.wait_minutes,
                        )
                        break
                    log.info(
                        "风掣文件未就绪（target=%s），%.0fs 后重新探测（剩余等待约%.0fs）",
                        target_start.isoformat(), poll_interval_sec, remaining,
                    )
                    # 用 _stop.wait 代替 sleep：服务关停时可立即跳出等待。
                    self._stop.wait(min(poll_interval_sec, remaining))

                if ff is not None:
                    nc_bytes = self.fengche_ds.open_binary(ff.relative_path)
                    grid = read_tp_at_lead(nc_bytes, ff.lead_hour)
                    masks = self.geo.build_for_grid(grid.lat_arr, grid.lon_arr)
            except Exception as e:
                log.exception("风掣预警计算失败（已忽略，预警判断将只依据实况法，如可用）: %s", e)
                grid, masks = None, None

        if grid is None and not hourly_rain1h and not hourly_gust1h:
            log.info("风掣未就绪且过去1小时实况数据不足，本次预警判断走暂不作判断分支")
            return None

        return compute_warn(
            grid, masks, trigger.stations_rain10, self.settings.warn,
            hourly_rain1h=hourly_rain1h, hourly_gust1h=hourly_gust1h,
        )


_worker: Optional[RealtimeWarningWorker] = None
_thread: Optional[threading.Thread] = None


@app.on_event("startup")
def _startup():
    global _worker, _thread
    _worker = RealtimeWarningWorker()
    _thread = threading.Thread(target=_worker.run_forever, daemon=True)
    _thread.start()
    log.info("startup complete; worker thread running")


@app.on_event("shutdown")
def _shutdown():
    if _worker is not None:
        _worker.stop()


@app.get("/health")
def health():
    return {
        "status": "ok",
        "version": __version__,
        "timezone": SETTINGS.timezone,
        "scan_interval_sec": SETTINGS.scan_interval_sec,
        "webhook_configured": bool(SETTINGS.wecom_webhook_urls),
        "webhook_count": len(SETTINGS.wecom_webhook_urls),
        "obs10_enabled": SETTINGS.obs10.enabled,
        "obs10_source": SETTINGS.obs10.source_kind if SETTINGS.obs10.enabled else None,
        "rain10_trigger_mm": SETTINGS.obs10.rain10_trigger_mm,
        "gust_trigger_level": SETTINGS.obs10.gust_trigger_level,
        "fengche_enabled": SETTINGS.fengche.enabled,
        "province_warning_enabled": SETTINGS.province.enabled,
        "archive_enabled": SETTINGS.archive.enabled,
        "archive_output_dir": (
            SETTINGS.archive.output_dir if SETTINGS.archive.enabled else None
        ),
        "runtime": _runtime,
    }
