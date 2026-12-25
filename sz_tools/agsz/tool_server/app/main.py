"""FastAPI 应用：暴露 /agsz_forecast 端点供 Open WebUI Tool Server 调用。"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import __version__
from .config import build_datasource, load_settings
from .datasource import DataSource
from .forecast_finder import find_latest_batch
from .nc_reader import read_forecast
from .summary import build_summary
from .var_meta import (
    CANONICAL_VARS,
    PERIOD_VARS,
    PTYPE_CODE_TABLE,
    RESOLUTIONS,
    WW_CODE_TABLE,
    labels_for,
)


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s - %(message)s",
)
log = logging.getLogger("agsz_tool_server")


SETTINGS = load_settings()
DATASOURCE: DataSource = build_datasource(SETTINGS)

VAR_HINT = ", ".join(CANONICAL_VARS.keys())
PERIOD_VAR_HINT = ", ".join(PERIOD_VARS.keys())


API_DESCRIPTION = f"""
AGSZ 网格预报查询工具。数据源为江苏省气象局基于 EC（欧洲中心）模式驱动的网格预报，
覆盖整个江苏省（约 30.65~35.25°N, 116.2~122.0°E，分辨率约 1km），**每天只在 08:00
（北京时）起报一次**。提供两套时效/分辨率：

- 0~72 小时，逐 1 小时（resolution=hourly）
- 0~240 小时，逐 3 小时（resolution=3h）

默认按 `hours` 自动选择：≤72 小时用逐时数据（更精细），>72 小时自动切到逐3小时数据
（覆盖到 240 小时，但精度降为3小时一档）。也可用 `resolution` 参数强制指定。

**重要：本工具不做地理编码**。调用前请先用地理编码工具（例如高德地图 MCP）将地名解析为
WGS84 经纬度（lat / lon），再把数值传给本工具，不要自己猜测坐标。

**覆盖范围**：整个江苏省，比风掣（仅苏州一带）大很多，越界会收到 `out_of_coverage` 错误。

可用要素（variables，省略则返回默认10项）：{VAR_HINT}。其中 `tp` 在逐时分辨率下是过去1小时
降水量，在逐3小时分辨率下是过去3小时降水量。`ww` 是天气现象代码，已按 QX/T 740 官方标准表
核对确认（见 weather_code_table 字段），未在表中出现的代码会显示"未知编码(x)"；`ptype`（降水
相态代码）已经数据提供方确认：-1无降水/1降水/2混合降水/3降雪/4冻雨（见 ptype_code_table 字段），
出现3/4（降雪/冻雨）时请在回复中重点提醒用户。

逐3小时分辨率下额外提供 `period_summary`（period_variables，可选值：{PERIOD_VAR_HINT}，省略则
全返回）：`tmax`/`tmin` 是逐24小时的日最高/最低气温，步长与主序列不同，因此单独放在这个字段里。

