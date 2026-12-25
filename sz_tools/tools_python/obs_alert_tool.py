"""
title: AI预报员实况提醒工具
"""

import os
import re
import logging
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

from pydantic import BaseModel, Field

log = logging.getLogger("obs_alert_tool")


# 实况提醒文案命名：obswarn_{观测日期YYYYMMDD}_{观测时刻HHMM}.txt
# 例如 obswarn_20260815_1330.txt = 8月15日13:30 这一期推送
FILENAME_RE = re.compile(r"^obswarn_(\d{8})_(\d{4})\.txt$", re.IGNORECASE)

AlertItem = Tuple[datetime, str]  # (观测时刻, 文件名)


# ---------------------------------------------------------------------------
# 文案排版
#
# 推送原文（由 sz_tools/realtime_warning_push/app/templates.py 拼装）长这样：
#
#   【AI预报员实况告警2026年8月15日13:30】
#   ▶ 过去10分钟实况告警：
#   🌧️ 降水：全市最大雨强18.6毫米，吴江盛泽站
#   姑苏：最大雨强18.6毫米，陆慕站。5个站10分钟雨量超过12毫米。
#   💨 风：全市最大阵风20.1米/秒，8级，太仓金浪站
#   太仓：最大阵风20.1米/秒，8级，金浪站。1个站8级风。
#   ▶ 预警信号建议：
#   ……
#   ▶ 预警信号发布情况（暴雨和强对流）：
#   ……
#
# 直接丢给模型会显示成一大段纯文本，区县一多就很难读。这里按"标题 / 段落 /
# 分组汇总行 / 区县明细行"四层结构重排成 Markdown，区县明细走表格。
# 上游文案格式一旦改动，解析不出预期结构的部分会原样保留，不会丢内容。
# ---------------------------------------------------------------------------

_TITLE_RE = re.compile(r"^【(.*?)】$")
_TITLE_TIME_RE = re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日\s*(\d{1,2}:\d{2})")
_SECTION_RE = re.compile(r"^▶\s*(.+?)：?$")
_KV_RE = re.compile(r"^([^：]+)：(.+)$")
_RAIN_DETAIL_RE = re.compile(
    r"^最大雨强([\d.]+)毫米，([^。]+)。(\d+)个站10分钟雨量超过([\d.]+)毫米。?$"
)
_GUST_DETAIL_RE = re.compile(
    r"^最大阵风([\d.]+)米/秒，(\d+)级，([^。]+)。(.+?)。?$"
)

_SECTION_EMOJI = (("实况", "📊"), ("建议", "⚠️"), ("发布情况", "📢"))


def _section_emoji(name: str) -> str:
    for keyword, emoji in _SECTION_EMOJI:
        if keyword in name:
            return emoji
    return "▶"


def _is_summary_line(line: str) -> bool:
    """
    分组汇总行（🌧️ 降水 / 💨 风）以 emoji 打头，区县明细行以中文区县名打头。
    注意汉字码位（0x4E00 起）比符号区高，不能只用"码位大于某个值"来判定。
    """
    if not line:
        return False
    cp = ord(line[0])
    return cp >= 0x1F000 or 0x2190 <= cp <= 0x2BFF


def _cell(text: str) -> str:
    return text.replace("|", "｜").strip()


def _render_table(rows: List[Tuple[str, str]]) -> List[str]:
    """
    把区县明细行渲染成表格。降水和阵风两种明细各自能拆成固定几列；
    只要有一行拆不出来（上游文案改版），整张表退回"区县 + 原文"两列。
    """
    rain = [_RAIN_DETAIL_RE.match(detail) for _, detail in rows]
    gust = [_GUST_DETAIL_RE.match(detail) for _, detail in rows]

    if all(rain):
        header = ["区县", "最大雨强", "最强站", f"≥{rain[0].group(4)}毫米站数"]
        body = [
            [name, f"{m.group(1)} 毫米", m.group(2), f"{m.group(3)} 个"]
            for (name, _), m in zip(rows, rain)
        ]
    elif all(gust):
        header = ["区县", "最大阵风", "最强站", "各风级站数"]
        body = [
            [name, f"{m.group(1)} 米/秒（{m.group(2)}级）", m.group(3), m.group(4)]
            for (name, _), m in zip(rows, gust)
        ]
    else:
        header = ["区县", "实况"]
        body = [[name, detail] for name, detail in rows]

    lines = [
        "",
        "| " + " | ".join(header) + " |",
        "| " + " | ".join("---" for _ in header) + " |",
    ]
    lines += ["| " + " | ".join(_cell(c) for c in row) + " |" for row in body]
    return lines


