#!/usr/bin/env python3
"""独立的公报 .doc 预转换服务：定时扫描「北京市气象台天气公报」.doc 文件（FTP 或本地
目录），提前用 LibreOffice 转换成 .docx 并缓存到本地，天气报告工具处理用户请求时优先读
这份缓存，不必在请求处理过程中同步等待 FTP 下载 + LibreOffice 转换。

这是一个完全独立的进程/容器，故意不跑在主 webui 进程里：主服务升级/重启/崩溃时，
这个后台预转换任务不会跟着一起断，只要 FTP 那边有新公报，缓存就会持续更新；反过来，
这个服务卡住或重启也不会影响主 webui 服务处理用户请求（未命中缓存的时间戳，天气报告
工具会直接报错提示稍后重试，不会去实时转换、更不会拖垮主服务）。

背景：`tools/generate_*.py`（三日报/旬报/周报/防汛周报/日报，及其重点区域版本）以前
会在处理用户请求时同步阻塞调用 FTP 下载 + `subprocess.run(soffice ...)`，连续调用容易
因为共享 LibreOffice 用户配置目录抢锁而卡死，卡住时会拖住整个后端事件循环（工具是同步
阻塞调用、不在线程池里跑），导致所有用户的所有请求一起卡死。现在这些工具已经改成只读
本地缓存、不再做任何实时 FTP/LibreOffice 调用，那两步全部由本服务在后台离线完成。

用法：
    python3 scripts/bulletin_sync_service.py                 # 常驻运行，按环境变量指定的间隔循环
    python3 scripts/bulletin_sync_service.py --once           # 只跑一轮就退出（手动补一次缓存时用）

Environment:
    BULLETIN_SYNC_ENABLED           是否启用（默认 true；设为 false 时常驻模式会直接退出）
    BULLETIN_SYNC_INTERVAL_SECONDS  扫描间隔秒数（默认 600 = 10 分钟，公报一天更新不到10次）
    BULLETIN_DOCX_CACHE_DIR         转换后 .docx 缓存目录（默认 /app/data/bulletin_docx_cache，
                                     需要和主 webui 服务共享同一个目录/卷，天气报告工具才能读到）
    BULLETIN_SYNC_RETENTION_DAYS    缓存 + 本地 .doc 镜像的保留天数，超期自动清理（默认 14，<=0 不清理）

    公报数据源配置（与主 webui 服务的天气工具共用同一组账号/目录约定）：
    BULLETIN_SOURCE_MODE / BULLETIN_FTP_DIR / BULLETIN_LOCAL_DIR /
    BJ240_FTP_HOST / BJ240_FTP_PORT / BJ240_FTP_USER / BJ240_FTP_PASSWORD / BJ240_FTP_TIMEOUT /
    SOFFICE_BIN / SOFFICE_TIMEOUT

BULLETIN_SOURCE_MODE=local 时（本地联调/无 FTP 场景）本服务直接扫 BULLETIN_LOCAL_DIR
里已有的 .doc 文件转换，不连 FTP。

本文件不依赖 open_webui 后端的任何模块（只用标准库），可以在一个只装了 Python +
LibreOffice 的最小环境里独立运行，不需要装完整的 webui 依赖。
"""

import glob
import logging
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from ftplib import FTP, error_perm

log = logging.getLogger("bulletin_sync")

_STAMP_RE = re.compile(r"_(\d{12})_00000-24012\.docx?$")

BULLETIN_SYNC_ENABLED = os.getenv("BULLETIN_SYNC_ENABLED", "true").lower() == "true"
BULLETIN_SYNC_INTERVAL_SECONDS = int(os.getenv("BULLETIN_SYNC_INTERVAL_SECONDS", "600"))
BULLETIN_DOCX_CACHE_DIR = os.getenv(
    "BULLETIN_DOCX_CACHE_DIR", "/app/data/bulletin_docx_cache"
)
BULLETIN_SYNC_RETENTION_DAYS = int(os.getenv("BULLETIN_SYNC_RETENTION_DAYS", "14"))

BULLETIN_SOURCE_MODE = os.getenv("BULLETIN_SOURCE_MODE", "ftp").strip().lower()
BULLETIN_FTP_DIR = os.getenv("BULLETIN_FTP_DIR", "/cpzz/tqgb")
BULLETIN_LOCAL_DIR = os.getenv("BULLETIN_LOCAL_DIR", "/app/data/bulletin")

FTP_HOST = os.getenv("BJ240_FTP_HOST", "10.225.3.71")
FTP_PORT = int(os.getenv("BJ240_FTP_PORT", "21"))
FTP_USER = os.getenv("BJ240_FTP_USER", "FtpFiles")
FTP_PASSWORD = os.getenv("BJ240_FTP_PASSWORD", "")
FTP_TIMEOUT = int(os.getenv("BJ240_FTP_TIMEOUT", "30"))

SOFFICE_BIN = os.getenv("SOFFICE_BIN", "soffice")
SOFFICE_TIMEOUT = int(os.getenv("SOFFICE_TIMEOUT", "60"))

_STOP = False


