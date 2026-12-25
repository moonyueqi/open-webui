"""配置加载：从环境变量读取数据源、预警阈值、企业微信 webhook 等设置。

本服务与 radar_push_ld 独立部署（独立进程/独立 webhook），仅复用地理掩膜、风掣读取等基础实现。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

from dotenv import load_dotenv


load_dotenv()


BASE_DIR = Path(__file__).resolve().parent.parent


def _env(name: str, default: Optional[str] = None) -> Optional[str]:
    v = os.environ.get(name)
    if v is None or v == "":
        return default
    return v


def _float(name: str, default: float) -> float:
    raw = _env(name)
    return float(raw) if raw is not None else default


def _int(name: str, default: int) -> int:
    raw = _env(name)
    return int(raw) if raw is not None else default


def _bool(name: str, default: bool) -> bool:
    raw = _env(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _list(name: str, default: List[str]) -> List[str]:
    raw = _env(name)
    if raw is None:
        return list(default)
    return [x.strip() for x in raw.split(",") if x.strip()]


def _webhook_urls() -> List[str]:
    """收集企业微信 webhook：WECOM_WEBHOOK_URL / WECOM_WEBHOOK_URL_2 / WECOM_WEBHOOK_URLS
    （逗号分隔）三处去重合并、保序。全部留空则不推送、只打日志。
    """
    urls: List[str] = []
    for name in ("WECOM_WEBHOOK_URL", "WECOM_WEBHOOK_URL_2"):
        v = _env(name)
        if v:
            urls.append(v)
    urls.extend(_list("WECOM_WEBHOOK_URLS", []))
    return list(dict.fromkeys(urls))  # 去重且保序


@dataclass(frozen=True)
class SftpSettings:
    """实况 10 分钟站点快照的 SFTP 数据源（与雷达同机时可用）。"""
    host: str
    port: int
    user: str
    password: str
    base_dir: str


@dataclass(frozen=True)
class Obs10Settings:
    """地面站点 10 分钟实况数据源配置。

    实况文件为全省站点快照，文件名时间戳为 UTC，逐 10 分钟一份。10 分钟降水量固定取
    「10分钟累积降水量(修正)」列，风速固定取「最大瞬时风速」列。
    """
    enabled: bool
    source_kind: str                # local（开发/测试） 或 sftp（生产，与雷达同机）
    local_base_dir: str
    path_template: str              # 占位符 {Y} {m} {d} {Ym} {ymd} {HH} {MM} {ymdHM}，基于 UTC 渲染
    step_minutes: int                # 逐文件时间间隔（分钟）
    max_lookback_minutes: int        # 扫描"最新文件"时的回退查找上限（分钟）
    gust_column: str                 # 运维临时覆盖风速列名，空则固定用「最大瞬时风速」
    rain10_column: str               # 运维临时覆盖10分钟降水量列名，空则固定用「10分钟累积降水量(修正)」
    # 触发门槛
    rain10_trigger_mm: float         # 市域内任意站点 10 分钟降水量 >= 此值即触发推送
    gust_trigger_level: int          # 市域最大实况阵风 >= 此蒲福风级才在文案中附加"已出现xx级阵风"
    # 滚动1小时累计降水（当前+前5个10分钟文件）按下列三档统计达标站数（见 obs_hourly.py）；
    # 是否推送仍只看 rain10_trigger_mm。
    rain1h_tier1_mm: float
    rain1h_tier2_mm: float
    rain1h_tier3_mm: float


@dataclass(frozen=True)
class FengcheSettings:
    """风掣 AI 预报数据源配置（未来 1 小时降水 tp + 阵风 gs 网格）。"""
    enabled: bool
    source_kind: str
    local_base_dir: str
    host: str
    port: int
    user: str
    password: str
    base_dir: str
    path_template: str
    max_lookback_hours: int
    timeout: int
    encoding: str
    boundary_minute: int             # 「逐小时为界」分界分钟数，与雷达推送保持一致(30)
    wait_minutes: int                # 等待风掣就绪的超时分钟数，0 表示不等待


@dataclass(frozen=True)
class ArchiveSettings:
    """推送文案本地归档配置。目录经 docker-compose 挂到宿主机供其它系统取用，与推送解耦。"""
    enabled: bool
    output_dir: str          # 归档目录（容器内路径）
    max_keep: int            # 最多保留的 txt 数量，超出按最旧优先清理；<=0 不清理


@dataclass(frozen=True)
class WarnThresholds:
    """预警信号判定阈值。预报法与实况法按区县取 OR，任一法达标即可（见 warn_calc.py）。"""
    # 暴雨预警（预报法）：区县未来 1 小时累加降水量（mm）
    # 相对国标 50/75/100 下移 10mm：可达 40/65/90 建议黄/橙/红。
    rainstorm_yellow_mm: float = 40.0
    rainstorm_orange_mm: float = 65.0
    rainstorm_red_mm: float = 90.0
    # 暴雨预警（实况法）：区县过去 1 小时实况累计降水量（mm），独立配置
    realtime_rainstorm_yellow_mm: float = 40.0
    realtime_rainstorm_orange_mm: float = 65.0
    realtime_rainstorm_red_mm: float = 90.0
    # 强对流预警：同一区县 累加降水 >= conv_rain_min_mm 且 阵风 >= 对应风速档；
    # 预报法与实况法共用同一套阈值。
    conv_rain_min_mm: float = 20.0
    conv_gust_yellow_ms: float = 17.2   # 8 级
    conv_gust_orange_ms: float = 24.5   # 10 级
    conv_gust_red_ms: float = 32.7      # 12 级


@dataclass(frozen=True)
class ProvinceWarningSettings:
    """全国预警信息公网接口配置（周边预警信号发布情况用）。"""
    enabled: bool
    api_url: str
    timeout: int
    cities: List[str] = field(
        default_factory=lambda: [
            "常州", "无锡", "泰州", "南通", "苏州", "湖州", "嘉兴", "上海",
        ]
    )


@dataclass(frozen=True)
class Settings:
    timezone: str
    scan_interval_sec: int
    state_dir: str

    wecom_webhook_urls: List[str]   # 支持同时配置多个 webhook（比如同时推两个不同的群）

    sftp: Optional[SftpSettings]
    obs10: Obs10Settings
    fengche: FengcheSettings
    warn: WarnThresholds
    province: ProvinceWarningSettings
    archive: ArchiveSettings


def load_settings() -> Settings:
    sftp: Optional[SftpSettings] = None
    if (_env("OBS10_SOURCE", "local") or "local").lower() == "sftp":
        sftp = SftpSettings(
            host=_env("SFTP_HOST", "10.127.13.190") or "10.127.13.190",
            port=_int("SFTP_PORT", 22),
            user=_env("SFTP_USER", "root") or "root",
            password=_env("SFTP_PASSWORD", "") or "",
            base_dir=_env("SFTP_OBS_BASE_DIR", "/bigdata/data/aws/processed")
            or "/bigdata/data/aws/processed",
        )

    obs10 = Obs10Settings(
        enabled=_bool("OBS10_ENABLED", True),
        source_kind=(_env("OBS10_SOURCE", "local") or "local").lower(),
        local_base_dir=_env(
            "OBS10_LOCAL_BASE_DIR", str(BASE_DIR / "data_samples" / "processed")
        ) or str(BASE_DIR / "data_samples" / "processed"),
        path_template=_env("OBS10_PATH_TEMPLATE", "{Y}/{m}/{d}/PROCESSED_{ymdHM}.xlsx")
        or "{Y}/{m}/{d}/PROCESSED_{ymdHM}.xlsx",
        step_minutes=_int("OBS10_STEP_MINUTES", 10),
        max_lookback_minutes=_int("OBS10_MAX_LOOKBACK_MINUTES", 30),
        gust_column=_env("OBS10_GUST_COLUMN", "") or "",
        rain10_column=_env("OBS10_RAIN10_COLUMN", "") or "",
        rain10_trigger_mm=_float("RAIN10_TRIGGER_MM", 10.0),
        gust_trigger_level=_int("GUST_TRIGGER_LEVEL", 7),
        rain1h_tier1_mm=_float("RAIN1H_TIER1_MM", 50.0),
        rain1h_tier2_mm=_float("RAIN1H_TIER2_MM", 70.0),
        rain1h_tier3_mm=_float("RAIN1H_TIER3_MM", 90.0),
    )

    fengche = FengcheSettings(
        enabled=_bool("FENGCHE_ENABLED", True),
        source_kind=(_env("FENGCHE_SOURCE", "local") or "local").lower(),
        local_base_dir=_env("FENGCHE_LOCAL_BASE_DIR", "/bigdata/fengche-suzhou")
        or "/bigdata/fengche-suzhou",
        host=_env("FENGCHE_FTP_HOST", "10.127.13.197") or "10.127.13.197",
        port=_int("FENGCHE_FTP_PORT", 2123),
        user=_env("FENGCHE_FTP_USER", "fengche") or "fengche",
        password=_env("FENGCHE_FTP_PASSWORD", "") or "",
        base_dir=_env("FENGCHE_FTP_BASE_DIR", "/") or "/",
        path_template=_env("FENGCHE_PATH_TEMPLATE", "{Y}/{Ym}/{ymd}/{ymd}T{HH}.nc")
        or "{Y}/{Ym}/{ymd}/{ymd}T{HH}.nc",
        max_lookback_hours=_int("FENGCHE_MAX_LOOKBACK_HOURS", 24),
        timeout=_int("FENGCHE_FTP_TIMEOUT_SEC", 30),
        encoding=_env("FENGCHE_FTP_ENCODING", "utf-8") or "utf-8",
        boundary_minute=_int("FENGCHE_BOUNDARY_MINUTE", 30),
        wait_minutes=_int("FENGCHE_WAIT_MINUTES", 15),
    )

    warn = WarnThresholds(
        rainstorm_yellow_mm=_float("RAINSTORM_YELLOW_MM", 40.0),
        rainstorm_orange_mm=_float("RAINSTORM_ORANGE_MM", 65.0),
        rainstorm_red_mm=_float("RAINSTORM_RED_MM", 90.0),
        realtime_rainstorm_yellow_mm=_float("REALTIME_RAINSTORM_YELLOW_MM", 40.0),
        realtime_rainstorm_orange_mm=_float("REALTIME_RAINSTORM_ORANGE_MM", 65.0),
        realtime_rainstorm_red_mm=_float("REALTIME_RAINSTORM_RED_MM", 90.0),
        conv_rain_min_mm=_float("CONV_RAIN_MIN_MM", 20.0),
        conv_gust_yellow_ms=_float("CONV_GUST_YELLOW_MS", 17.2),
        conv_gust_orange_ms=_float("CONV_GUST_ORANGE_MS", 24.5),
        conv_gust_red_ms=_float("CONV_GUST_RED_MS", 32.7),
    )

    province = ProvinceWarningSettings(
        enabled=_bool("PROVINCE_WARNING_ENABLED", True),
        api_url=_env(
            "PROVINCE_WARNING_API_URL",
            "https://weather.cma.cn/api/map/alarm",
        ) or "",
        timeout=_int("PROVINCE_WARNING_TIMEOUT_SEC", 15),
        cities=_list(
            "PROVINCE_WARNING_CITIES",
            ["常州", "无锡", "泰州", "南通", "苏州", "湖州", "嘉兴", "上海"],
        ),
    )

    archive = ArchiveSettings(
        enabled=_bool("ARCHIVE_ENABLED", True),
        output_dir=_env("ARCHIVE_OUTPUT_DIR", "/app/output/product")
        or "/app/output/product",
        max_keep=_int("ARCHIVE_MAX_KEEP", 1000),
    )

    return Settings(
        timezone=_env("DEFAULT_TIMEZONE", "Asia/Shanghai") or "Asia/Shanghai",
        scan_interval_sec=_int("SCAN_INTERVAL_SEC", 60),
        state_dir=_env("STATE_DIR", str(BASE_DIR / "state")) or str(BASE_DIR / "state"),
        wecom_webhook_urls=_webhook_urls(),
        sftp=sftp,
        obs10=obs10,
        fengche=fengche,
        warn=warn,
        province=province,
        archive=archive,
    )