def _render_section_body(body: List[str]) -> List[str]:
    """
    段落正文：区县明细行攒成表格，整段文字（建议/发布情况）拆成条目。
    拆条目是因为连续几行普通文本在 Markdown 里会被合并成一整段，读起来正是
    "一大段文字"的样子；只有一句话时不必加项目符号。
    """
    out: List[str] = []
    rows: List[Tuple[str, str]] = []
    prose: List[str] = []

    def flush_rows() -> None:
        if rows:
            out.extend(_render_table(rows))
            out.append("")
            rows.clear()

    def flush_prose() -> None:
        if not prose:
            return
        sentences = [s.strip() for line in prose for s in line.split("。") if s.strip()]
        if len(sentences) >= 2:
            out.extend(f"- {s}。" for s in sentences)
        else:
            out.extend(prose)
        prose.clear()

    for line in body:
        m = _KV_RE.match(line)
        if _is_summary_line(line):
            flush_rows()
            flush_prose()
            out.append(f"**{m.group(1).strip()}**：{m.group(2).strip()}" if m else line)
        elif m and len(m.group(1)) <= 10:
            flush_prose()
            rows.append((m.group(1), m.group(2)))
        else:
            flush_rows()
            prose.append(line)
    flush_rows()
    flush_prose()

    while out and not out[-1]:
        out.pop()
    return out


def render_alert_markdown(text: str) -> str:
    """把推送原文渲染成 Markdown；认不出预期结构时原样返回。"""
    lines = [ln.strip() for ln in text.strip().splitlines() if ln.strip()]
    if not lines:
        return text.strip()

    out: List[str] = []
    rest = lines

    m = _TITLE_RE.match(lines[0])
    if m:
        rest = lines[1:]
        title = m.group(1)
        tm = _TITLE_TIME_RE.search(title)
        if tm:
            title = title.replace(tm.group(0), "").strip()
            observe = (
                f"{tm.group(1)}年{int(tm.group(2)):02d}月{int(tm.group(3)):02d}日 "
                f"{tm.group(4)}"
            )
            out.append(f"### 🚨 {title}")
            out.append(f"🕒 **观测时刻：{observe}**")
        else:
            out.append(f"### 🚨 {title}")

    sections: List[Tuple[str, List[str]]] = []
    for line in rest:
        sm = _SECTION_RE.match(line)
        if sm:
            sections.append((sm.group(1), []))
        elif sections:
            sections[-1][1].append(line)
        else:
            out.append(line)

    if not sections:
        return text.strip()

    for name, body in sections:
        out.append("")
        out.append(f"#### {_section_emoji(name)} {name}")
        out.extend(_render_section_body(body))

    return "\n".join(out)


def _err(msg: str) -> str:
    return f"错误：{msg}"


def scan_alerts(text_dir: str) -> List[AlertItem]:
    """扫描 text_dir，返回 [(观测时刻, 文件名), ...]，按时间升序。"""
    items: List[AlertItem] = []
    if not os.path.isdir(text_dir):
        return items
    for name in os.listdir(text_dir):
        m = FILENAME_RE.match(name)
        if not m:
            continue
        try:
            observe_dt = datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M")
        except ValueError:
            continue
        items.append((observe_dt, name))
    items.sort(key=lambda x: x[0])
    return items


def fmt_dt(dt: datetime) -> str:
    return dt.strftime("%m月%d日 %H:%M")


