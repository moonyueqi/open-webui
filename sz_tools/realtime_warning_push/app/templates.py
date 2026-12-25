"""推送文案拼装：「过去10分钟实况告警」「过去1小时实况告警」「预警信号建议」
「预警信号发布情况」四个「▶」段落。

实况部分按区县汇总（全市最值 + 分区县最强站/达标站数），每区县固定一行，
避免逐站列举导致文案刷屏。
"""

from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from .obs_hourly import HourlyGustSummary, HourlyRainSummary
from .obs_trigger import StationHit, TriggerResult, wind_to_level
from .province_warning import ProvinceWarning, format_province_body
from .warn_calc import WarnResult, level_color_text


def _fmt_time(dt: datetime) -> str:
    return f"{dt.year}年{dt.month}月{dt.day}日{dt.strftime('%H:%M')}"


def _station_label(name: str) -> str:
    """站名统一带「站」后缀；本身已带的（如"七浦塘站"）不重复追加。"""
    return name if name.endswith("站") else f"{name}站"


def _group_gust_by_level(stations: List[StationHit]) -> List[tuple]:
    """阵风按蒲福风级分组合并站点（stations 已按数值降序，同风级天然连续）。"""
    groups: List[tuple] = []
    for hit in stations:
        lvl = wind_to_level(hit.value)
        if groups and groups[-1][0] == lvl:
            groups[-1][1].append(hit.name)
        else:
            groups.append((lvl, [hit.name]))
    return groups


def _rain_summary_lines(hourly: HourlyRainSummary) -> List[str]:
    """「🌧️ 降水」段：全市最大雨强一行 + 逐区县一行（最强站 + 三档达标站数）。

    口径为滚动1小时累计（见 obs_hourly.py），三档互不排斥；区县范围沿用触发判定列表。
    available=False（窗口数据不足）整段走提示文案；某区县 max_rain1h_mm=None 单独
    提示该区数据不足，不影响其余区县。三档中数量为0的档位不写，三档全0则只保留
    "最大雨强"句。
    """
    if not hourly.available:
        return [
            "🌧️ 降水：过去1小时实况文件不齐"
            "，本次暂不展示1小时统计。"
        ]

    lines: List[str] = []
    if hourly.city_max_rain1h_mm is not None:
        lines.append(
            f"🌧️ 降水：全市最大雨强{hourly.city_max_rain1h_mm:.1f}毫米，"
            f"{hourly.city_top_district}{_station_label(hourly.city_top_station)}"
        )
    else:
        lines.append("🌧️ 降水：本轮触发区县均无站点凑够1小时连续有效数据，暂不展示全市最大雨强。")

    tier1, tier2, tier3 = hourly.tiers
    for d in hourly.districts:
        if d.max_rain1h_mm is None:
            lines.append(f"{d.name}：本轮数据不足，暂无法统计1小时降水量。")
            continue
        tier_parts = [
            f"{c}个站1小时雨量超过{th:.0f}毫米"
            for c, th in zip(d.tier_counts, (tier1, tier2, tier3))
            if c > 0
        ]
        prefix = f"{d.name}：最大雨强{d.max_rain1h_mm:.1f}毫米，{_station_label(d.top_station_name)}。"
        if tier_parts:
            lines.append(prefix + "，".join(tier_parts) + "。")
        else:
            lines.append(prefix)
    return lines


def _rain10_summary_lines(trigger: TriggerResult, rain10_trigger_mm: float) -> List[str]:
    """「过去10分钟实况告警」的降水段：全市最大雨强一行 + 触发区县逐行。

    数据取自触发判定结果（trigger_districts 仅含达标区县，已按区内最大10分钟
    雨强降序）；每区县列最强站 + 达标站数，门槛即触发阈值 rain10_trigger_mm。
    调用方已通过触发判断，trigger_districts 正常非空；防御性处理空列表。
    """
    if not trigger.trigger_districts:
        return []
    top = trigger.trigger_districts[0]
    lines = [
        f"🌧️ 降水：全市最大雨强{top.max_rain10_mm:.1f}毫米，"
        f"{top.name}{_station_label(top.stations[0].name)}"
    ]
    for d in trigger.trigger_districts:
        lines.append(
            f"{d.name}：最大雨强{d.max_rain10_mm:.1f}毫米，{_station_label(d.stations[0].name)}。"
            f"{len(d.stations)}个站10分钟雨量超过{rain10_trigger_mm:.0f}毫米。"
        )
    return lines


