"""
title: 阳澄湖降水实况预报查询工具
"""

import os
import re
import glob
import types
import mimetypes
import logging
from datetime import datetime, timedelta
from typing import Dict, List, NamedTuple, Optional, Tuple

from pydantic import BaseModel, Field

log = logging.getLogger("yangchenghu_precip_tool")


# 逐小时降水预报图命名：Fengche_YangchengHu_pre1h_{发布时间YYYYMMDDHHMM}_+{N}H_{有效时间DDHH}.png
# 例如 Fengche_YangchengHu_pre1h_202608150300_+10H_1513.png = 8月15日03:00发布，未来第10小时，有效时间8月15日13:00
FORECAST_RE = re.compile(
    r"^Fengche_YangchengHu_pre1h_(\d{12})_\+(\d{1,2})H_(\d{4})\.png$",
    re.IGNORECASE,
)

# 各站降水实况+预报累计图命名：Yangchenghu_Cumulative_Precipitation_{发布时间YYYYMMDDHHMM}.png
CUMULATIVE_RE = re.compile(
    r"^Yangchenghu_Cumulative_Precipitation_(\d{12})\.png$",
    re.IGNORECASE,
)

FolderItem = Tuple[datetime, str]  # (发布时间, 文件夹绝对路径)
ForecastItem = Tuple[int, datetime, str]  # (预报时效小时数, 有效时间, 文件名)


def _err(msg: str) -> str:
    return f"错误：{msg}"


def scan_hour_folders(root_dir: str) -> List[FolderItem]:
    """
    扫描 root_dir/YYYY/YYYYMM/YYYYMMDD/HHMM 四级目录，返回 [(发布时间, 文件夹路径), ...]，按时间升序。
    只认"倒数第二级是8位日期、最后一级是4位时分"，不校验中间年/月目录具体命名。
    """
    items: List[FolderItem] = []
    if not os.path.isdir(root_dir):
        return items
    for path in glob.glob(os.path.join(root_dir, "*", "*", "*", "*")):
        if not os.path.isdir(path):
            continue
        hhmm = os.path.basename(path)
        day = os.path.basename(os.path.dirname(path))
        if not re.match(r"^\d{4}$", hhmm) or not re.match(r"^\d{8}$", day):
            continue
        try:
            issue_dt = datetime.strptime(day + hhmm, "%Y%m%d%H%M")
        except ValueError:
            continue
        items.append((issue_dt, path))
    items.sort(key=lambda x: x[0])
    return items


def find_latest_folder(root_dir: str) -> Optional[FolderItem]:
    folders = scan_hour_folders(root_dir)
    return folders[-1] if folders else None


def scan_forecast_images(folder_path: str) -> List[ForecastItem]:
    """
    扫描 folder_path 下的逐小时降水预报图，返回 [(预报时效小时数, 有效时间, 文件名), ...]，按时效升序。
    有效时间用"发布时间 + 时效小时数"算出，避免直接解析文件名尾部日时时跨月出错。
    """
    items: List[ForecastItem] = []
    if not os.path.isdir(folder_path):
        return items
    for name in os.listdir(folder_path):
        m = FORECAST_RE.match(name)
        if not m:
            continue
        issue_str, lead_str = m.group(1), m.group(2)
        try:
            issue_dt = datetime.strptime(issue_str, "%Y%m%d%H%M")
        except ValueError:
            continue
        lead_hours = int(lead_str)
        valid_dt = issue_dt + timedelta(hours=lead_hours)
        items.append((lead_hours, valid_dt, name))
    items.sort(key=lambda x: x[0])
    return items


def find_cumulative_image(folder_path: str) -> Optional[str]:
    """在 folder_path 下找"阳澄湖镇各站降水实况+预报"累计图，返回文件名（找不到则 None）。"""
    if not os.path.isdir(folder_path):
        return None
    for name in os.listdir(folder_path):
        if CUMULATIVE_RE.match(name):
            return name
    return None


def fmt_dt(dt: datetime) -> str:
    return dt.strftime("%m月%d日 %H:%M")


def round_to_nearest_hour(dt: datetime) -> datetime:
    """把 dt 四舍五入到最近的整点，用来把"未来X小时"锚定到预报产品的整点节奏上。"""
    dt = dt.replace(second=0, microsecond=0)
    if dt.minute >= 30:
        dt += timedelta(hours=1)
    return dt.replace(minute=0)


