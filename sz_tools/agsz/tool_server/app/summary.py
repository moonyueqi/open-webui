"""根据 AGSZ 预报数据生成中文摘要文案。"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from .var_meta import WW_CODE_TABLE_NOTE, WW_IMPACT_LEVEL, ww_label


def _safe_values(forecast: List[Dict[str, Any]], var: str) -> List[float]:
    out = []
    for row in forecast:
        v = row.get("values", {}).get(var)
        if isinstance(v, (int, float)):
            out.append(float(v))
    return out


def _precip_hint(total: float) -> str:
    if total < 0.1:
        return "几乎无降水"
    if total < 5:
        return "有少量降水"
    if total < 15:
        return "有中等降水"
    if total < 50:
        return "有较强降水"
    return "有强降水，注意防范"


def _wind_hint(ws_max: float) -> str:
    if ws_max < 3.4:
        return "风力较弱"
    if ws_max < 8.0:
        return "风力适中"
    if ws_max < 13.9:
        return "风力较大，注意防风"
    return "风力强劲，请注意防范大风影响"


def _target_row_phrase(row: Dict[str, Any]) -> str:
    values = row.get("values", {}) or {}
    lead = row.get("lead_hour")
    valid_time = row.get("valid_time", "")
    parts: List[str] = []
    if isinstance(values.get("t2m"), (int, float)):
        parts.append(f"气温约 {values['t2m']:.1f}℃")
    if isinstance(values.get("rh2m"), (int, float)):
        parts.append(f"相对湿度约 {values['rh2m']:.0f}%")
    ws = values.get("ws")
    if isinstance(ws, (int, float)):
        parts.append(f"10米风速约 {ws:.1f} m/s")
    tp = values.get("tp")
    if isinstance(tp, (int, float)):
        parts.append("基本无降水" if tp < 0.1 else f"降水量约 {tp:.1f} mm")
    ww = values.get("ww")
    label = row.get("ww_label") or ww_label(ww)
    if label:
        parts.append(f"天气现象：{label}")
    detail = "，".join(parts) if parts else "无可用要素"
    return f"目标时刻（lead={lead}h，{valid_time}）：{detail}。"


def build_summary(
    location_name: Optional[str],
    grid_point: Dict[str, Any],
    issue_time_iso: str,
    resolution: str,
    step_hours: int,
    forecast: List[Dict[str, Any]],
    coverage: Dict[str, list],
    period_summary: Optional[Dict[str, Any]] = None,
    target_row: Optional[Dict[str, Any]] = None,
) -> str:
    place = location_name or "查询点"
    glat = grid_point.get("lat")
    glon = grid_point.get("lon")
    dist = grid_point.get("distance_km")

    lines: List[str] = []
    if target_row is not None:
        lines.append(f"{place}（{_target_row_phrase(target_row)}）")

    res_desc = "逐1小时（0~72小时）" if resolution == "hourly" else "逐3小时（0~240小时）"
    lines.append(
        f"{place}（最近格点 {glat:.2f}°N, {glon:.2f}°E，距查询点约 {dist:.2f} km）"
        f"AGSZ 网格预报：起报时刻 {issue_time_iso}（每天08时起报一次），本次返回 {len(forecast)} 个时次，"
        f"分辨率 {res_desc}。"
    )

    t2m_vals = _safe_values(forecast, "t2m")
    if t2m_vals:
        lines.append(f"气温区间 {min(t2m_vals):.1f}~{max(t2m_vals):.1f}℃。")

    ws_vals = _safe_values(forecast, "ws")
    if ws_vals:
        lines.append(f"10米风速最大 {max(ws_vals):.1f} m/s。{_wind_hint(max(ws_vals))}。")

    tp_vals = _safe_values(forecast, "tp")
    if tp_vals:
        total = sum(tp_vals)
        unit_hint = "1小时" if resolution == "hourly" else "3小时"
        lines.append(
            f"累计降水量约 {total:.1f} mm（各时次为过去{unit_hint}降水量之和）。{_precip_hint(total)}。"
        )

    cloud_vals = _safe_values(forecast, "cloud")
    if cloud_vals:
        lines.append(f"总云量区间 {min(cloud_vals):.0f}~{max(cloud_vals):.0f}%。")

    # 天气现象直接用主序列的 ww（已按 QX/T 740 官方标准表确认），不用 ww12——
    # ww12 是提交国家局做「城镇报 vs 网格」一致性检验用的内部字段，地市业务不使用。
    ww_pairs: List[tuple] = []
    for row in forecast:
        code = row.get("values", {}).get("ww")
        label = row.get("ww_label")
        if label:
            ww_pairs.append((code, label))
    if ww_pairs:
        labels_seen = list(dict.fromkeys(lbl for _, lbl in ww_pairs))  # 去重保序
        worst_code, worst_label = min(
            ww_pairs,
            key=lambda cl: WW_IMPACT_LEVEL.get(int(round(cl[0])), 999) if isinstance(cl[0], (int, float)) else 999,
        )
        if len(labels_seen) == 1:
            lines.append(f"天气现象：全程{labels_seen[0]}。")
        else:
            lines.append(f"天气现象：期间出现过{'/'.join(labels_seen)}，其中最显著的是{worst_label}。")
        if any(lbl.startswith("未知编码") for lbl in labels_seen):
            lines.append(WW_CODE_TABLE_NOTE)

    # 降水相态（ptype）：-1无/1降水(雨) 是常态，2混合/3降雪/4冻雨值得单独提醒
    # （已经数据提供方确认编码含义，见 var_meta.PTYPE_CODE_TABLE）。
    ptype_notable_codes = {2, 3, 4}
    ptype_notable_labels: List[str] = []
    for row in forecast:
        code = row.get("values", {}).get("ptype")
        label = row.get("ptype_label")
        if label and isinstance(code, (int, float)) and int(round(code)) in ptype_notable_codes:
            if label not in ptype_notable_labels:
                ptype_notable_labels.append(label)
    if ptype_notable_labels:
        lines.append(f"降水相态提醒：预报期内可能出现{'/'.join(ptype_notable_labels)}，请注意保暖/防滑/防冻。")

    if period_summary:
        tmax_entries = period_summary.get("tmax") or []
        tmin_entries = period_summary.get("tmin") or []
        if tmax_entries and isinstance(tmax_entries, list) and isinstance(tmax_entries[0], dict) and "value" in tmax_entries[0]:
            first_max = tmax_entries[0].get("value")
            first_min = tmin_entries[0].get("value") if tmin_entries else None
            if first_max is not None:
                s = f"未来第1天（起报后0~24小时）预计最高气温约 {first_max:.1f}℃"
                if first_min is not None:
                    s += f"，最低气温约 {first_min:.1f}℃"
                lines.append(s + "。")

    # 数据来源只说明模式/单位，不拼具体文件路径——那是给排障用的技术细节
    # （已经在 forecast_source.file_uris 里），不应该出现在给用户看的文案里。
    lines.append("数据来源：AGSZ 网格预报（欧洲中心 EC 模式驱动，江苏省气象局提供）。")
    return " ".join(lines)