def _handle_stop(signum, frame):
    global _STOP
    log.info(f"收到信号 {signum}，将在本轮结束后退出")
    _STOP = True


def _doc_filename(stamp: str) -> str:
    return f"MSP2_BJ-MO_MDWB_ME_LNO_BJ_{stamp}_00000-24012.doc"


def _docx_filename(stamp: str) -> str:
    return f"MSP2_BJ-MO_MDWB_ME_LNO_BJ_{stamp}_00000-24012.docx"


def _list_cached_stamps() -> set:
    if not os.path.isdir(BULLETIN_DOCX_CACHE_DIR):
        return set()
    out = set()
    for name in os.listdir(BULLETIN_DOCX_CACHE_DIR):
        m = _STAMP_RE.search(name)
        if m:
            out.add(m.group(1))
    return out


def _list_local_doc_stamps() -> dict:
    """返回 {stamp: 完整 .doc 路径}，扫 BULLETIN_LOCAL_DIR。"""
    out = {}
    if not os.path.isdir(BULLETIN_LOCAL_DIR):
        return out
    for name in os.listdir(BULLETIN_LOCAL_DIR):
        m = _STAMP_RE.search(name)
        if m:
            out[m.group(1)] = os.path.join(BULLETIN_LOCAL_DIR, name)
    return out


def _list_ftp_doc_stamps() -> list:
    """只列目录拿时间戳，不下载。"""
    ftp = FTP(timeout=FTP_TIMEOUT)
    ftp.connect(FTP_HOST, FTP_PORT, timeout=FTP_TIMEOUT)
    ftp.login(FTP_USER, FTP_PASSWORD)
    try:
        ftp.cwd(BULLETIN_FTP_DIR)
        try:
            names = ftp.nlst()
        except error_perm as e:
            if str(e).startswith("550"):
                names = []
            else:
                raise
    finally:
        try:
            ftp.quit()
        except Exception:
            ftp.close()
    stamps = set()
    for name in names:
        m = _STAMP_RE.search(os.path.basename(name))
        if m:
            stamps.add(m.group(1))
    return sorted(stamps)


def _ftp_download_doc(stamp: str, dest_path: str) -> None:
    ftp = FTP(timeout=FTP_TIMEOUT)
    ftp.connect(FTP_HOST, FTP_PORT, timeout=FTP_TIMEOUT)
    ftp.login(FTP_USER, FTP_PASSWORD)
    try:
        ftp.cwd(BULLETIN_FTP_DIR)
        with open(dest_path, "wb") as fp:
            ftp.retrbinary(f"RETR {_doc_filename(stamp)}", fp.write)
    finally:
        try:
            ftp.quit()
        except Exception:
            ftp.close()


