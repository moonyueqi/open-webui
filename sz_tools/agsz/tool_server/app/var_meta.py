"""AGSZ 变量目录：文件命名规则、要素中文名/单位、天气现象编码表。

AGSZ 是江苏省气象局基于 EC（欧洲中心）模式驱动的网格预报，覆盖整个江苏省（约
30.65~35.25°N, 116.2~122.0°E，分辨率约 0.01°）。与风掣（仅苏州一带、逐小时
0~24h）不同，AGSZ 每天只在 08 时（北京时）起报一次，同时提供两套时效：

- "hourly"：0~72 小时，逐 1 小时（源文件后缀 `_000-072.nc`）
- "3h"    ：0~240 小时，逐 3 小时（源文件后缀 `_000-240.nc`）

每个要素是单独的 .nc 文件（不像风掣把所有要素放在一个文件里），命名规则：

    GRID_JSQX_PUBC_{FILE_CODE}_AFJS_000_DT_{ymd}{HH}0000_{RANGE}.nc

例：GRID_JSQX_PUBC_TMP_AFJS_000_DT_20260730080000_000-072.nc
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional


FILE_NAME_TEMPLATE = "GRID_JSQX_PUBC_{code}_AFJS_000_DT_{ymd}{HH}0000_{range}.nc"

RESOLUTIONS: Dict[str, Dict[str, Any]] = {
    "hourly": {"range_suffix": "000-072", "step_hours": 1, "max_lead_hours": 72},
    "3h": {"range_suffix": "000-240", "step_hours": 3, "max_lead_hours": 240},
}


# -----------------------------
# 主序列要素（随 lead_hour 逐步长输出，进 forecast 列表）
# -----------------------------
# file_code / nc_var 可以是字符串（两种分辨率共用同一个文件/变量名），
# 也可以是 {"hourly": ..., "3h": ...} 字典（两种分辨率用不同文件，如 tp）。
CANONICAL_VARS: Dict[str, Dict[str, Any]] = {
    "t2m": {
        "file_code": "TMP", "nc_var": "TMP",
        "label": "2米气温", "unit": "℃",
    },
    "rh2m": {
        "file_code": "RH2M", "nc_var": "RH2M",
        "label": "2米相对湿度", "unit": "%",
    },
    "cloud": {
        "file_code": "ECT", "nc_var": "ECT",
        "label": "总云量", "unit": "%",
    },
    "u10m": {
        "file_code": "EDA", "nc_var": "U",
        "label": "10米U风分量", "unit": "m/s",
    },
    "v10m": {
        "file_code": "EDA", "nc_var": "V",
        "label": "10米V风分量", "unit": "m/s",
    },
    "ws": {
        "derived": "wind_speed",
        "label": "10米风速", "unit": "m/s",
    },
    "wd": {
        "derived": "wind_dir",
        "label": "10米风向", "unit": "°",
    },
    "ptype": {
        "file_code": "PPH", "nc_var": "PTYPE",
        "label": "降水相态代码", "unit": "",
        "note": "编码含义已经数据提供方确认（详见 PTYPE_CODE_TABLE）：-1无 1降水 2混合 3降雪 4冻雨。",
    },
    "ww": {
        "file_code": "WW", "nc_var": "WW",
        "label": "天气现象代码", "unit": "",
        "note": "编码含义已按 QX/T 740《基于网格预报的城镇预报生成规范 天气现象》官方标准表核对确认（详见 WW_CODE_TABLE）；未在该表中出现的代码会返回“未知编码(x)”。",
    },
    "tp": {
        "file_code": {"hourly": "TP1H", "3h": "TP3H"},
        "nc_var": {"hourly": "TP1H", "3h": "TP3H"},
        "label": "降水量", "unit": "mm",
        "note": "逐小时分辨率下为过去1小时降水量；逐3小时分辨率下为过去3小时降水量，具体见 forecast_source.precip_interval_hours。",
    },
}

DEFAULT_VARIABLES: List[str] = [
    "t2m", "tp", "rh2m", "cloud", "ws", "wd", "u10m", "v10m", "ptype", "ww",
]


# -----------------------------
# 附加周期要素（步长与主序列不同，单独放 period_summary，仅 3h 分辨率下可用）
#
# 注：原本这里还有个 ww12（12小时天气现象代码），数据提供方确认它是提交国家局做
# 「城镇预报 vs 网格预报」一致性检验用的内部字段，地市业务不使用——已整个移除
# （包括对应的 .nc 文件同步、解析、拆分逻辑）。天气现象统一用主序列的 ww（逐3小时）。
# -----------------------------
PERIOD_VARS: Dict[str, Dict[str, Any]] = {
    "tmax": {
        "file_code": "TMAX", "nc_var": "TMAX",
        "label": "日最高气温", "unit": "℃", "period_hours": 24,
    },
    "tmin": {
        "file_code": "TMIN", "nc_var": "TMIN",
        "label": "日最低气温", "unit": "℃", "period_hours": 24,
    },
}

PERIOD_DEFAULT_VARIABLES: List[str] = ["tmax", "tmin"]


# -----------------------------
# 天气现象编码表
#
# 已依据 QX/T 740-2024《基于网格预报的城镇预报生成规范 天气现象》官方标准表
# （数据提供方直接提供的表格截图）核对确认，只收录截图里出现过的代码；未出现的
# 代码（比如样本之外的取值）会在 ww_label() 里返回“未知编码(x)”，不会瞎编。
# 表里同时给了“影响级”（数值越小影响越大，1=特大暴雨/特大暴雪，31=晴天），
# 供需要按严重程度排序/筛选时使用，当前工具还没用上，先记录着。
# -----------------------------
WW_CODE_TABLE: Dict[int, str] = {
    0: "晴", 1: "多云", 2: "阴",
    4: "雷阵雨", 5: "雷阵雨并伴有冰雹", 6: "雨夹雪",
    7: "小雨", 8: "中雨", 9: "大雨", 10: "暴雨", 11: "大暴雨", 12: "特大暴雨",
    14: "小雪", 15: "中雪", 16: "大雪", 17: "暴雪",
    19: "冻雨",
    36: "大暴雪", 37: "特大暴雪",
}

# 与 WW_CODE_TABLE 一一对应的“影响级”（数值越小越严重）。
WW_IMPACT_LEVEL: Dict[int, int] = {
    0: 31, 1: 30, 2: 29,
    4: 22, 5: 7, 6: 20,
    7: 26, 8: 21, 9: 10, 10: 6, 11: 5, 12: 1,
    14: 19, 15: 9, 16: 8, 17: 4,
    19: 11,
    36: 3, 37: 2,
}

WW_CODE_TABLE_NOTE = (
    "天气现象编码已依据 QX/T 740《基于网格预报的城镇预报生成规范 天气现象》官方"
    "标准表核对确认；未收录的代码会显示“未知编码(x)”，不代表数据异常，只是该代码"
    "暂未在我们拿到的标准表范围内（可能属于雾/沙尘等其它现象分类表）。"
)


# -----------------------------
# 降水相态代码表（PTYPE，PPH 文件）
#
# 已向数据提供方确认：共5个值，-1=无降水，1=降水（液态/雨），2=混合降水，
# 3=降雪，4=冻雨。此前在7月样例数据里做过交叉验证（跟 TP1H 逐格点对比），
# -1/1 与"有无降水"100%对应，与该官方定义完全吻合。
# -----------------------------
PTYPE_CODE_TABLE: Dict[int, str] = {
    -1: "无降水", 1: "降水", 2: "混合降水", 3: "降雪", 4: "冻雨",
}


def ww_label(code: Optional[float]) -> Optional[str]:
    if code is None:
        return None
    try:
        c = int(round(float(code)))
    except (TypeError, ValueError):
        return None
    return WW_CODE_TABLE.get(c, f"未知编码({c})")


def ptype_label(code: Optional[float]) -> Optional[str]:
    if code is None:
        return None
    try:
        c = int(round(float(code)))
    except (TypeError, ValueError):
        return None
    return PTYPE_CODE_TABLE.get(c, f"未知编码({c})")


def file_code_for(var_key: str, catalog: Dict[str, Dict[str, Any]], resolution: str) -> Optional[str]:
    meta = catalog.get(var_key)
    if not meta or "file_code" not in meta:
        return None
    fc = meta["file_code"]
    if isinstance(fc, dict):
        return fc.get(resolution)
    return fc


def nc_var_for(var_key: str, catalog: Dict[str, Dict[str, Any]], resolution: str) -> Optional[str]:
    meta = catalog.get(var_key)
    if not meta or "nc_var" not in meta:
        return None
    nv = meta["nc_var"]
    if isinstance(nv, dict):
        return nv.get(resolution)
    return nv


def labels_for(var_keys: List[str], catalog: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, str]]:
    out: Dict[str, Dict[str, str]] = {}
    for v in var_keys:
        meta = catalog.get(v)
        if meta:
            entry = {"label": meta["label"], "unit": meta["unit"]}
            if meta.get("note"):
                entry["note"] = meta["note"]
            out[v] = entry
        else:
            out[v] = {"label": v, "unit": ""}
    return out


def unknown_variables(requested: List[str], catalog: Dict[str, Dict[str, Any]]) -> List[str]:
    return [v for v in requested if v not in catalog]
