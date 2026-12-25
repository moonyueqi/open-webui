"""配置加载：从环境变量构造 DataSource 和服务参数。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional

from dotenv import load_dotenv

from .datasource import DataSource, LocalDataSource, FtpDataSource
from .forecast_finder import DEFAULT_ISSUE_HOUR, DEFAULT_PATH_TEMPLATE, FTP_PATH_TEMPLATE


load_dotenv()


@dataclass(frozen=True)
class Settings:
    data_source_kind: str
    timezone: str
    max_lookback_days: int
    issue_hour: int
    host: str
    port: int
    path_template: str


def _env(name: str, default: Optional[str] = None) -> Optional[str]:
    v = os.environ.get(name)
    if v is None or v == "":
        return default
    return v


def load_settings() -> Settings:
    kind = _env("DATA_SOURCE", "local").lower()
    # 默认路径模板：本地是平铺 GRID_..._{range}.nc；FTP 是按 年/年月/年月日 三层分层
    # （2026-07-31 用 js_source 账号登录 FTP 实测确认的目录结构）。
    default_template = FTP_PATH_TEMPLATE if kind == "ftp" else DEFAULT_PATH_TEMPLATE
    return Settings(
        data_source_kind=kind,
        timezone=_env("DEFAULT_TIMEZONE", "Asia/Shanghai"),
        max_lookback_days=int(_env("MAX_LOOKBACK_DAYS", "3")),
        issue_hour=int(_env("ISSUE_HOUR", str(DEFAULT_ISSUE_HOUR))),
        host=_env("HOST", "0.0.0.0"),
        port=int(_env("PORT", "8767")),
        path_template=_env("PATH_TEMPLATE", default_template),
    )


def build_datasource(settings: Optional[Settings] = None) -> DataSource:
    """根据环境变量构造 DataSource 实例。"""
    s = settings or load_settings()
    if s.data_source_kind == "ftp":
        host = _env("FTP_HOST")
        if not host:
            raise RuntimeError("DATA_SOURCE=ftp 但 FTP_HOST 未配置")
        return FtpDataSource(
            host=host,
            port=int(_env("FTP_PORT", "21")),
            user=_env("FTP_USER", "anonymous"),
            password=_env("FTP_PASSWORD", ""),
            base_dir=_env("FTP_BASE_DIR", "/"),
            timeout=int(_env("FTP_TIMEOUT", "120")),
        )
    # 本地开发默认指向仓库共享的 sz_tools/data_samples/AGSZ/
    # __file__ = sz_tools/agsz/tool_server/app/config.py
    #   dirname -> .../app -> .../tool_server -> .../agsz -> .../sz_tools（共 4 层）
    _app_dir = os.path.dirname(os.path.abspath(__file__))
    _sz_tools_dir = os.path.dirname(os.path.dirname(os.path.dirname(_app_dir)))
    _default_base = os.path.join(_sz_tools_dir, "data_samples", "AGSZ")
    base_dir = _env("LOCAL_BASE_DIR", _default_base)
    return LocalDataSource(base_dir=base_dir)