def parse_target_time(time_str: str) -> Optional[Dict[str, Optional[int]]]:
    """
    尽力把用户给出的时间字符串解析成 {month, day, hour, minute, day_offset}。
    month/day 解析不出时为 None；day_offset 是"前天/昨天/今天/明天/后天"这类相对日期词换算出的
    天数偏移（-2~2），只有在没解析出明确月日时才会去找；两者都没有时为 None，表示只按"几点几分"
    就近匹配。完全解析不出小时分钟时返回 None。
    """
    if not time_str:
        return None
    s = time_str.strip()

    month: Optional[int] = None
    day: Optional[int] = None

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
            day_offset = -2
        elif re.search(r"昨天|昨日|昨晚|昨夜", s):
            day_offset = -1
        elif re.search(r"后天", s):
            day_offset = 2
        elif re.search(r"明天|明日|明晚", s):
            day_offset = 1
        elif re.search(r"今天|今日|今晚", s):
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

    if re.search(r"下午|晚上|傍晚|今晚|明晚|昨晚|昨夜|夜里|夜间", s) and hour < 12:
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


def fmt_target(target: Dict[str, Optional[int]]) -> str:
    """把 parse_target_time 解析出来的目标时间格式化成友好文案，用于提示用户"您查询的 XX 没有对应产品"。"""
    month, day, hour, minute = (
        target["month"],
        target["day"],
        target["hour"],
        target["minute"],
    )
    if month is not None and day is not None:
        return f"{month:02d}月{day:02d}日 {hour:02d}:{minute:02d}"
    return f"{hour:02d}:{minute:02d}"


def resolve_target_datetime(
    issue_dt: datetime, target: Dict[str, Optional[int]]
) -> datetime:
    """
    结合 issue_dt（作为基准的发布时间）和解析出的目标时间，算出具体日期时间。
    - 给了完整月日：按 issue_dt 所在年份组装，相差超过300天则视为跨年，加/减一年。
    - 给了"前天/昨天/今天/明天/后天"这类相对日期词（day_offset）：以 issue_dt 当天为基准平移对应天数。
    - 都没给：取 issue_dt 当天该时刻；若不晚于 issue_dt（已经过去），顺延一天。
    """
    month, day, hour, minute = (
        target["month"],
        target["day"],
        target["hour"],
        target["minute"],
    )
    day_offset = target.get("day_offset")

    if month is not None and day is not None:
        year = issue_dt.year
        try:
            candidate = datetime(year, month, day, hour, minute)
        except ValueError:
            return issue_dt
        if (issue_dt - candidate).days > 300:
            candidate = candidate.replace(year=year + 1)
        elif (candidate - issue_dt).days > 300:
            candidate = candidate.replace(year=year - 1)
        return candidate

    if day_offset is not None:
        base_date = issue_dt.date() + timedelta(days=day_offset)
        return datetime(base_date.year, base_date.month, base_date.day, hour, minute)

    candidate = issue_dt.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= issue_dt:
        candidate += timedelta(days=1)
    return candidate


def resolve_past_datetime(
    base_dt: datetime, target: Dict[str, Optional[int]]
) -> datetime:
    """
    跟 resolve_target_datetime 一样，但用于"只可能是过去"的时间（比如已发布的历史期次）：
    用户只说了几点几分、被顺延到了 base_dt 之后时，回退一天落到最近的那个过去时刻。
    """
    candidate = resolve_target_datetime(base_dt, target)
    if (
        candidate > base_dt
        and target.get("month") is None
        and target.get("day_offset") is None
    ):
        candidate -= timedelta(days=1)
    return candidate


def exceeds_forecast_range(candidate: datetime, latest_issue_dt: datetime) -> bool:
    """
    逐小时降水预报只覆盖"最新一期发布时间"之后的1~24小时；candidate 超出这个区间
    （无论是问得太远还是问的已经是过去），就认为超出了预报时效范围。
    """
    return not (latest_issue_dt < candidate <= latest_issue_dt + timedelta(hours=24))


def find_nearest_forecast(
    items: List[ForecastItem], candidate: datetime
) -> Optional[Tuple[ForecastItem, int]]:
    """在 items 里找有效时间与 candidate 最接近的一张，返回 (item, 相差分钟数)。"""
    if not items:
        return None
    best = min(items, key=lambda it: abs((it[1] - candidate).total_seconds()))
    diff_minutes = int(round(abs((best[1] - candidate).total_seconds()) / 60))
    return best, diff_minutes


def diff_minutes(a: datetime, b: datetime) -> int:
    return int(round(abs((a - b).total_seconds()) / 60))


