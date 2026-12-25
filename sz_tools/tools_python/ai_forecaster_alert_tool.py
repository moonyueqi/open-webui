"""
title: AI预报员短临提醒工具
"""

import os
import re
import types
import mimetypes
import logging
from typing import Dict, List, Optional, Tuple

from pydantic import BaseModel, Field

log = logging.getLogger("ai_forecaster_alert_tool")


# 图片命名约定：MMDDHHMM.jpg，例如 08021536.jpg = 8月2日 15:36
FILENAME_RE = re.compile(r"^(\d{2})(\d{2})(\d{2})(\d{2})\.(jpe?g|png)$", re.IGNORECASE)

TimeTuple = Tuple[int, int, int, int]  # (month, day, hour, minute)


def _err(msg: str) -> str:
    return f"错误：{msg}"


def scan_images(image_dir: str) -> List[Tuple[TimeTuple, str]]:
    """扫描 image_dir，返回 [((month, day, hour, minute), filename), ...]，按时间升序排列。"""
    items: List[Tuple[TimeTuple, str]] = []
    if not os.path.isdir(image_dir):
        return items
    for name in os.listdir(image_dir):
        m = FILENAME_RE.match(name)
        if not m:
            continue
        month, day, hour, minute = (int(m.group(i)) for i in range(1, 5))
        items.append(((month, day, hour, minute), name))
    items.sort(key=lambda x: x[0])
    return items


def fmt_time(t: TimeTuple) -> str:
    month, day, hour, minute = t
    return f"{month:02d}月{day:02d}日 {hour:02d}:{minute:02d}"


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


def _minute_key(t: TimeTuple) -> int:
    month, day, hour, minute = t
    return ((month * 31) + day) * 1440 + hour * 60 + minute


def parse_target_time(time_str: str) -> Optional[Dict[str, Optional[int]]]:
    """
    尽力把用户给出的时间字符串解析成 {month, day, hour, minute}。
    month/day 解析不出时为 None（表示只按"几点几分"就近匹配，忽略日期）。
    完全解析不出小时分钟时返回 None。
    """
    if not time_str:
        return None
    s = time_str.strip()

    # 08021536 这种 8 位纯数字：MMDDHHMM，优先命中直接返回
    m = re.search(r"(?<!\d)(\d{8})(?!\d)", s)
    if m:
        digits = m.group(1)
        month, day, hour, minute = (
            int(digits[0:2]),
            int(digits[2:4]),
            int(digits[4:6]),
            int(digits[6:8]),
        )
        if (
            1 <= month <= 12
            and 1 <= day <= 31
            and 0 <= hour <= 23
            and 0 <= minute <= 59
        ):
            return {"month": month, "day": day, "hour": hour, "minute": minute}

    month: Optional[int] = None
    day: Optional[int] = None

    m = re.search(r"(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]", s)
    if m:
        month, day = int(m.group(1)), int(m.group(2))
    else:
        m = re.search(r"(?<!\d)(\d{1,2})[-/](\d{1,2})(?!\d)", s)
        if m:
            month, day = int(m.group(1)), int(m.group(2))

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

    if re.search(r"下午|晚上|傍晚", s) and hour < 12:
        hour += 12
    if re.search(r"凌晨", s) and hour == 12:
        hour = 0

    minute = minute or 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None

    return {"month": month, "day": day, "hour": hour, "minute": minute}


def find_latest(files: List[Tuple[TimeTuple, str]]) -> Optional[Tuple[TimeTuple, str]]:
    if not files:
        return None
    return files[-1]


def find_nearest(
    files: List[Tuple[TimeTuple, str]],
    target: Dict[str, Optional[int]],
) -> Optional[Tuple[Tuple[TimeTuple, str], int]]:
    """在 files 里找与 target 时间最接近的一张，返回 ((time, filename), 相差分钟数)。"""
    if not files:
        return None

    month, day, hour, minute = (
        target["month"],
        target["day"],
        target["hour"],
        target["minute"],
    )

    if month is not None and day is not None:
        target_key = _minute_key((month, day, hour, minute))
        best = min(files, key=lambda item: abs(_minute_key(item[0]) - target_key))
        diff = abs(_minute_key(best[0]) - target_key)
    else:
        target_minute_of_day = hour * 60 + minute

        def _diff(item: Tuple[TimeTuple, str]) -> int:
            _, _, h, mi = item[0]
            return abs((h * 60 + mi) - target_minute_of_day)

        best = min(files, key=_diff)
        diff = _diff(best)

    return best, diff