def parse_target_time(time_str: str) -> Optional[Dict[str, Optional[int]]]:
    """
    尽力把用户给出的时间字符串解析成 {month, day, hour, minute, day_offset}。
    month/day 解析不出时为 None；day_offset 是"今天/昨天/前天"这类相对日期词换算出的天数偏移
    （0/1/2，往前数），只有在没解析出明确月日时才会去找；两者都没有时为 None，
    表示只按"几点几分"就近匹配。完全解析不出小时分钟时返回 None。
    """
    if not time_str:
        return None
    s = time_str.strip()

    month: Optional[int] = None
    day: Optional[int] = None

    # 20260815_1330 / 202608151330 这类带完整日期的写法优先命中
    m = re.search(r"(?<!\d)(\d{4})(\d{2})(\d{2})[_\-\s]?(\d{2})(\d{2})(?!\d)", s)
    if m:
        try:
            dt = datetime(*(int(m.group(i)) for i in range(1, 6)))
        except ValueError:
            dt = None
        if dt is not None:
            return {
                "month": dt.month,
                "day": dt.day,
                "hour": dt.hour,
                "minute": dt.minute,
                "day_offset": None,
            }

    m = re.search(r"(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]", s)
    if m:
        month, day = int(m.group(1)), int(m.group(2))
    else:
        m = re.search(r"(?<!\d)(\d{1,2})[-/](\d{1,2})(?!\d)", s)
        if m:
            month, day = int(m.group(1)), int(m.group(2))

    day_offset: Optional[int] = None
    if month is None or day is None:
        if re.search(r"前天", s):
            day_offset = 2
        elif re.search(r"昨天|昨日|昨晚", s):
            day_offset = 1
        elif re.search(r"今天|今日|今早|今晚", s):
            day_offset = 0

    hour: Optional[int] = None
    minute: Optional[int] = None

    m = re.search(r"(\d{1,2})\s*[:：]\s*(\d{2})", s)
    if m:
        hour, minute = int(m.group(1)), int(m.group(2))
    else:
        m = re.search(r"(\d{1,2})\s*点\s*半", s)
        if m:
            hour, minute = int(m.group(1)), 30
        else:
            m = re.search(r"(\d{1,2})\s*[点时]\s*(\d{1,2})\s*分?", s)
            if m:
                hour, minute = int(m.group(1)), int(m.group(2))
            else:
                m = re.search(r"(\d{1,2})\s*[点时](?!\d)", s)
                if m:
                    hour, minute = int(m.group(1)), 0
                else:
                    m = re.search(r"(?<!\d)(\d{3,4})(?!\d)", s)
                    if m:
                        digits = m.group(1)
                        if len(digits) == 3:
                            hour, minute = int(digits[0]), int(digits[1:])
                        else:
                            hour, minute = int(digits[0:2]), int(digits[2:])

    if hour is None:
        return None

    if re.search(r"下午|晚上|傍晚|昨晚|今晚|夜里|夜间", s) and hour < 12:
        hour += 12
    if re.search(r"凌晨", s) and hour == 12:
        hour = 0

    minute = minute or 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None

    return {
        "month": month,
        "day": day,
        "hour": hour,
        "minute": minute,
        "day_offset": day_offset,
    }


def resolve_target_datetime(
    now: datetime, target: Dict[str, Optional[int]]
) -> Optional[datetime]:
    """
    把解析结果换算成具体的日期时间；只给了时分（没有月日也没有相对日期词）时返回 None，
    交给调用方按"每天的几点几分"就近匹配。
    实况提醒都是已经发生的事，所以给了月日却没给年份时按"不晚于今天"来定年份。
    """
    month, day, hour, minute = (
        target["month"],
        target["day"],
        target["hour"],
        target["minute"],
    )

    if month is not None and day is not None:
        try:
            candidate = datetime(now.year, month, day, hour, minute)
        except ValueError:
            return None
        if (candidate - now).days > 300:
            candidate = candidate.replace(year=now.year - 1)
        return candidate

    day_offset = target.get("day_offset")
    if day_offset is not None:
        base = now.date() - timedelta(days=day_offset)
        return datetime(base.year, base.month, base.day, hour, minute)

    return None


def find_nearest_by_datetime(
    items: List[AlertItem], candidate: datetime
) -> Tuple[AlertItem, int]:
    """找观测时刻与 candidate 最接近的一期，返回 (item, 相差分钟数)。"""
    best = min(items, key=lambda it: abs((it[0] - candidate).total_seconds()))
    diff_minutes = int(round(abs((best[0] - candidate).total_seconds()) / 60))
    return best, diff_minutes


def find_nearest_by_clock(
    items: List[AlertItem], hour: int, minute: int
) -> Tuple[AlertItem, int]:
    """
    用户只说了几点几分、没说哪天时，按"一天中的时刻"就近匹配。
    同样接近的有多期（不同日期的同一时刻）时取最近发布的那期——只报时刻的人问的
    基本都是刚刚过去的那次，而不是几天前的同一时刻。
    """
    target_minute_of_day = hour * 60 + minute

    def clock_diff(item: AlertItem) -> int:
        dt = item[0]
        return abs((dt.hour * 60 + dt.minute) - target_minute_of_day)

    best = min(items, key=lambda it: (clock_diff(it), -it[0].timestamp()))
    return best, clock_diff(best)