def pick_folder_near(
    folders: List[FolderItem], issue_dt: datetime
) -> Optional[FolderItem]:
    """在已扫描出的期次列表里，挑发布时间与 issue_dt 最接近的一期。"""
    if not folders:
        return None
    return min(folders, key=lambda it: abs((it[0] - issue_dt).total_seconds()))


class ForecastPick(NamedTuple):
    latest_issue_dt: (
        datetime  # 当前最新一期"应该"的发布时间（不一定是下面实际用的这期）
    )
    issue_dt: datetime  # 实际出图用的这一期发布时间
    folder_path: str
    lead_hours: int
    valid_dt: datetime
    filename: str


class CumulativePick(NamedTuple):
    latest_issue_dt: datetime
    issue_dt: datetime
    folder_path: str
    filename: str


def find_forecast_by_time(
    root_dir: str, candidate: datetime, max_fallback_periods: int = 24
) -> Optional[ForecastPick]:
    """
    找有效时间恰好等于 candidate 的一张，从最新一期开始往前找。
    每期预报只能覆盖"该期发布时间"之后的24小时，所以一旦往前找到某一期连它自己的24小时上限
    都够不到 candidate，比它更早的期只会更够不到，直接停止往前找（不用等到 max_fallback_periods）；
    max_fallback_periods 只是防止极端情况下无限往前扫描文件夹的安全上限，默认24（即最多回溯24小时）。
    都没有精确匹配时，退回第一个有数据的一期里有效时间最接近的一张。
    """
    folders = scan_hour_folders(root_dir)
    if not folders:
        return None
    folders_desc = list(reversed(folders))[: max_fallback_periods + 1]
    latest_issue_dt = folders_desc[0][0]

    for issue_dt, folder_path in folders_desc:
        if issue_dt + timedelta(hours=24) < candidate:
            break
        items = scan_forecast_images(folder_path)
        exact = [it for it in items if it[1] == candidate]
        if exact:
            lead_hours, valid_dt, filename = exact[0]
            return ForecastPick(
                latest_issue_dt, issue_dt, folder_path, lead_hours, valid_dt, filename
            )

    for issue_dt, folder_path in folders_desc:
        items = scan_forecast_images(folder_path)
        if items:
            (lead_hours, valid_dt, filename), _diff = find_nearest_forecast(
                items, candidate
            )
            return ForecastPick(
                latest_issue_dt, issue_dt, folder_path, lead_hours, valid_dt, filename
            )

    return None


def find_forecast_by_issue_time(
    root_dir: str,
    issue_dt: datetime,
    valid_dt: Optional[datetime] = None,
    lead_hours: Optional[int] = None,
    max_fallback_periods: int = 3,
) -> Optional[ForecastPick]:
    """
    按"指定起报时间"取图（历史查询）：先就近定位到那一期文件夹，再在这一期内挑出想要的一张。
    valid_dt 给了就按有效时间就近挑，lead_hours 给了就按时效就近挑，都没给时取该期第1小时。
    定位到的那一期里一张预报图都没有时，向更早的期回退，最多 max_fallback_periods 期。
    """
    folders = scan_hour_folders(root_dir)
    if not folders:
        return None
    latest_issue_dt = folders[-1][0]

    target_folder = pick_folder_near(folders, issue_dt)
    if target_folder is None:
        return None
    end = folders.index(target_folder) + 1
    start = max(0, end - max_fallback_periods - 1)

    for folder_issue_dt, folder_path in reversed(folders[start:end]):
        items = scan_forecast_images(folder_path)
        if not items:
            continue
        if lead_hours is not None:
            item = min(items, key=lambda it: abs(it[0] - lead_hours))
        elif valid_dt is not None:
            item = min(items, key=lambda it: abs((it[1] - valid_dt).total_seconds()))
        else:
            item = items[0]
        item_lead_hours, item_valid_dt, filename = item
        return ForecastPick(
            latest_issue_dt,
            folder_issue_dt,
            folder_path,
            item_lead_hours,
            item_valid_dt,
            filename,
        )

    return None