class Tools:
    class Valves(BaseModel):
        image_dir: str = Field(
            default="/app/backend/data/ai_forecaster_demo",
            description=(
                "AI预报员短临提醒推送图片所在目录（容器内的本地路径）。"
                "文件名需为 MMDDHHMM.jpg/png 格式，例如 08021536.png 表示 8月2日15:36 这一期推送。"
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
        t: TimeTuple,
        filename: str,
        note: str = "",
    ) -> str:
        image_dir = self.valves.image_dir
        file_path = os.path.join(image_dir, filename)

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
            content_type = mimetypes.guess_type(filename)[0] or "image/jpeg"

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
            log.exception("upload AI forecaster alert image failed")
            return _err(f"图片上传/生成链接失败：{e}")

        time_label = fmt_time(t)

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
            f"AI预报员短临提醒，时间：{time_label}（文件名 {filename}）。\n"
            "【重要】请在你的回复中原样输出下面这一整行 Markdown（不要修改链接、不要省略、不要转述成文字描述）。"
            f"{lead_instruction}\n\n"
            f"![AI预报员短临提醒 {time_label}]({url})"
        )

    def get_latest_ai_forecaster_alert(
        self,
        __request__=None,
        __user__: dict = {},
        __metadata__: dict = {},
    ) -> str:
        """
        获取最新一期的"AI预报员短临提醒"推送图片。
        当用户问"最新的AI预报员短临提醒"、"AI预报员最新一期预警图"、"最近一期短临预报图"等，
        且没有指定具体时间点时，调用本工具。无需任何参数。
        注意：这个产品只在雷达回波达到提醒条件时才推送，天气平稳时就不会有新的一期，
        所以最新一期离现在有一段间隔是正常的，返回内容里会给出这一期的时间，如实转述即可，
        不要描述成"产品未生成""数据缺失""系统异常"。
        """
        files = scan_images(self.valves.image_dir)
        if not files:
            return _err(
                f"在目录 {self.valves.image_dir} 下没有找到任何符合 MMDDHHMM.jpg 命名格式的图片。"
            )
        t, filename = find_latest(files)
        note = (
            f"最新一期AI预报员短临提醒的时间为 {fmt_time(t)}"
            "（该产品达到提醒条件时才推送，间隔不固定）。"
        )
        return self._upload_and_build_reply(
            __request__, __user__, __metadata__, t, filename, note
        )

    def get_ai_forecaster_alert_by_time(
        self,
        time_str: str,
        __request__=None,
        __user__: dict = {},
        __metadata__: dict = {},
    ) -> str:
        """
        根据用户指定的时间点，获取对应的"AI预报员短临提醒"推送图片。
        当用户问"获取8月2日15:36的AI预报员短临提醒"、"看一下下午3点36分的短临预警图"等，
        指定了具体时间点的请求时调用本工具。
        本工具总会返回一期推送图片：这个产品只在雷达回波达到提醒条件时才推送，时间上不连续，
        查询时刻没有推送时会自动取时间最接近的一期，并在返回内容里说明。这属于正常情况，
        不要描述成"产品未生成""数据缺失""系统异常"，按返回的说明如实转述即可。

        :param time_str: 用户想查询的时间点。请尽量转换为清晰的格式再传入，
            例如 "15:36" 或 "08-02 15:36" 或 "8月2日15:36"；也可以直接传用户原话
            （如"下午三点半"），工具会尽量解析。
        """
        target = parse_target_time(time_str)
        if target is None:
            return _err(
                f"无法从 “{time_str}” 中解析出具体的时分。请换一种更明确的时间表达方式，"
                "例如 “15:36” 或 “8月2日15:36”。"
            )

        files = scan_images(self.valves.image_dir)
        if not files:
            return _err(
                f"在目录 {self.valves.image_dir} 下没有找到任何符合 MMDDHHMM.jpg 命名格式的图片。"
            )

        result = find_nearest(files, target)
        if result is None:
            return _err("未能匹配到任何图片。")
        (t, filename), diff_minutes = result

        if diff_minutes == 0:
            note = f"您查询的 {fmt_target(target)}，对应这一期短临提醒。"
        else:
            note = (
                f"您查询的 {fmt_target(target)} 这一时刻没有推送"
                "（该产品达到提醒条件时才推送，时间上不连续），"
                f"为您调取时间最接近的一期：{fmt_time(t)}。"
            )

        return self._upload_and_build_reply(
            __request__, __user__, __metadata__, t, filename, note
        )