def _gust_summary_lines(hourly_gust: HourlyGustSummary) -> List[str]:
    """「💨 风」段：全市最大阵风一行 + 达报告门槛的区县逐行（按风级统计站数）。

    口径为过去1小时最大瞬时阵风（见 obs_hourly.py）。全市最大值不受门槛限制照常
    展示；分区县明细仅列达 gust_trigger_level（默认7级）的区县。available=False
    时整段静默省略（风为附加信息，不设"数据不足"提示）。
    """
    if not hourly_gust.available or hourly_gust.city_max_gust_ms is None:
        return []
    lvl = wind_to_level(hourly_gust.city_max_gust_ms)
    lines = [
        f"💨 风：全市最大阵风{hourly_gust.city_max_gust_ms:.1f}米/秒，{lvl}级，"
        f"{hourly_gust.city_top_district}{_station_label(hourly_gust.city_top_station)}"
    ]
    for d in hourly_gust.districts:
        hits = [StationHit(name, v) for name, v in d.stations]
        level_counts = "，".join(
            f"{len(names)}个站{g_lvl}级风" for g_lvl, names in _group_gust_by_level(hits)
        )
        lines.append(
            f"{d.name}：最大阵风{d.max_gust_ms:.1f}米/秒，{wind_to_level(d.max_gust_ms)}级，"
            f"{_station_label(d.top_station_name)}。{level_counts}。"
        )
    return lines


def _realtime_summary(hourly_rain: HourlyRainSummary, hourly_gust: HourlyGustSummary) -> str:
    lines = _rain_summary_lines(hourly_rain)
    lines += _gust_summary_lines(hourly_gust)
    return "\n".join(lines)


_WARN_LEVEL_ORDER = ("red", "orange", "yellow")

# 数值来源只用动词区分，不加"（据预报/实况）"标注：预报法用"可达"，实况法用"已达"。
# 不整句换时态——同一区县的暴雨/强对流判定可能各来自不同一法，只换动词可保证
# 数字与动词永远绑定准确。
_SOURCE_VERB = {"forecast": "可达", "realtime": "已达"}


def _rainstorm_sentences(warn: WarnResult) -> tuple:
    """暴雨部分：按红/橙/黄分档成句列降水（不提阵风），发布建议汇总到统一"建议…"句。

    返回 (rain_sentences, signal_parts)：前者每档一句降水情况，后者每档一句
    "xx区发布暴雨x色预警信号"。同档内数值与来源都相同的区（市）才合并；动词按
    rainstorm_source 取"可达"（预报法）/"已达"（实况法）。
    """
    rain_sentences: List[str] = []
    signal_parts: List[str] = []
    for level in _WARN_LEVEL_ORDER:
        ds = [d for d in warn.districts if d.rain_level == level]
        if not ds:
            continue
        groups: List[tuple] = []
        for d in ds:
            key = (f"{d.rainstorm_rain_mm:.1f}", d.rainstorm_source)
            if groups and groups[-1][0] == key:
                groups[-1][1].append(d.name)
            else:
                groups.append((key, [d.name]))
        rain_parts = [
            f"{'、'.join(names)}降水{_SOURCE_VERB.get(source, '可达')}{rain_mm}毫米"
            for (rain_mm, source), names in groups
        ]
        rain_sentences.append("，".join(rain_parts))
        district_names = "、".join(d.name for d in ds)
        signal_parts.append(f"{district_names}发布暴雨{level_color_text(level)}预警信号")
    return rain_sentences, signal_parts