def find_history_forecast_by_valid_time(
    root_dir: str, valid_dt: datetime
) -> Optional[ForecastPick]:
    """
    查询一个已经过去的时刻时用：在所有覆盖到该时刻的期里，优先取时效最短的那一张
    （即离该时刻最近的一期起报，最贴近当时的实际情况）。
    该时刻早于现有全部数据（历史文件夹已清理）时，退回发布时间最接近的一期里最接近的一张。
    """
    folders = scan_hour_folders(root_dir)
    if not folders:
        return None
    latest_issue_dt = folders[-1][0]

    covering = [
        (issue_dt, folder_path)
        for issue_dt, folder_path in folders
        if issue_dt < valid_dt <= issue_dt + timedelta(hours=24)
    ]
    search = list(reversed(covering))
    if not search:
        nearest_folder = pick_folder_near(folders, valid_dt)
        search = [nearest_folder] if nearest_folder else []

    for issue_dt, folder_path in search:
        items = scan_forecast_images(folder_path)
        exact = [it for it in items if it[1] == valid_dt]
        if exact:
            lead_hours, item_valid_dt, filename = exact[0]
            return ForecastPick(
                latest_issue_dt,
                issue_dt,
                folder_path,
                lead_hours,
                item_valid_dt,
                filename,
            )

    for issue_dt, folder_path in search:
        items = scan_forecast_images(folder_path)
        if items:
            (lead_hours, item_valid_dt, filename), _diff = find_nearest_forecast(
                items, valid_dt
            )
            return ForecastPick(
                latest_issue_dt,
                issue_dt,
                folder_path,
                lead_hours,
                item_valid_dt,
                filename,
            )

    return None


def find_cumulative_with_fallback(
    root_dir: str, max_fallback_periods: int = 3
) -> Optional[CumulativePick]:
    """找各站降水实况+预报累计图，从最新一期开始往前找，最多回溯 max_fallback_periods 期。"""
    folders = scan_hour_folders(root_dir)
    if not folders:
        return None
    folders_desc = list(reversed(folders))[: max_fallback_periods + 1]
    latest_issue_dt = folders_desc[0][0]

    for issue_dt, folder_path in folders_desc:
        filename = find_cumulative_image(folder_path)
        if filename:
            return CumulativePick(latest_issue_dt, issue_dt, folder_path, filename)

    return None


def find_cumulative_by_issue_time(
    root_dir: str, issue_dt: datetime, max_fallback_periods: int = 3
) -> Optional[CumulativePick]:
    """
    按"指定发布时间"取各站降水实况+预报累计图（历史查询）：先就近定位到那一期，
    该期没有累计图时向更早的期回退，最多 max_fallback_periods 期。
    """
    folders = scan_hour_folders(root_dir)
    if not folders:
        return None
    latest_issue_dt = folders[-1][0]

    target_folder = pick_folder_near(folders, issue_dt)
    if target_folder is None:
        return None
    end = folders.index(target_folder) + 1
    start = max(0, end - max_fallback_periods - 1)

    for folder_issue_dt, folder_path in reversed(folders[start:end]):
        filename = find_cumulative_image(folder_path)
        if filename:
            return CumulativePick(
                latest_issue_dt, folder_issue_dt, folder_path, filename
            )

    return None