class Tools:
    class Valves(BaseModel):
        text_dir: str = Field(
            default="/app/backend/data/product/obs-warning-push",
            description=(
                "AI预报员实况提醒文案所在目录（容器内的本地路径）。"
                "由 sz_tools/realtime_warning_push 推送服务写入，本容器只读挂载。"
                "文件名为 obswarn_YYYYMMDD_HHMM.txt，时间戳是观测时刻（北京时）。"
            ),
        )
        render_markdown: bool = Field(
            default=True,
            description=(
                "把推送原文重排成 Markdown（标题、分段、区县明细表格）再返回。"
                "关掉则原样返回纯文本；上游文案格式改版、排版出现异常时可临时关闭。"
            ),
        )

    def __init__(self):
        self.valves = self.Valves()
        self.citation = True

    def _build_reply(self, item: AlertItem, note: str) -> str:
        observe_dt, filename = item
        file_path = os.path.join(self.valves.text_dir, filename)

        if not os.path.isfile(file_path):
            return _err(f"文案文件不存在：{file_path}")

        try:
            with open(file_path, "r", encoding="utf-8", errors="replace") as f:
                text = f.read().strip()
        except OSError as e:
            log.exception("read obs alert text failed: %s", file_path)
            return _err(f"读取文案文件失败：{file_path}（{e}）")

        if not text:
            return _err(f"文案文件是空的：{file_path}")

        if self.valves.render_markdown:
            body = render_alert_markdown(text)
            format_instruction = (
                "然后把下面这段已经排好版的 Markdown 原样完整输出给用户，"
                "标题层级、表格、加粗和 emoji 都要保留，不要改成纯文本、不要重排、"
                "不要摘要，也不要补充任何天气分析、解读或推测性内容。"
            )
        else:
            body = text
            format_instruction = (
                "然后把下面这段原文完整输出给用户，保留【标题】和「▶」分段的原始格式，"
                "不要改写、不要摘要、不要调整措辞，也不要补充任何天气分析、解读或推测性内容。"
            )

        return (
            f"AI预报员实况提醒，观测时刻：{fmt_dt(observe_dt)}（文件名 {filename}）。\n"
            f"【重要】请先原样转述这句说明：{note}\n"
            f"{format_instruction}\n\n"
            f"{body}"
        )

    def _empty_dir_error(self) -> str:
        return _err(
            f"在目录 {self.valves.text_dir} 下没有找到任何符合 obswarn_YYYYMMDD_HHMM.txt "
            "命名格式的实况提醒文案。"
        )

    def get_latest_obs_alert(self) -> str:
        """
        获取最新一期的"AI预报员实况提醒"（实况告警）文案原文。
        当用户问"最新的实况提醒"、"最近一期实况告警"、"刚才的实况监测推送"等，
        且没有指定具体时间点时调用本工具。无需任何参数。
        注意：这个产品只在实况达到告警阈值时才推送（不下雨、不刮大风时就不会有新的一期），
        所以最新一期的观测时刻离现在有一段间隔是完全正常的，不要把它描述成
        "产品未生成""数据缺失""系统异常"，返回内容里会给出观测时刻，如实转述即可。
        """
        items = scan_alerts(self.valves.text_dir)
        if not items:
            return self._empty_dir_error()

        item = items[-1]
        note = (
            f"当前时间 {fmt_dt(datetime.now())}，最新一期实况提醒的观测时刻为 "
            f"{fmt_dt(item[0])}（该产品达到告警阈值时才推送，间隔不固定）。"
        )
        return self._build_reply(item, note)

    def get_obs_alert_by_time(self, time_str: str) -> str:
        """
        根据用户指定的时间点，获取对应的"AI预报员实况提醒"（实况告警）文案原文。
        当用户问"8月15日13:30的实况提醒"、"看一下下午1点半的实况告警"等，
        指定了具体时间点时调用本工具。
        本工具总会返回一期文案：这个产品只在实况达到告警阈值时才推送，时间上不连续，
        查询时刻没有推送时会自动取时间最接近的一期，并在返回内容里说明。这属于正常情况，
        不要描述成"产品未生成""数据缺失""系统异常"，按返回的说明如实转述即可。

        :param time_str: 用户想查询的时间点，请把"今天/昨天/前天"这类相对日期词也保留在
            字符串里一起传入（工具会自己解析），不要自己换算成绝对日期。例如直接传用户原话
            "昨天下午3点"、"今天13:30"；也可以传更明确的格式，如 "13:30" 或 "8月15日13:30"。
        """
        target = parse_target_time(time_str)
        if target is None:
            return _err(
                f"无法从 “{time_str}” 中解析出具体的时分。请换一种更明确的时间表达方式，"
                "例如 “13:30” 或 “8月15日13:30”。"
            )

        items = scan_alerts(self.valves.text_dir)
        if not items:
            return self._empty_dir_error()

        now = datetime.now()
        candidate = resolve_target_datetime(now, target)
        if candidate is not None:
            item, diff_minutes = find_nearest_by_datetime(items, candidate)
            query_desc = f"您查询的 {fmt_dt(candidate)}"
        else:
            item, diff_minutes = find_nearest_by_clock(
                items, target["hour"], target["minute"]
            )
            query_desc = f"您查询的 {target['hour']:02d}:{target['minute']:02d}"

        if diff_minutes == 0:
            note = f"{query_desc}，对应的实况提醒观测时刻为 {fmt_dt(item[0])}。"
        else:
            note = (
                f"{query_desc} 这一时刻没有推送（该产品达到告警阈值时才推送，时间上不连续），"
                f"为您调取时间最接近的一期：观测时刻 {fmt_dt(item[0])}。"
            )
        return self._build_reply(item, note)