def _convective_sentences(warn: WarnResult) -> tuple:
    """强对流部分：按红/橙/黄分档成句，降水与阵风并列写；发布建议汇总到统一"建议…"句。

    返回 (rain_gust_sentences, signal_parts)。同档内降水、阵风级、来源都相同的
    区（市）才合并；conv_rain_mm/conv_gust_ms 必成对来自同一法，动词按 conv_source
    取"可达"/"已达"。
    """
    rain_gust_sentences: List[str] = []
    signal_parts: List[str] = []
    for level in _WARN_LEVEL_ORDER:
        ds = [d for d in warn.districts if d.conv_level == level]
        if not ds:
            continue
        groups: List[tuple] = []
        for d in ds:
            key = (f"{d.conv_rain_mm:.1f}", wind_to_level(d.conv_gust_ms), d.conv_source)
            if groups and groups[-1][0] == key:
                groups[-1][1].append(d.name)
            else:
                groups.append((key, [d.name]))
        verb_parts = [
            f"{'、'.join(names)}降水{_SOURCE_VERB.get(source, '可达')}{rain_key}毫米、"
            f"阵风{_SOURCE_VERB.get(source, '可达')}{gust_lvl}级"
            for (rain_key, gust_lvl, source), names in groups
        ]
        rain_gust_sentences.append("，".join(verb_parts))
        district_names = "、".join(d.name for d in ds)
        signal_parts.append(f"{district_names}发布强对流{level_color_text(level)}预警信号")
    return rain_gust_sentences, signal_parts


def _forecast_clause(warn: WarnResult) -> str:
    """「综合实况与未来1小时风掣预报」+ 暴雨句/建议 + 强对流句/建议，块间用「。」分隔。

    开头不用"预计未来一小时"：达标可能来自实况法（过去1小时已发生），中性措辞
    统领全段，具体来源靠动词区分（"可达"=预报法，"已达"=实况法）。
    """
    rain_sentences, rain_signal_parts = _rainstorm_sentences(warn)
    conv_sentences, conv_signal_parts = _convective_sentences(warn)

    blocks: List[str] = []
    if rain_sentences:
        blocks.append("，".join(rain_sentences))
    if rain_signal_parts:
        blocks.append("建议" + "，".join(rain_signal_parts))
    if conv_sentences:
        blocks.append("，".join(conv_sentences))
    if conv_signal_parts:
        blocks.append("建议" + "，".join(conv_signal_parts))
    return f"综合实况与未来1小时风掣预报，{'。'.join(blocks)}。"


def build_alert_text(
    *,
    observe_time: datetime,
    trigger: TriggerResult,
    rain10_trigger_mm: float,
    hourly_rain: HourlyRainSummary,
    hourly_gust: HourlyGustSummary,
    warn: Optional[WarnResult],
    province_warnings: List[ProvinceWarning],
) -> str:
    """拼装完整推送文本（四个「▶」段落）。调用方需已通过触发判断。

    首段「过去10分钟实况告警」取触发判定结果（本时次单文件口径）；次段
    「过去1小时实况告警」的降水/阵风统计口径均为滚动1小时（见 obs_hourly.py）。
    warn=None 表示预报法与实况法本轮均不可用，走"暂不作判断"分支（区别于
    "两法判定不达标 -> 无需预警"）。
    """
    title = f"【AI预报员实况告警{_fmt_time(observe_time)}】"
    rain10_section = (
        "▶ 过去10分钟实况告警：\n"
        + "\n".join(_rain10_summary_lines(trigger, rain10_trigger_mm))
    )
    realtime_section = "▶ 过去1小时实况告警：\n" + _realtime_summary(hourly_rain, hourly_gust)

    if warn is None:
        warn_body = "风掣预报与过去1小时实况数据均未就绪，本次暂不作预警信号判断。"
    elif warn.any_warning:
        warn_body = _forecast_clause(warn)
    else:
        warn_body = "预计未来我市无需发布预警信号。"
    warn_section = "▶ 预警信号建议：\n" + warn_body

    province_section = "▶ 预警信号发布情况（暴雨和强对流）：\n" + format_province_body(province_warnings)

    return "\n".join([title, rain10_section, realtime_section, warn_section, province_section])
