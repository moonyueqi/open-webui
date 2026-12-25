#!/usr/bin/env python3
"""AGSZ FTP -> 本地目录 同步脚本。

背景：AGSZ 网格预报的原始数据在江苏省气象局 FTP 上，单个要素文件动辄 70~170MB，
一天全量约 1.2GB。如果 agsz-forecast 工具服务每次 HTTP 请求都实时连 FTP 现拉，
会有超时风险、重复下载浪费带宽、并发请求内存暴涨等问题（详见
sz_tools/agsz/tool_server/README.md）。

本脚本把 FTP 数据镜像到本地目录（`{Y}/{Ym}/{ymd}/` 三层分层，与
agsz_tool_server 的 DATA_SOURCE=local 默认路径模板完全一致），工具服务只读该
本地目录即可，不再需要实时连 FTP；同时清理超过保留天数的旧数据，避免磁盘被打满。

用法（一次性运行，交给 cron / systemd timer 定时调用）：
    python3 sync_agsz.py
    python3 sync_agsz.py --env-file .env
    python3 sync_agsz.py -v          # 打印 DEBUG 日志

不依赖第三方库，只用标准库（ftplib / os / shutil / datetime / logging /
argparse），方便在任何能连 FTP 的机器/容器上直接跑，不需要装 fastapi /
netCDF4 等工具服务本身的依赖。

配置（环境变量，可放 .env 用 --env-file 加载，或在 systemd unit 里
Environment= / EnvironmentFile= 指定）：
    AGSZ_FTP_HOST           必填，FTP 主机
    AGSZ_FTP_PORT           默认 21
    AGSZ_FTP_USER           默认 anonymous
    AGSZ_FTP_PASSWORD       默认空
    AGSZ_FTP_BASE_DIR       默认 "/"（登录后看到的根目录）
    AGSZ_FTP_TIMEOUT        默认 120（秒，socket 空闲超时，不是总下载时长上限）
    AGSZ_LOCAL_BASE_DIR     必填，本地镜像目标目录（要和 agsz_tool_server 的
                            LOCAL_BASE_DIR 指向同一个路径）
    AGSZ_SYNC_LOOKBACK_DAYS 默认 2，每次运行往前补几天（应对"今天还没生成"
                            或"上次同步失败"的情况）
    AGSZ_RETENTION_DAYS     默认 3，本地只保留最近几天的整天目录，更早的会被
                            删除。至少建议 >=2，给"当天同步失败/延迟"留一天缓冲，
                            否则一旦当天同步失败会导致工具服务完全查不到数据。
"""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from ftplib import FTP, error_perm
from pathlib import Path
from typing import List, Optional, Tuple


log = logging.getLogger("sync_agsz")

CHINA_TZ = timezone(timedelta(hours=8))

# 需要同步的 (file_code, range_suffix) 组合。
# 必须和 sz_tools/agsz/tool_server/app/var_meta.py 里 CANONICAL_VARS /
# PERIOD_VARS 的 file_code 保持一致，如果工具服务用到的要素目录改了，这里也要
# 同步改。故意不同步：
#   - 000-024 那三份（TMP/EDA/TP1H）：000-072 已经覆盖了 0~24h，工具服务从来
#     没用过 -024 文件，同步了纯粹浪费带宽/磁盘。
#   - WW12（12小时天气现象代码）：数据提供方确认这是提交国家局做"城镇报 vs 网格"
#     一致性检验用的内部字段，地市业务不使用，工具服务已经把它整个移除，不用同步。
FILES_TO_SYNC: List[Tuple[str, str]] = [
    ("TMP", "000-072"), ("TMP", "000-240"),
    ("RH2M", "000-072"), ("RH2M", "000-240"),
    ("ECT", "000-072"), ("ECT", "000-240"),
    ("EDA", "000-072"), ("EDA", "000-240"),
    ("PPH", "000-072"), ("PPH", "000-240"),
    ("WW", "000-072"), ("WW", "000-240"),
    ("TP1H", "000-072"),
    ("TP3H", "000-240"),
    ("TMAX", "000-240"),
    ("TMIN", "000-240"),
]


def file_name(code: str, ymd: str, hh: str, range_suffix: str) -> str:
    return f"GRID_JSQX_PUBC_{code}_AFJS_000_DT_{ymd}{hh}0000_{range_suffix}.nc"


@dataclass
class Config:
    host: str
    port: int
    user: str
    password: str
    base_dir: str
    local_base_dir: Path
    lookback_days: int
    retention_days: int
    issue_hour: str
    timeout: int


def _env(name: str, default: Optional[str] = None, required: bool = False) -> Optional[str]:
    v = os.environ.get(name, default)
    if required and not v:
        raise SystemExit(f"缺少必需的环境变量：{name}")
    return v


def load_config() -> Config:
    return Config(
        host=_env("AGSZ_FTP_HOST", required=True),
        port=int(_env("AGSZ_FTP_PORT", "21")),
        user=_env("AGSZ_FTP_USER", "anonymous"),
        password=_env("AGSZ_FTP_PASSWORD", ""),
        base_dir="/" + (_env("AGSZ_FTP_BASE_DIR", "/") or "/").strip("/"),
        local_base_dir=Path(_env("AGSZ_LOCAL_BASE_DIR", required=True)),
        lookback_days=int(_env("AGSZ_SYNC_LOOKBACK_DAYS", "2")),
        retention_days=int(_env("AGSZ_RETENTION_DAYS", "3")),
        issue_hour=_env("AGSZ_ISSUE_HOUR", "08"),
        timeout=int(_env("AGSZ_FTP_TIMEOUT", "120")),
    )


