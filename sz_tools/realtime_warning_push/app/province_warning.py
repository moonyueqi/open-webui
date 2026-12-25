"""接入中央气象台全国预警接口，取周边城市当前生效的暴雨/强对流预警信号。

接口：GET https://weather.cma.cn/api/map/alarm?adcode=（adcode 留空返回全国当前生效预警）。
字段使用约定：
  · title：完整"省+市+区（县）"行政区划名 + 灾害 + 颜色，地理与灾害解析首选；
  · headline：形如"{发布单位}气象台发布…预警信号[级别]"，title 缺地名时的兜底；
  · 发布时间取 id 末尾 14 位 YYYYMMDDHHMMSS（effective 是生效时段起点、type 与
    灾害名不一一对应，均不使用）。
灾害/颜色用正则从 title 尾部"发布{灾害}{颜色}预警"提取，仅保留暴雨、强对流两类。

同名行政区消歧（接口返回全国数据、无结构化地市/区县字段）：
  1. 优先在 title 里找"{地级市全名}{区县全名}"连续子串——完整链路自带地级市前缀，
     可区分已核实的同名冲突：上海宝山区 vs 赤峰元宝山区、嘉兴平湖市/桐乡市 vs
     外省同名地名、南通通州区 vs 北京通州区；
  2. title 无地名时退回 headline 开头的"{发布单位}气象台/气象局"，用 startswith
     从头锚定（"元宝山区气象台"不会误判为"宝山区"）；但"通州区"发布单位裸名
     与北京完全相同、headline 层面无法区分，此步显式跳过，宁可丢弃该条。

接口异常/无法解析时返回空列表，调用方把"周边预警信号发布情况"退化为"暂无数据"。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import requests

from .config import ProvinceWarningSettings

log = logging.getLogger(__name__)

# (区县/功能区短名, 完整行政区划名, 归属地级市短名)。full 拼在地级市全名后、在
# title 里连续出现（如"上海市"+"宝山区"）。只收录会单独发预警的下辖区域，各地级市
# 中心城区由本级公告覆盖、不收录；本级发布统一用 city+"发布"/"气象台" 匹配。
_COUNTY_DEFS: List[Tuple[str, str, str]] = [
    # 常州
    ("金坛", "金坛区", "常州"), ("溧阳", "溧阳市", "常州"),
    # 无锡
    ("江阴", "江阴市", "无锡"), ("宜兴", "宜兴市", "无锡"),
    # 泰州
    ("兴化", "兴化市", "泰州"), ("姜堰", "姜堰区", "泰州"), ("高港", "高港区", "泰州"),
    ("泰兴", "泰兴市", "泰州"), ("靖江", "靖江市", "泰州"),
    # 南通（"通州"与北京通州区同名，见模块 docstring）
    ("通州", "通州区", "南通"), ("海门", "海门区", "南通"), ("海安", "海安市", "南通"),
    ("如皋", "如皋市", "南通"), ("如东", "如东县", "南通"), ("启东", "启东市", "南通"),
    ("通州湾", "通州湾", "南通"),
    # 苏州
    ("相城", "相城区", "苏州"), ("吴中", "吴中区", "苏州"), ("吴江", "吴江区", "苏州"),
    ("昆山", "昆山市", "苏州"), ("太仓", "太仓市", "苏州"), ("常熟", "常熟市", "苏州"),
    ("张家港", "张家港市", "苏州"),
    # 湖州
    ("南浔", "南浔区", "湖州"), ("德清", "德清县", "湖州"), ("长兴", "长兴县", "湖州"),
    ("安吉", "安吉县", "湖州"),
    # 嘉兴（"平湖"/"桐乡"必须带"市"后缀避免外省同名误匹配）
    ("嘉善", "嘉善县", "嘉兴"), ("海盐", "海盐县", "嘉兴"), ("海宁", "海宁市", "嘉兴"),
    ("平湖", "平湖市", "嘉兴"), ("桐乡", "桐乡市", "嘉兴"),
    # 上海（"宝山"必须带"区"后缀+"上海市"前缀避免与元宝山区误匹配）
    ("嘉定", "嘉定区", "上海"), ("宝山", "宝山区", "上海"), ("青浦", "青浦区", "上海"),
    ("松江", "松江区", "上海"), ("闵行", "闵行区", "上海"), ("金山", "金山区", "上海"),
    ("奉贤", "奉贤区", "上海"), ("浦东新区", "浦东新区", "上海"), ("崇明", "崇明区", "上海"),
]

# headline 发布单位裸名与外省同名、无法区分归属的区县：只靠 title 完整链路匹配，
# title 缺失地名时该条直接丢弃。
_AMBIGUOUS_FOR_HEADLINE_FALLBACK = {"通州"}

# "通州湾"是功能区，headline 发布单位签名自带地级市前缀（"南通市通州湾气象台"），
# 与其余区县"发布单位=裸区县名"的规律不同。
_HEADLINE_PREFIX_OVERRIDE: Dict[str, str] = {"通州湾": "南通市通州湾"}

# 只保留这两类灾害预警，其余一律丢弃。
_ALLOWED_DISASTERS = {"暴雨", "强对流"}

_TITLE_DISASTER_RE = re.compile(r"发布(\S*?)(红色|橙色|黄色|蓝色)预警")


@dataclass(frozen=True)
class ProvinceWarning:
    city: str              # 归属地级市（常州/无锡/泰州/南通/苏州/湖州/嘉兴/上海）
    area: str               # 区县/功能区短名；地级市本级发布时为"本级"
    disaster: str            # 灾害种类，如"暴雨""强对流"
    color: str                # 颜色等级，如"蓝色""黄色""橙色""红色"
    sendtime: Optional[datetime]   # 发布时间，解析失败为 None

    @property
    def warning_name(self) -> str:
        return f"{self.disaster}{self.color}预警信号"


def _city_full(city: str) -> str:
    return f"{city}市"


def _resolve_location(title: str, headline: str, target_cities: List[str]) -> Optional[Tuple[str, str]]:
    """返回 (归属地级市, 展示用区域名)；无法归到目标城市范围内返回 None。"""
    title = title or ""
    for short, full, city in _COUNTY_DEFS:
        if city not in target_cities:
            continue
        if f"{_city_full(city)}{full}" in title:
            return city, short
    for city in target_cities:
        if f"{_city_full(city)}发布" in title:
            return city, "本级"

    # title 无地名时退回 headline 开头的发布单位签名（从头锚定，避免子串误命中）。
    head = (headline or "").strip()
    for short, full, city in _COUNTY_DEFS:
        if city not in target_cities or short in _AMBIGUOUS_FOR_HEADLINE_FALLBACK:
            continue
        prefix = _HEADLINE_PREFIX_OVERRIDE.get(short, full)
        if head.startswith(prefix + "气象台") or head.startswith(prefix + "气象局"):
            return city, short
    for city in target_cities:
        prefix = _city_full(city)
        if head.startswith(prefix + "气象台") or head.startswith(prefix + "气象局"):
            return city, "本级"
    return None


def _parse_disaster_color(title: str) -> Optional[Tuple[str, str]]:
    m = _TITLE_DISASTER_RE.search(title or "")
    if not m:
        return None
    disaster = m.group(1).strip()
    if disaster not in _ALLOWED_DISASTERS:
        return None
    return disaster, m.group(2)


def _parse_sendtime(alarm_id: str, headline: str) -> Optional[datetime]:
    tail = (alarm_id or "").rsplit("_", 1)[-1]
    if len(tail) == 14 and tail.isdigit():
        try:
            return datetime.strptime(tail, "%Y%m%d%H%M%S")
        except Exception:
            pass
    m = re.search(r"(\d{4})年(\d{1,2})月(\d{1,2})日(\d{1,2})时(\d{1,2})分", headline or "")
    if m:
        try:
            y, mo, d, h, mi = (int(x) for x in m.groups())
            return datetime(y, mo, d, h, mi)
        except Exception:
            pass
    return None


def _extract_records(payload: Any) -> List[dict]:
    if isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, list):
            return [x for x in data if isinstance(x, dict)]
    return []


def fetch_province_warnings(
    settings: ProvinceWarningSettings,
    at_time: datetime,
) -> List[ProvinceWarning]:
    """请求接口，返回 settings.cities 范围内的暴雨/强对流当前生效预警列表。

    at_time 未使用（接口只返回当前生效预警），保留仅为不改调用方签名；失败返回 []。
    """
    if not settings.enabled or not settings.api_url:
        return []
    url = f"{settings.api_url}?adcode="
    # 接口疑似有基础反爬校验，UA/Referer 贴近真实浏览器。
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        "Referer": "https://weather.cma.cn/",
        "Accept": "application/json, text/plain, */*",
    }
    resp = None
    try:
        resp = requests.get(url, timeout=settings.timeout, headers=headers)
        resp.raise_for_status()
        payload = resp.json()
    except Exception as e:
        status = getattr(resp, "status_code", None)
        snippet = ""
        if resp is not None:
            try:
                snippet = resp.text[:200]
            except Exception:
                pass
        log.warning(
            "全国预警接口请求/解析失败（已忽略，整行退化为暂无数据）: %s | status=%s body=%r",
            e, status, snippet,
        )
        return []

    if isinstance(payload, dict) and payload.get("code") not in (0, "0", None):
        log.warning("全国预警接口返回非成功状态: code=%s msg=%s", payload.get("code"), payload.get("msg"))

    records = _extract_records(payload)
    out: List[ProvinceWarning] = []
    for item in records:
        title = str(item.get("title", ""))
        headline = str(item.get("headline", ""))
        parsed = _parse_disaster_color(title)
        if parsed is None:
            continue
        disaster, color = parsed
        resolved = _resolve_location(title, headline, settings.cities)
        if resolved is None:
            continue
        city, area = resolved
        out.append(
            ProvinceWarning(
                city=city, area=area, disaster=disaster, color=color,
                sendtime=_parse_sendtime(str(item.get("id", "")), headline),
            )
        )
    log.info(
        "全国预警接口：解析到 %d 条记录，暴雨/强对流且目标城市范围内 %d 条",
        len(records), len(out),
    )
    return out


_CITY_ORDER = ["常州", "无锡", "泰州", "南通", "湖州", "嘉兴", "上海", "苏州"]


def _group_clauses(items: List[ProvinceWarning]) -> List[str]:
    """按「灾害+颜色」分组拼句，同类型预警跨地级市合并成一句
    （如"常州、无锡、泰州已发暴雨黄色预警信号"）。

    区域一律显示裸名、不带城市前缀（避免"常州金坛"连读混淆）；本级（area=="本级"）
    显示为裸城市名并排该城市段最前；城市间按 _CITY_ORDER 排序，同城市记录保持相邻。
    """
    groups: Dict[Tuple[str, str], List[Tuple[str, str]]] = {}
    order: List[Tuple[str, str]] = []
    for w in items:
        key = (w.disaster, w.color)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append((w.city, w.area))

    clauses = []
    for key in order:
        uniq_pairs = list(dict.fromkeys(groups[key]))  # 去重且保序

        by_city: Dict[str, List[str]] = {}
        for city, area in uniq_pairs:
            by_city.setdefault(city, []).append(area)

        labels: List[str] = []
        for city in sorted(by_city, key=lambda c: _CITY_ORDER.index(c) if c in _CITY_ORDER else 99):
            areas = by_city[city]
            if "本级" in areas:
                areas = ["本级"] + [a for a in areas if a != "本级"]  # 本级固定排该城市段最前
            labels.extend(city if area == "本级" else area for area in areas)

        disaster, color = key
        clauses.append(f"{'、'.join(labels)}已发{disaster}{color}预警信号")
    return clauses


def format_province_body(warnings: List[ProvinceWarning]) -> str:
    """拼"预警信号发布情况"正文（不含前缀）：第一行周边城市（冠"目前我市周边"），
    第二行苏州境内。

    行内同「灾害+颜色」跨城市合并成句，不同句之间用"；"连接；苏州本级有预警时
    "苏州"固定排第二行首位。无数据的行省略；全部为空输出固定文案（明确点名
    暴雨和强对流，避免被误读为所有类型预警都没有）。
    """
    others = [w for w in warnings if w.city != "苏州"]
    suzhou = [w for w in warnings if w.city == "苏州"]

    other_clauses = _group_clauses(others)
    line1 = ("目前我市周边" + "；".join(other_clauses) + "。") if other_clauses else ""

    suzhou_clauses = _group_clauses(suzhou)
    line2 = ("；".join(suzhou_clauses) + "。") if suzhou_clauses else ""

    lines = [s for s in (line1, line2) if s]
    if not lines:
        return "目前我市及周边暂无生效的暴雨和强对流预警信号。"
    return "\n".join(lines)


def format_province_line(warnings: List[ProvinceWarning]) -> str:
    """带"预警信号发布情况："前缀的完整行，内容见 format_province_body。"""
    return "预警信号发布情况：" + format_province_body(warnings)