def _convert_doc_to_docx(doc_path: str, out_dir: str) -> str:
    """每次调用都用独立的 LibreOffice 用户配置目录（-env:UserInstallation），避免
    连续转换共享同一份 profile 抢锁导致卡死。本服务是串行处理，天然不会并发调用，
    但保留这个隔离仍然有意义：万一上一轮转换异常退出、锁没释放干净，也不会影响下一轮。"""
    profile_dir = tempfile.mkdtemp(prefix="lo_profile_")
    try:
        subprocess.run(
            [
                SOFFICE_BIN,
                "--headless",
                "--norestore",
                f"-env:UserInstallation=file://{profile_dir}",
                "--convert-to", "docx",
                "--outdir", out_dir,
                doc_path,
            ],
            check=True,
            timeout=SOFFICE_TIMEOUT,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    finally:
        shutil.rmtree(profile_dir, ignore_errors=True)
    produced = glob.glob(os.path.join(out_dir, "*.docx"))
    if not produced:
        raise RuntimeError("soffice 没有产出 .docx 文件")
    return produced[0]


def _retention_cutoff_stamp() -> str | None:
    """保留期截止时间戳（YYYYMMDDHHMM）。早于它的公报既不转换也不保留。
    FTP 目录里存有多年的历史公报，如果不在挑选待转换列表时就按这个截止过滤，
    服务会先把全部历史文件转换一遍，轮末清理又把过期的删掉，下一轮再重新转换——
    无限循环地做无用功。"""
    if BULLETIN_SYNC_RETENTION_DAYS <= 0:
        return None
    return (
        datetime.now() - timedelta(days=BULLETIN_SYNC_RETENTION_DAYS)
    ).strftime("%Y%m%d%H%M")


def _cleanup_expired() -> int:
    """按文件名里的时间戳清理缓存目录 + 本地 .doc 镜像目录里的过期文件。"""
    cutoff_str = _retention_cutoff_stamp()
    if cutoff_str is None:
        return 0
    removed = 0
    for d in (BULLETIN_DOCX_CACHE_DIR, BULLETIN_LOCAL_DIR):
        if not os.path.isdir(d):
            continue
        for name in os.listdir(d):
            m = _STAMP_RE.search(name)
            if m and m.group(1) < cutoff_str:
                try:
                    os.unlink(os.path.join(d, name))
                    removed += 1
                except OSError:
                    pass
    return removed


def sync_once() -> dict:
    """跑一轮同步：找出尚未有 .docx 缓存的公报时间戳，下载(如需要) + 转换 + 落盘。"""
    os.makedirs(BULLETIN_DOCX_CACHE_DIR, exist_ok=True)
    cached_stamps = _list_cached_stamps()
    cutoff = _retention_cutoff_stamp()
    converted = []
    errors = []

    if BULLETIN_SOURCE_MODE == "local":
        pending = {
            s: p
            for s, p in _list_local_doc_stamps().items()
            if s not in cached_stamps and (cutoff is None or s >= cutoff)
        }
        # 新的先转，让最新公报最快就绪
        for stamp, doc_path in sorted(pending.items(), reverse=True):
            out_dir = tempfile.mkdtemp(prefix="bulletin_sync_")
            try:
                produced = _convert_doc_to_docx(doc_path, out_dir)
                shutil.move(
                    produced,
                    os.path.join(BULLETIN_DOCX_CACHE_DIR, _docx_filename(stamp)),
                )
                converted.append(stamp)
            except Exception as e:
                errors.append(f"{stamp}: {e}")
            finally:
                shutil.rmtree(out_dir, ignore_errors=True)
    else:
        try:
            remote_stamps = _list_ftp_doc_stamps()
        except Exception as e:
            return {
                "converted": [],
                "cached_before": len(cached_stamps),
                "removed_expired": 0,
                "errors": [f"列取FTP公报目录失败: {e}"],
            }
        pending = [
            s
            for s in remote_stamps
            if s not in cached_stamps and (cutoff is None or s >= cutoff)
        ]
        os.makedirs(BULLETIN_LOCAL_DIR, exist_ok=True)
        # 新的先转，让最新公报最快就绪
        for stamp in sorted(pending, reverse=True):
            doc_tmp = None
            out_dir = None
            try:
                fd, doc_tmp = tempfile.mkstemp(suffix=".doc", prefix="bulletin_")
                os.close(fd)
                _ftp_download_doc(stamp, doc_tmp)
                out_dir = tempfile.mkdtemp(prefix="bulletin_sync_")
                produced = _convert_doc_to_docx(doc_tmp, out_dir)
                shutil.move(
                    produced,
                    os.path.join(BULLETIN_DOCX_CACHE_DIR, _docx_filename(stamp)),
                )
                # 顺带镜像一份原始 .doc 到本地目录，方便故障排查/切 local 模式兜底
                shutil.copy2(
                    doc_tmp, os.path.join(BULLETIN_LOCAL_DIR, _doc_filename(stamp))
                )
                converted.append(stamp)
            except Exception as e:
                errors.append(f"{stamp}: {e}")
            finally:
                if doc_tmp:
                    try:
                        os.unlink(doc_tmp)
                    except OSError:
                        pass
                if out_dir:
                    shutil.rmtree(out_dir, ignore_errors=True)

    removed = _cleanup_expired()
    return {
        "converted": converted,
        "cached_before": len(cached_stamps),
        "removed_expired": removed,
        "errors": errors,
    }


def _run_once_and_log() -> None:
    result = sync_once()
    if result["converted"]:
        log.info(f"新转换 {len(result['converted'])} 份公报 -> {result['converted']}")
    if result["removed_expired"]:
        log.info(f"清理过期缓存/镜像文件 {result['removed_expired']} 个")
    if result["errors"]:
        log.warning(f"{len(result['errors'])} 个时间戳转换失败: {result['errors']}")
    if not result["converted"] and not result["errors"]:
        log.info(f"无新增（当前缓存 {result['cached_before']} 份）")


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-7s | bulletin_sync:%(funcName)s - %(message)s",
        stream=sys.stdout,
    )

    once = "--once" in sys.argv[1:]

    if not BULLETIN_SYNC_ENABLED and not once:
        log.info("BULLETIN_SYNC_ENABLED=false，服务不会常驻运行，直接退出")
        return

    if once:
        log.info("单次运行模式（--once）")
        _run_once_and_log()
        return

    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)

    log.info(
        f"服务启动（独立进程，不随主 webui 服务重启/升级而中断）："
        f"mode={BULLETIN_SOURCE_MODE}, cache_dir={BULLETIN_DOCX_CACHE_DIR}, "
        f"poll={BULLETIN_SYNC_INTERVAL_SECONDS}s"
    )
    while not _STOP:
        try:
            _run_once_and_log()
        except Exception:
            log.exception("本轮同步出现未捕获异常")

        # 加抖动，避免多实例部署时扫描请求同时打到共享存储/FTP上；同时按 1 秒粒度
        # 轮询 _STOP，让 docker stop 发的 SIGTERM 能较快地被响应，不用等满一整个间隔。
        sleep_seconds = BULLETIN_SYNC_INTERVAL_SECONDS + random.uniform(0, 5)
        slept = 0.0
        while slept < sleep_seconds and not _STOP:
            time.sleep(min(1.0, sleep_seconds - slept))
            slept += 1.0

    log.info("服务已停止")


if __name__ == "__main__":
    main()