def _load_dotenv(path: str) -> None:
    """极简 .env 加载（不引入 python-dotenv 依赖），按行解析 KEY=VALUE。"""
    p = Path(path)
    if not p.exists():
        log.warning("--env-file 指定的文件不存在：%s", path)
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


def connect(cfg: Config) -> FTP:
    ftp = FTP()
    ftp.connect(cfg.host, cfg.port, timeout=cfg.timeout)
    ftp.login(cfg.user, cfg.password)
    ftp.set_pasv(True)
    return ftp


def remote_size(ftp: FTP, remote_path: str) -> Optional[int]:
    try:
        ftp.voidcmd("TYPE I")
        return ftp.size(remote_path)
    except (error_perm, OSError) as e:
        log.debug("SIZE %s -> 不存在/失败：%s", remote_path, e)
        return None


def sync_one_day(ftp: FTP, cfg: Config, day: datetime) -> Tuple[int, int, int]:
    """同步某一天（北京时）的所有目标文件。返回 (下载数, 跳过数, 失败数)。"""
    ymd = day.strftime("%Y%m%d")
    remote_dir = f"{cfg.base_dir.rstrip('/')}/{day.strftime('%Y')}/{day.strftime('%Y%m')}/{ymd}"
    local_dir = cfg.local_base_dir / day.strftime("%Y") / day.strftime("%Y%m") / ymd
    downloaded = skipped = failed = 0

    for code, range_suffix in FILES_TO_SYNC:
        fname = file_name(code, ymd, cfg.issue_hour, range_suffix)
        remote_path = f"{remote_dir}/{fname}"
        local_path = local_dir / fname

        size = remote_size(ftp, remote_path)
        if size is None:
            # 远端还没有这个文件——可能是今天批次尚未生成，属于正常情况，不算失败。
            continue

        if local_path.exists() and local_path.stat().st_size == size:
            skipped += 1
            continue

        local_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = local_path.with_name(local_path.name + ".part")
        try:
            with open(tmp_path, "wb") as f:
                ftp.retrbinary(f"RETR {remote_path}", f.write)
            actual = tmp_path.stat().st_size
            if actual != size:
                raise IOError(f"下载后大小不符：期望 {size} 字节，实际 {actual} 字节")
            tmp_path.replace(local_path)
            downloaded += 1
            log.info("已同步：%s (%.1f MB)", remote_path, size / 1024 / 1024)
        except Exception as e:
            failed += 1
            log.warning("同步失败：%s -> %s", remote_path, e)
            tmp_path.unlink(missing_ok=True)

    return downloaded, skipped, failed


def cleanup_old_days(cfg: Config, now_local: datetime) -> int:
    """删除超过保留天数的整天目录，避免磁盘被打满。返回删除的目录数。"""
    if cfg.retention_days < 1:
        log.warning("AGSZ_RETENTION_DAYS < 1，跳过清理（不建议，磁盘会一直涨）。")
        return 0
    cutoff = (now_local - timedelta(days=cfg.retention_days)).date()
    removed = 0
    if not cfg.local_base_dir.exists():
        return 0
    for year_dir in cfg.local_base_dir.iterdir():
        if not year_dir.is_dir() or not year_dir.name.isdigit():
            continue
        for month_dir in year_dir.iterdir():
            if not month_dir.is_dir() or not month_dir.name.isdigit():
                continue
            for day_dir in month_dir.iterdir():
                if not day_dir.is_dir() or not day_dir.name.isdigit() or len(day_dir.name) != 8:
                    continue
                try:
                    day_date = datetime.strptime(day_dir.name, "%Y%m%d").date()
                except ValueError:
                    continue
                if day_date < cutoff:
                    log.info("清理过期目录（早于保留期 %d 天）：%s", cfg.retention_days, day_dir)
                    shutil.rmtree(day_dir, ignore_errors=True)
                    removed += 1
            # 月目录清空后顺手删掉，避免留一堆空壳目录
            try:
                next(month_dir.iterdir())
            except StopIteration:
                month_dir.rmdir()
    return removed


def main() -> int:
    parser = argparse.ArgumentParser(description="AGSZ FTP -> 本地目录同步")
    parser.add_argument("--env-file", help="可选 .env 文件路径")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    if args.env_file:
        _load_dotenv(args.env_file)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s - %(message)s",
    )

    cfg = load_config()
    now_local = datetime.now(CHINA_TZ)

    total_dl = total_skip = total_fail = 0
    try:
        ftp = connect(cfg)
    except Exception as e:
        log.error("连接 FTP 失败：%s", e)
        return 1

    try:
        for days_back in range(cfg.lookback_days + 1):
            day = now_local - timedelta(days=days_back)
            dl, skip, fail = sync_one_day(ftp, cfg, day)
            total_dl += dl
            total_skip += skip
            total_fail += fail
            log.info(
                "day=%s 下载=%d 跳过(已存在)=%d 失败=%d",
                day.strftime("%Y-%m-%d"), dl, skip, fail,
            )
    finally:
        try:
            ftp.quit()
        except Exception:
            pass

    removed_dirs = cleanup_old_days(cfg, now_local)
    log.info(
        "同步完成：下载 %d 个文件，跳过 %d 个（已存在），失败 %d 个；清理过期目录 %d 个",
        total_dl, total_skip, total_fail, removed_dirs,
    )
    # 只有"一个文件都没下成功、也没有任何已存在的"才判失败退出码，避免偶发单个
    # 文件失败（下一轮会自动重试）就让 systemd 判定整个 timer 失败刷一堆告警。
    return 1 if (total_fail > 0 and total_dl == 0 and total_skip == 0) else 0


if __name__ == "__main__":
    sys.exit(main())