class Tools:
    class Valves(BaseModel):
        root_dir: str = Field(
            default="/bigdata/FengchedrawXC/picture",
            description=(
                "阳澄湖降水产品图片根目录（容器内的本地路径）。"
                "目录结构为 root_dir/YYYY/YYYYMM/YYYYMMDD/HHMM/，其中 HHMM 文件夹逐小时更新，"
                "每个 HHMM 文件夹内包含未来24小时逐小时降水预报图"
                "（Fengche_YangchengHu_pre1h_发布时间_+N H_有效时间.png）"
                "和一张各站降水实况+预报累计图（Yangchenghu_Cumulative_Precipitation_发布时间.png）。"
            ),
        )
        max_fallback_periods: int = Field(
            default=24,
            description=(
                "最新一期文件夹刚生成、图片还没出全时，会自动向前找上一期、上上期……直到找到"
                "已生成好的对应产品，或者确认更早的期理论上也覆盖不到查询的时刻为止；"
                "这个值只是防止极端情况下无限往前扫描文件夹的安全上限，默认24，即最多回溯24小时。"
            ),
        )

    def __init__(self):
        self.valves = self.Valves()
        self.citation = True

    def _upload_and_build_reply(
        self,
        __request__,
        __user__: dict,
        __metadata__: dict,
        folder_path: str,
        filename: str,
        label: str,
        note: str = "",
    ) -> str:
        file_path = os.path.join(folder_path, filename)

        if not os.path.isfile(file_path):
            return _err(f"图片文件不存在：{file_path}")

        if __request__ is None:
            return _err(
                "缺少请求上下文（__request__），无法生成可访问的图片链接，"
                "请在聊天环境中调用本工具。"
            )

        try:
            with open(file_path, "rb") as f:
                image_bytes = f.read()
            content_type = mimetypes.guess_type(filename)[0] or "image/png"

            from open_webui.routers.images import upload_image

            user_obj = types.SimpleNamespace(**(__user__ or {}))
            upload_metadata = {
                "chat_id": (__metadata__ or {}).get("chat_id"),
                "message_id": (__metadata__ or {}).get("message_id"),
            }

            _file_item, url = upload_image(
                __request__, image_bytes, content_type, upload_metadata, user_obj
            )
        except Exception as e:
            log.exception("upload Yangchenghu precip image failed")
            return _err(f"图片上传/生成链接失败：{e}")

        if note:
            lead_instruction = (
                f"请先原样转述这句说明：{note}\n"
                "然后展示图片。除了这句说明外，不要再补充任何时间描述，"
                "也不要生成任何天气分析、解读或推测性内容。"
            )
        else:
            lead_instruction = (
                "只需要补充一句简短的时间说明，不要生成任何天气分析、解读或推测性内容。"
            )

        return (
            f"{label}\n"
            "【重要】请在你的回复中原样输出下面这一整行 Markdown（不要修改链接、不要省略、不要转述成文字描述）。"
            f"{lead_instruction}\n\n"
            f"![{label}]({url})"
        )

    def _build_forecast_notes(
        self, pick: ForecastPick, candidate: datetime, query_desc: str
    ) -> str:
        """
        拼装图片下方的说明文案，只讲"问的是哪个时刻、这张图是哪一期起报的第几小时"。
        最新一期正在出图时会自动回退到上一期，这是正常的出图节奏，不要向用户描述成
        "产品尚未生成"——那会被理解成系统故障。query_desc 描述用户问的是什么时间。
        """
        notes = [
            f"{query_desc}，为您调取 {fmt_dt(pick.issue_dt)} 起报的第{pick.lead_hours}小时预报图"
            f"（有效时间 {fmt_dt(pick.valid_dt)}）。"
        ]
        if pick.valid_dt != candidate:
            if exceeds_forecast_range(candidate, pick.latest_issue_dt):
                notes.append(
                    f"逐小时降水预报只覆盖起报后1~24小时"
                    f"（当前最远可到 {fmt_dt(pick.latest_issue_dt + timedelta(hours=24))}），"
                    f"这已是时效范围内最接近的一张。"
                )
            else:
                notes.append("该时刻没有完全对应的产品，这是时间上最接近的一张。")
        return "".join(notes)

    def _build_history_notes(self, pick: ForecastPick, candidate: datetime) -> str:
        """查询已经过去的时刻时的说明文案：说清取的是当时哪一期起报的预报，而不是实况观测。"""
        notes = [
            f"您查询的 {fmt_dt(candidate)} 已经过去，为您调取当时离该时刻最近的一期预报："
            f"{fmt_dt(pick.issue_dt)} 起报的第{pick.lead_hours}小时"
            f"（有效时间 {fmt_dt(pick.valid_dt)}）。"
        ]
        if pick.valid_dt != candidate:
            notes.append("该时刻没有完全对应的产品，这是时间上最接近的一张。")
        notes.append("这是当时发布的预报产品，不是实况观测。")
        return "".join(notes)

    def _build_issue_notes(
        self,
        pick: ForecastPick,
        requested_issue_dt: datetime,
        requested_valid_dt: Optional[datetime],
        requested_lead_hours: Optional[int],
    ) -> str:
        """指定起报时间查询时的说明文案：讲清实际取到的是哪一期、第几小时。"""
        notes = [
            f"为您调取 {fmt_dt(pick.issue_dt)} 起报的第{pick.lead_hours}小时降水预报图"
            f"（有效时间 {fmt_dt(pick.valid_dt)}）。"
        ]
        if diff_minutes(pick.issue_dt, requested_issue_dt) > 0:
            notes.append(
                f"没有 {fmt_dt(requested_issue_dt)} 起报的那一期，这是发布时间最接近的一期。"
            )
        if requested_valid_dt is not None and pick.valid_dt != requested_valid_dt:
            notes.append(
                f"这一期里没有有效时间正好是 {fmt_dt(requested_valid_dt)} 的产品，"
                "这是时间上最接近的一张。"
            )
        if requested_lead_hours is not None and pick.lead_hours != requested_lead_hours:
            notes.append(
                f"这一期里没有第{requested_lead_hours}小时的产品，这是时效最接近的一张。"
            )
        return "".join(notes)

    def get_yangchenghu_precip_forecast_by_hours(
        self,
        hours: int,
        __request__=None,
        __user__: dict = {},
        __metadata__: dict = {},
    ) -> str:
        """
        获取阳澄湖地区未来 X 小时的降水预报图。计算方式是"当前时间 + X 小时"，
        再拿这个具体时间点去逐小时降水预报里找有效时间对应的那张图（跟按具体时间点查询是同一套逻辑）。
        当用户问"阳澄湖未来3小时降水情况"、"阳澄湖地区未来12小时降水预报"等，
        明确给出了具体小时数 X 时调用本工具。
        本工具总会返回一张预报图，并附带一句说明（当前时间、目标时刻、这张图是哪一期起报的
        第几小时），请原样转述这句说明。注意：产品逐小时滚动生成，取到的可能是上一个整点起报的
        那一期，这是正常节奏，不要自行改写成"最新产品尚未生成""数据缺失"之类会让用户以为
        系统故障的说法。如果 X 超出了预报时效范围（逐小时预报只覆盖起报后1~24小时，比如问
        "未来36小时"），说明里会额外提示并给出最接近的一张，这一条务必一并转述，不要略过。

        :param hours: 未来第几个小时，正整数，通常在 1~24 之间。例如问"未来3小时"传 3。
        """
        now = datetime.now()
        candidate = round_to_nearest_hour(now) + timedelta(hours=hours)
        pick = find_forecast_by_time(
            self.valves.root_dir, candidate, self.valves.max_fallback_periods
        )
        if pick is None:
            return _err(
                f"在目录 {self.valves.root_dir} 下没有找到任何符合日期格式的预报文件夹，"
                "或近期文件夹里都没有逐小时降水预报图。"
            )

        note = self._build_forecast_notes(
            pick,
            candidate,
            f"当前时间 {fmt_dt(now)}，未来{hours}小时对应 {fmt_dt(candidate)}",
        )

        label = (
            f"阳澄湖地区降水预报（有效时间：{fmt_dt(pick.valid_dt)}，"
            f"{fmt_dt(pick.issue_dt)} 起报第{pick.lead_hours}小时）"
        )
        return self._upload_and_build_reply(
            __request__,
            __user__,
            __metadata__,
            pick.folder_path,
            pick.filename,
            label,
            note,
        )

    def get_yangchenghu_precip_forecast_by_time(
        self,
        time_str: str,
        __request__=None,
        __user__: dict = {},
        __metadata__: dict = {},
    ) -> str:
        """
        根据用户指定的具体时间点，获取阳澄湖地区对应时刻的降水预报图（按文件名携带的有效时间
        匹配最接近的一张）。未来的时刻在最新一期里找；已经过去的时刻（例如"8月14日20时"、
        "昨天下午3点"）则自动回到历史期次里，取当时离该时刻最近的一期起报的短时效预报。
        当用户问"今晚22:00阳澄湖降水情况"、"阳澄湖明天8点会不会下雨"、"阳澄湖8月14日20时降水情况"等，
        指定了具体时间点、且没有指定起报时间时调用本工具（如果用户明确说了"某时起报"，
        请改用 get_yangchenghu_precip_forecast_by_issue_time）。
        本工具总会返回一张预报图，并附带一句说明（查询时刻、这张图是哪一期起报的第几小时），
        请原样转述这句说明。注意：产品逐小时滚动生成，取到的可能是上一个整点起报的那一期，
        这是正常节奏，不要自行改写成"最新产品尚未生成""数据缺失"之类会让用户以为系统故障的说法。
        如果查询的时间点超出了预报时效范围（逐小时预报只覆盖起报后1~24小时），说明里会额外提示
        并给出最接近的一张，这一条务必一并转述，不要略过。

        :param time_str: 用户想查询的时间点，请把"前天/昨天/今天/明天/后天"这类相对日期词也保留在
            字符串里一起传入（工具会自己解析），不要自己换算成绝对日期。例如直接传用户原话
            "今晚22点"、"明天8点"、"昨天下午3点"；也可以传更明确的格式，如 "22:00" 或 "8月14日20时"。
            查询历史时刻时请务必带上日期，否则只有时分会被当成最近的未来时刻。
        """
        target = parse_target_time(time_str)
        if target is None:
            return _err(
                f"无法从 “{time_str}” 中解析出具体的时分。请换一种更明确的时间表达方式，"
                "例如 “22:00” 或 “8月6日22:00”。"
            )

        latest = find_latest_folder(self.valves.root_dir)
        if latest is None:
            return _err(
                f"在目录 {self.valves.root_dir} 下没有找到任何符合日期格式的预报文件夹。"
            )
        latest_issue_dt, _latest_folder_path = latest

        candidate = resolve_target_datetime(latest_issue_dt, target)
        if candidate <= latest_issue_dt:
            pick = find_history_forecast_by_valid_time(self.valves.root_dir, candidate)
            if pick is None:
                return _err(
                    f"在目录 {self.valves.root_dir} 下没有找到任何符合日期格式的预报文件夹，"
                    "或近期文件夹里都没有逐小时降水预报图。"
                )
            note = self._build_history_notes(pick, candidate)
        else:
            pick = find_forecast_by_time(
                self.valves.root_dir, candidate, self.valves.max_fallback_periods
            )
            if pick is None:
                return _err(
                    f"在目录 {self.valves.root_dir} 下没有找到任何符合日期格式的预报文件夹，"
                    "或近期文件夹里都没有逐小时降水预报图。"
                )
            note = self._build_forecast_notes(
                pick, candidate, f"您查询的时间为 {fmt_dt(candidate)}"
            )

        label = (
            f"阳澄湖地区降水预报（有效时间：{fmt_dt(pick.valid_dt)}，"
            f"{fmt_dt(pick.issue_dt)} 起报第{pick.lead_hours}小时）"
        )
        return self._upload_and_build_reply(
            __request__,
            __user__,
            __metadata__,
            pick.folder_path,
            pick.filename,
            label,
            note,
        )

    def get_yangchenghu_precip_forecast_by_issue_time(
        self,
        issue_time_str: str,
        valid_time_str: str = "",
        hours: int = 0,
        __request__=None,
        __user__: dict = {},
        __metadata__: dict = {},
    ) -> str:
        """
        按用户指定的起报时间，获取阳澄湖地区某一期逐小时降水预报图（可查历史期次）。
        当用户问"阳澄湖地区8月14日20时起报XX时降水情况"、"阳澄湖昨天20时起报的第3小时预报"、
        "调取8月14日20时起报的阳澄湖降水预报"等，明确给出了起报/发布时间时调用本工具。
        不要把"起报时间"和"有效时间"搞混：起报时间是产品发布时间，有效时间是图上对应的降水时刻。
        本工具总会返回一张预报图，并附带一句说明（实际取到的是哪一期起报的第几小时），
        请原样转述这句说明。没有完全对应的期次或时效时，会自动就近匹配，说明里会写明，不要改写成
        "产品尚未生成""数据缺失"之类会让用户以为系统故障的说法。

        :param issue_time_str: 起报/发布时间，请把"前天/昨天/今天"这类相对日期词也保留在字符串里
            一起传入。例如 "8月14日20时"、"昨天20点"、"2026-08-14 20:00"。
        :param valid_time_str: 可选。想看这一期里哪一个有效时刻的图，例如 "22时"、"8月15日08时"。
            只给了时分时，按起报当天理解；若该时刻不晚于起报时间，则顺延到次日。
            用户没指定有效时间、也没指定时效小时数时，传空字符串即可。
        :param hours: 可选。这一期的第几个预报时效，正整数，通常在 1~24 之间。
            例如"起报第3小时"传 3。未指定时传 0。若同时给了 valid_time_str 和 hours，以 hours 为准。
        """
        issue_target = parse_target_time(issue_time_str)
        if issue_target is None:
            return _err(
                f"无法从 “{issue_time_str}” 中解析出起报时间。请换一种更明确的表达方式，"
                "例如 “8月14日20时” 或 “昨天20点”。"
            )

        latest = find_latest_folder(self.valves.root_dir)
        if latest is None:
            return _err(
                f"在目录 {self.valves.root_dir} 下没有找到任何符合日期格式的预报文件夹。"
            )
        latest_issue_dt, _latest_folder_path = latest

        requested_issue_dt = resolve_past_datetime(latest_issue_dt, issue_target)

        requested_lead_hours: Optional[int] = hours if hours and hours > 0 else None
        requested_valid_dt: Optional[datetime] = None
        if requested_lead_hours is None and valid_time_str.strip():
            valid_target = parse_target_time(valid_time_str)
            if valid_target is None:
                return _err(
                    f"无法从 “{valid_time_str}” 中解析出有效时间。请换一种更明确的表达方式，"
                    "例如 “22时” 或 “8月15日08时”；也可以改传 hours 表示第几个预报时效。"
                )
            requested_valid_dt = resolve_target_datetime(requested_issue_dt, valid_target)

        pick = find_forecast_by_issue_time(
            self.valves.root_dir,
            requested_issue_dt,
            valid_dt=requested_valid_dt,
            lead_hours=requested_lead_hours,
            max_fallback_periods=self.valves.max_fallback_periods,
        )
        if pick is None:
            return _err(
                f"在目录 {self.valves.root_dir} 下没有找到 {fmt_dt(requested_issue_dt)} "
                "附近的逐小时降水预报图。"
            )

        note = self._build_issue_notes(
            pick, requested_issue_dt, requested_valid_dt, requested_lead_hours
        )
        label = (
            f"阳澄湖地区降水预报（有效时间：{fmt_dt(pick.valid_dt)}，"
            f"{fmt_dt(pick.issue_dt)} 起报第{pick.lead_hours}小时）"
        )
        return self._upload_and_build_reply(
            __request__,
            __user__,
            __metadata__,
            pick.folder_path,
            pick.filename,
            label,
            note,
        )

    def get_yangchenghu_station_precip_realtime_and_forecast(
        self,
        time_str: str = "",
        __request__=None,
        __user__: dict = {},
        __metadata__: dict = {},
    ) -> str:
        """
        获取阳澄湖镇各站降水实况+预报累计图（该产品每小时滚动生成）。
        未指定时间时取当前已生成的最近一期；指定了时间（例如"8月14日20时"、"昨天20点"）时，
        取该发布时间对应的历史一期。
        当用户问"阳澄湖镇各站降水实况和预报"、"阳澄湖各站雨量实况"、"阳澄湖镇8月14日20时降水实况+预报"
        等，要看各站累计图而不是逐小时预报场时调用本工具。
        返回内容里会带上这一期的发布时间，请原样转述，不要描述成"产品未生成"。

        :param time_str: 可选。想查询的产品发布时间。不指定时传空字符串，表示取最新一期。
            请把"前天/昨天/今天"这类相对日期词也保留在字符串里一起传入，例如 "8月14日20时"、
            "昨天20点"。查询历史期次时请务必带上日期。
        """
        if time_str.strip():
            target = parse_target_time(time_str)
            if target is None:
                return _err(
                    f"无法从 “{time_str}” 中解析出具体的时分。请换一种更明确的时间表达方式，"
                    "例如 “8月14日20时” 或 “昨天20点”。"
                )
            latest = find_latest_folder(self.valves.root_dir)
            if latest is None:
                return _err(
                    f"在目录 {self.valves.root_dir} 下没有找到任何符合日期格式的预报文件夹。"
                )
            requested_issue_dt = resolve_past_datetime(latest[0], target)
            pick = find_cumulative_by_issue_time(
                self.valves.root_dir,
                requested_issue_dt,
                self.valves.max_fallback_periods,
            )
            if pick is None:
                return _err(
                    f"在目录 {self.valves.root_dir} 下没有找到 {fmt_dt(requested_issue_dt)} "
                    "附近的各站降水实况+预报累计图。"
                )
            if diff_minutes(pick.issue_dt, requested_issue_dt) > 0:
                note = (
                    f"没有 {fmt_dt(requested_issue_dt)} 发布的一期，"
                    f"为您调取发布时间最接近的 {fmt_dt(pick.issue_dt)} 这一期。"
                )
            else:
                note = f"为您调取 {fmt_dt(pick.issue_dt)} 发布的阳澄湖镇各站降水实况+预报。"
        else:
            pick = find_cumulative_with_fallback(
                self.valves.root_dir, self.valves.max_fallback_periods
            )
            if pick is None:
                return _err(
                    f"在目录 {self.valves.root_dir} 下没有找到任何符合日期格式的预报文件夹，"
                    "或近期文件夹里都没有各站降水实况+预报累计图。"
                )
            note = f"该产品每小时更新一次，当前为 {fmt_dt(pick.issue_dt)} 发布的一期。"

        label = f"阳澄湖镇各站降水实况+预报（发布于 {fmt_dt(pick.issue_dt)}）"
        return self._upload_and_build_reply(
            __request__,
            __user__,
            __metadata__,
            pick.folder_path,
            pick.filename,
            label,
            note,
        )