用户若问到具体时刻（如"下周三上午8点"），请把目标时刻转成 ISO8601（含时区）传入
`target_time_iso`；超出 240 小时时效会返回 `error=out_of_horizon`，请如实告知用户。
""".strip()


app = FastAPI(
    title="AGSZ Forecast Tool Server",
    version=__version__,
    description=API_DESCRIPTION,
)


class ForecastRequest(BaseModel):
    lat: Optional[float] = Field(None, description="WGS84 纬度（必填）。请先用地理编码工具获取。", ge=-90, le=90)
    lon: Optional[float] = Field(None, description="WGS84 经度（必填）。请先用地理编码工具获取。", ge=-180, le=180)
    location_name: Optional[str] = Field(None, description="可选地名（仅用于展示与摘要文案）。")
    variables: Optional[List[str]] = Field(
        None,
        description=f"可选要素筛选，取值需精确匹配：{VAR_HINT}。省略则返回默认10项。",
    )
    period_variables: Optional[List[str]] = Field(
        None,
        description=f"可选周期要素筛选（仅逐3小时分辨率下生效），取值：{PERIOD_VAR_HINT}。省略则全返回。",
    )
    hours: Optional[int] = Field(
        None, ge=1, le=240,
        description="可选，期望覆盖的预报小时数（1~240）。≤72 用逐时数据，>72 自动切到逐3小时数据。省略默认72（逐时）。",
    )
    resolution: Optional[Literal["auto", "hourly", "3h"]] = Field(
        "auto",
        description="可选，强制指定分辨率：hourly（0~72逐时）或 3h（0~240逐3小时）。默认 auto 按 hours/目标时刻自动判断。",
    )
    target_time_iso: Optional[str] = Field(
        None,
        description="可选；查询具体时刻天气时填这里（ISO8601 本地时间，例 2026-08-05T08:00:00+08:00）。超出240小时时效返回 out_of_horizon。",
    )
    target_lead_hours: Optional[int] = Field(
        None, ge=1,
        description="可选；与 target_time_iso 二选一，表示相对当前请求时刻的未来第几小时（≥1）。",
    )
    request_time_iso: Optional[str] = Field(
        None, description="可选 ISO8601 本地时间，仅用于复现/调试；省略则用服务器当前时间。",
    )


def _parse_now(request_time_iso: Optional[str], tz_name: str) -> datetime:
    tz = ZoneInfo(tz_name)
    if request_time_iso:
        try:
            dt = datetime.fromisoformat(request_time_iso)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=f"request_time_iso 不是合法的 ISO8601 字符串：{e}")
        dt = dt.replace(tzinfo=tz) if dt.tzinfo is None else dt.astimezone(tz)
        return dt
    return datetime.now(tz)


def _missing_coords_response(req: ForecastRequest) -> Dict[str, Any]:
    return {
        "error": "missing_coordinates",
        "hint": "缺少必要的经纬度参数。本工具不做地理编码，请先调用地理编码工具将地名解析为 WGS84 lat/lon 后再传入。",
        "query": {"lat": req.lat, "lon": req.lon, "location_name": req.location_name},
    }


def _resolve_target_lead_hour(
    req: ForecastRequest, now_local: datetime, issue_time: datetime, tz_name: str,
) -> Optional[int]:
    """把 target_time_iso / target_lead_hours 换算成相对 issue_time 的 lead hour（未取整到分辨率步长）。"""
    hours_since_issue = (now_local - issue_time).total_seconds() / 3600.0

    if req.target_lead_hours is not None:
        return int(round(req.target_lead_hours + hours_since_issue))

    if req.target_time_iso:
        try:
            t = datetime.fromisoformat(req.target_time_iso)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=f"target_time_iso 不是合法的 ISO8601 字符串：{e}")
        t = t.replace(tzinfo=ZoneInfo(tz_name)) if t.tzinfo is None else t.astimezone(ZoneInfo(tz_name))
        delta_seconds = (t - issue_time).total_seconds()
        return int(round(delta_seconds / 3600))

    return None


def _out_of_horizon_response(
    req: ForecastRequest, now_local: datetime, issue_time_iso: str,
    target_lead: int, resolution: str, max_lead: int, source_files: List[str], days_back: int,
) -> Dict[str, Any]:
    if target_lead <= 0:
        hint = f"查询时刻早于起报时刻（{issue_time_iso}）之前，请查询未来时刻。"
        summary_msg = "查询时刻早于起报时刻，超过预报时效。"
    else:
        hint = (
            f"查询时刻超出 AGSZ 网格预报时效（当前分辨率 {resolution}，最大 {max_lead} 小时；"
            f"请求 lead = {target_lead} 小时）。若目标本就 >72 小时，请确认未超过 240 小时上限；"
            "如需更长时效，请使用其它中长期预报产品。"
        )
        summary_msg = f"超过预报时效。当前分辨率最大支持 {max_lead} 小时，查询时刻位于第 {target_lead} 小时，已超出范围。"
    return {
        "error": "out_of_horizon",
        "hint": hint,
        "resolution": resolution,
        "horizon_hours": max_lead,
        "requested_lead_hour": target_lead,
        "query": {
            "lat": req.lat, "lon": req.lon, "location_name": req.location_name,
            "target_time_iso": req.target_time_iso, "target_lead_hours": req.target_lead_hours,
            "request_time": now_local.isoformat(),
        },
        "forecast_source": {
            "issue_time": issue_time_iso, "file_uris": source_files,
            "fallback_days_back": days_back, "data_source_kind": DATASOURCE.kind,
        },
        "summary": summary_msg,
    }


def _do_forecast(req: ForecastRequest) -> Dict[str, Any]:
    if req.lat is None or req.lon is None:
        return _missing_coords_response(req)

    now_local = _parse_now(req.request_time_iso, SETTINGS.timezone)
    log.info("forecast request lat=%s lon=%s loc=%s now=%s", req.lat, req.lon, req.location_name, now_local.isoformat())

    batch = find_latest_batch(
        DATASOURCE, now_local,
        max_lookback_days=SETTINGS.max_lookback_days,
        path_template=SETTINGS.path_template,
        issue_hour=SETTINGS.issue_hour,
    )
    if batch is None:
        raise HTTPException(
            status_code=404,
            detail={
                "error": "no_forecast_available",
                "hint": f"在最近 {SETTINGS.max_lookback_days} 天内未找到任何 AGSZ 起报批次。请稍后重试或检查上游数据是否就绪。",
                "search_window_days": SETTINGS.max_lookback_days,
                "now": now_local.isoformat(),
            },
        )
    issue_time = batch.issue_time

    # 先算出未取整的目标 lead（用于决定分辨率），分辨率确定后再按步长取整
    raw_target_lead = _resolve_target_lead_hour(req, now_local, issue_time, SETTINGS.timezone)

    resolution = req.resolution or "auto"
    if resolution == "auto":
        candidates = [h for h in (req.hours, raw_target_lead) if h is not None and h > 0]
        effective_horizon = max(candidates) if candidates else 72
        resolution = "hourly" if effective_horizon <= 72 else "3h"

    max_lead = RESOLUTIONS[resolution]["max_lead_hours"]
    step_hours = RESOLUTIONS[resolution]["step_hours"]

    target_lead: Optional[int] = None
    if raw_target_lead is not None:
        if raw_target_lead <= 0:
            # 目标时刻早于/等于起报时刻，直接透传，交给下面的 out_of_horizon 判断
            target_lead = raw_target_lead
        elif step_hours > 1:
            target_lead = int(round(raw_target_lead / step_hours)) * step_hours
            if target_lead <= 0:
                target_lead = step_hours
        else:
            target_lead = raw_target_lead

    try:
        parsed = read_forecast(
            DATASOURCE, issue_time, resolution, SETTINGS.path_template,
            lat=req.lat, lon=req.lon, variables=req.variables,
            period_variables=req.period_variables, max_hours=None,
        )
    except Exception as e:
        log.exception(".nc parse failed: %s", e)
        raise HTTPException(status_code=500, detail={"error": "nc_parse_failed", "hint": "NetCDF 文件解析失败。", "detail": str(e)})

    if parsed.get("error") == "unknown_variables":
        return {
            "error": "unknown_variables",
            "hint": f"请求的要素 {parsed.get('variables_not_found')} 均未被识别，可用要素为：{VAR_HINT}。",
            "requested_variables": req.variables,
            "available_variables": list(CANONICAL_VARS.keys()),
            "query": {"lat": req.lat, "lon": req.lon, "location_name": req.location_name},
        }

    source_files: List[str] = parsed.get("source_files", [])

    if parsed.get("out_of_coverage"):
        coverage = parsed["coverage"]
        return {
            "error": "out_of_coverage",
            "hint": (
                f"查询点超出预报覆盖范围。本预报覆盖整个江苏省"
                f"（{coverage['lat'][0]:.2f}~{coverage['lat'][1]:.2f}°N, {coverage['lon'][0]:.2f}~{coverage['lon'][1]:.2f}°E）。"
                "请改查江苏省内的地点。"
            ),
            "coverage": coverage,
            "query": {"lat": req.lat, "lon": req.lon, "location_name": req.location_name},
            "forecast_source": {"issue_time": issue_time.isoformat(), "file_uris": source_files, "fallback_days_back": batch.days_back},
        }

    if target_lead is not None and (target_lead <= 0 or target_lead > max_lead):
        return _out_of_horizon_response(
            req, now_local, parsed["issue_time"], target_lead, resolution, max_lead, source_files, batch.days_back,
        )

    full_forecast: List[Dict[str, Any]] = parsed["forecast"]
    target_row: Optional[Dict[str, Any]] = None
    if target_lead is not None:
        for row in full_forecast:
            if int(row.get("lead_hour", -1)) == target_lead:
                target_row = row
                break

    default_hours = req.hours if req.hours else max_lead
    forecast = [r for r in full_forecast if r["lead_hour"] <= default_hours]

    period_summary = parsed.get("period_summary")

    summary = build_summary(
        location_name=req.location_name,
        grid_point=parsed["grid_point"],
        issue_time_iso=parsed["issue_time"],
        resolution=resolution,
        step_hours=step_hours,
        forecast=forecast,
        coverage=parsed["coverage"],
        period_summary=period_summary,
        target_row=target_row,
    )

    resp: Dict[str, Any] = {
        "query": {
            "lat": req.lat, "lon": req.lon, "location_name": req.location_name,
            "request_time": now_local.isoformat(),
            "target_time_iso": req.target_time_iso, "target_lead_hours": req.target_lead_hours,
        },
        "forecast_source": {
            "issue_time": parsed["issue_time"],
            "resolution": resolution,
            "step_hours": step_hours,
            "horizon_hours": max_lead,
            "file_uris": source_files,
            "fallback_days_back": batch.days_back,
            "data_source_kind": DATASOURCE.kind,
        },
        "grid_point": parsed["grid_point"],
        "coverage": parsed["coverage"],
        "available_variables": parsed["available_variables"],
        "returned_variables": parsed["returned_variables"],
        "variables_not_found": parsed.get("variables_not_found", []),
        "labels": labels_for(parsed["returned_variables"], CANONICAL_VARS),
        "weather_code_table": WW_CODE_TABLE if "ww" in parsed["returned_variables"] else None,
        "ptype_code_table": PTYPE_CODE_TABLE if "ptype" in parsed["returned_variables"] else None,
        "step_interpretation": parsed["step_interpretation"],
        "forecast": forecast,
        "period_summary": period_summary,
        "summary": summary,
    }
    if target_row is not None:
        resp["target_forecast"] = target_row
    return resp


@app.get("/health", summary="健康检查", tags=["agsz_meta"])
def health() -> Dict[str, Any]:
    return {
        "status": "ok", "version": __version__,
        "data_source": DATASOURCE.kind, "timezone": SETTINGS.timezone,
        "issue_hour": SETTINGS.issue_hour,
    }


@app.post(
    "/agsz_forecast",
    summary="查询指定经纬度的 AGSZ 网格预报（0~72小时逐时 / 0~240小时逐3小时）",
    description="传入 WGS84 经纬度，返回 AGSZ 网格预报（江苏省气象局，EC模式驱动，每天08时起报一次）。",
    tags=["agsz_forecast"],
)
def forecast_post(req: ForecastRequest) -> JSONResponse:
    return JSONResponse(_do_forecast(req))


@app.get(
    "/agsz_forecast",
    summary="查询指定经纬度的 AGSZ 网格预报（GET 形式）",
    description="GET 形式，便于浏览器或 curl 测试。语义同 POST /agsz_forecast。",
    tags=["agsz_forecast"],
)
def forecast_get(
    lat: Optional[float] = Query(None, ge=-90, le=90, description="WGS84 纬度"),
    lon: Optional[float] = Query(None, ge=-180, le=180, description="WGS84 经度"),
    location_name: Optional[str] = Query(None, description="地名，仅用于展示"),
    variables: Optional[str] = Query(None, description=f"逗号分隔的要素列表，取值：{VAR_HINT}。省略则返回默认10项。"),
    period_variables: Optional[str] = Query(
        None,
        description=f"逗号分隔的周期要素列表，取值：{PERIOD_VAR_HINT}。省略则全返回。",
    ),
    hours: Optional[int] = Query(None, ge=1, le=240, description="期望覆盖的预报小时数（1~240）。"),
    resolution: Optional[Literal["auto", "hourly", "3h"]] = Query("auto", description="hourly / 3h / auto。"),
    target_time_iso: Optional[str] = Query(None, description="查询具体时刻天气（ISO8601 本地时间）。"),
    target_lead_hours: Optional[int] = Query(None, ge=1, description="未来第几小时（≥1），与 target_time_iso 二选一。"),
    request_time_iso: Optional[str] = Query(None, description="ISO8601 本地时间，调试用。"),
) -> JSONResponse:
    req = ForecastRequest(
        lat=lat, lon=lon, location_name=location_name,
        variables=[v.strip() for v in variables.split(",") if v.strip()] if variables else None,
        period_variables=[v.strip() for v in period_variables.split(",") if v.strip()] if period_variables else None,
        hours=hours, resolution=resolution,
        target_time_iso=target_time_iso, target_lead_hours=target_lead_hours,
        request_time_iso=request_time_iso,
    )
    return JSONResponse(_do_forecast(req))
