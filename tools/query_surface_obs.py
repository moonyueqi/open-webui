"""
title: 北京地面实况查询
description: 按省名检索北京全部站点的某一时次地面实况，并整理成表格
"""
import hashlib
import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
from urllib.request import urlopen

from pydantic import BaseModel, Field


# 省名在实况里可能写成「北京」或「北京市」，两个都收。
BEIJING_PROVINCE = "Province:北京,北京市"

# 区县、站名用于表格；其余是这次要看的实况。
ELEMENTS = ",".join(
    [
        "Station_Id_C",
        "Station_Name",
        "Cnty",
        "Province",
        "TEM",
        "TEM_Max_24h",
        "TEM_Min_24h",
        "PRE_1h",
        "PRE_3h",
        "PRE_6h",
        "PRE_12h",
        "PRE_24h",
        "WIN_S_Inst_Max",
    ]
)

_BEIJING = timezone(timedelta(hours=8))
_UTC_STANDARDS = {"utc", "world", "gmt", "世界时", "世界时间"}


def resolve_utc_times(
    times: str = "",
    time_standard: str = "beijing",
    hour: int = -1,
    day: int = 0,
    month: int = 0,
    year: int = 0,
    now: datetime | None = None,
) -> tuple[str, str | None]:
    """把查询时次换成天擎要求的世界时。没说月份时用当前北京月，不接受模型猜的月份。"""
    use_utc = str(time_standard or "").strip().lower().replace(" ", "") in _UTC_STANDARDS
    zone = timezone.utc if use_utc else _BEIJING
    current = now.astimezone(zone) if now is not None else datetime.now(zone)
    has_parts = int(day or 0) > 0 or int(month or 0) > 0 or int(year or 0) > 0 or int(hour if hour is not None else -1) >= 0
    if has_parts:
        return _from_calendar_parts(int(year or 0), int(month or 0), int(day or 0), int(hour if hour is not None else -1), current)

    if not str(times or "").strip():
        clock = (current - timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
        return clock.astimezone(timezone.utc).strftime("%Y%m%d%H0000"), None

    parsed = _parse_clock(str(times).strip())
    if parsed is None:
        return "", (
            f"无法识别时次「{times}」。用户只说「27日08时」时请传 day=27、hour=8，"
            "month 和 year 留 0，不要自行补月份。"
        )
    clock = parsed.replace(tzinfo=zone, minute=0, second=0, microsecond=0)
    return clock.astimezone(timezone.utc).strftime("%Y%m%d%H0000"), None


def _from_calendar_parts(year: int, month: int, day: int, hour: int, current: datetime) -> tuple[str, str | None]:
    year_specified = year > 0
    month_specified = month > 0
    day_specified = day > 0
    hour_specified = hour >= 0
    resolved_year = year if year_specified else current.year
    resolved_month = month if month_specified else current.month
    resolved_day = day if day_specified else current.day
    # 说了日期但没说钟点时，用该日北京时 08 时。
    resolved_hour = hour if hour_specified else (8 if day_specified else current.hour)
    if not 0 <= resolved_hour <= 23:
        return "", f"小时「{hour}」不在 0 到 23 之间。"
    try:
        clock = datetime(resolved_year, resolved_month, resolved_day, resolved_hour, tzinfo=current.tzinfo)
    except ValueError:
        return "", f"没有 {resolved_year}年{resolved_month}月{resolved_day}日 这个日期。"

    if clock > current:
        if not day_specified and not month_specified and not year_specified:
            clock = clock - timedelta(days=1)
        elif not month_specified:
            clock = _previous_month(clock)
        elif not year_specified:
            try:
                clock = clock.replace(year=clock.year - 1)
            except ValueError:
                clock = clock.replace(year=clock.year - 1, day=28)
    return clock.astimezone(timezone.utc).strftime("%Y%m%d%H0000"), None


def _previous_month(clock: datetime) -> datetime:
    year = clock.year
    month = clock.month - 1
    if month == 0:
        month = 12
        year -= 1
    day = clock.day
    while day > 0:
        try:
            return clock.replace(year=year, month=month, day=day)
        except ValueError:
            day -= 1
    return clock.replace(year=year, month=month, day=1)


def _parse_clock(text: str) -> datetime | None:
    if text.isdigit():
        formats = {14: "%Y%m%d%H%M%S", 12: "%Y%m%d%H%M", 10: "%Y%m%d%H"}
        fmt = formats.get(len(text))
        if fmt is None:
            return None
        return datetime.strptime(text, fmt)
    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d %H",
        "%Y/%m/%d %H:%M:%S",
        "%Y/%m/%d %H:%M",
        "%Y/%m/%d %H",
    ):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


COLUMNS = [
    ("Cnty", "区县", False),
    ("Station_Name", "站名", False),
    ("Station_Id_C", "区站号", False),
    ("TEM", "气温(℃)", False),
    ("TEM_Max_24h", "24小时最高气温(℃)", False),
    ("TEM_Min_24h", "24小时最低气温(℃)", False),
    ("PRE_1h", "1小时降水(mm)", True),
    ("PRE_3h", "3小时降水(mm)", True),
    ("PRE_6h", "6小时降水(mm)", True),
    ("PRE_12h", "12小时降水(mm)", True),
    ("PRE_24h", "24小时降水(mm)", True),
    ("WIN_S_Inst_Max", "极大风速(m/s)", False),
]


class Tools:
    class Valves(BaseModel):
        server: str = Field(default=os.environ.get("MUSIC_SERVER", "10.224.90.120"))
        port: int = Field(default=int(os.environ.get("MUSIC_PORT", "80")))
        service_id: str = Field(default=os.environ.get("MUSIC_SERVICE_ID", "NMIC_MUSIC_CMADAAS"))
        user_id: str = Field(default=os.environ.get("MUSIC_USER", ""))
        password: str = Field(default=os.environ.get("MUSIC_PASSWORD", ""))
        timeout: int = Field(default=60)

    def __init__(self):
        self.valves = self.Valves()

    def query_beijing_surface_obs(
        self,
        hour: int = -1,
        day: int = 0,
        month: int = 0,
        year: int = 0,
        times: str = "",
        time_standard: str = "beijing",
        limit_cnt: int = 0,
    ) -> str:
        """
        查询北京地区某一时次的全部地面实况，返回可直接展示的表格。

        用户没说月份时，禁止猜测月份，禁止填写 times。
        「27日08时」传 day=27, hour=8，month 和 year 保持 0。工具会用当前北京时间的年月。
        「10月27日08时」传 month=10, day=27, hour=8。
        「2026年4月27日08时」这种用户自己说了年月的，才传 year=2026, month=4, day=27, hour=8。
        只说「08时」传 hour=8，day 保持 0。
        什么时间都没说时，hour 保持 -1，day、month、year 保持 0，工具取当前北京时的上一整点。

        hour: 小时，0 到 23。默认按北京时。没提到钟点就保持 -1。
        day: 用户说的「日」，1 到 31。没提到日期就保持 0。
        month: 只有用户明确说了月份才填 1 到 12，否则必须保持 0。
        year: 只有用户明确说了年份才填，否则必须保持 0。
        times: 不要用来补全「27日」这种缺月份的说法。仅当上面的字段都无法表达时才填完整时间。
        time_standard: 默认 beijing。只有用户明确说「世界时」或「UTC」时才传 utc。
        limit_cnt: 最大返回记录数。0 表示不限制。传入正整数时按原值发给接口，不设上限。

        固定要素：区县、站名、区站号、气温、过去24小时最高/最低气温、1/3/6/12/24小时降水、极大风速。
        请把返回的表格完整展示给用户，不要删站、不要改成概述。
        """
        if not self.valves.user_id or not self.valves.password:
            return "未配置 MUSIC_USER / MUSIC_PASSWORD"
        times, error = resolve_utc_times(times, time_standard, hour, day, month, year)
        if error:
            return error

        params = {
            "dataCode": "SURF_CHN_MUL_HOR",
            "elements": ELEMENTS,
            "times": times,
            "eleValueRanges": BEIJING_PROVINCE,
            "dataFormat": "json",
        }
        if int(limit_cnt) > 0:
            params["limitCnt"] = str(int(limit_cnt))

        try:
            raw = self._call("getSurfEleByTime", params)
        except Exception as exc:
            return f"天擎请求失败: {exc}"

        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            return raw[:4000]

        if str(payload.get("returnCode", "")) not in ("0", "0.0"):
            return (
                f"天擎返回失败，时次 {times}，"
                f"returnCode={payload.get('returnCode')}，"
                f"returnMessage={payload.get('returnMessage')}"
            )

        rows = payload.get("DS") or []
        return self._to_table(times, rows)

    def _to_table(self, times: str, rows: list) -> str:
        title = f"北京地区地面实况（{self._time_label(times)}），共 {len(rows)} 站"
        if not rows:
            return title + "。该时次没有查到省名为北京或北京市的站点。"

        rows = sorted(rows, key=lambda row: (str(row.get("Cnty") or ""), str(row.get("Station_Name") or ""), str(row.get("Station_Id_C") or "")))
        header = "| " + " | ".join(label for _, label, _ in COLUMNS) + " |"
        split = "| " + " | ".join("---" for _ in COLUMNS) + " |"
        body = []
        for row in rows:
            cells = [_cell(row.get(key), precip) for key, _, precip in COLUMNS]
            body.append("| " + " | ".join(cells) + " |")
        return "\n".join([title, "", header, split, *body])

    def _time_label(self, times: str) -> str:
        try:
            utc = datetime.strptime(times, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
        except ValueError:
            return f"世界时 {times}"
        beijing = utc.astimezone(timezone(timedelta(hours=8)))
        return f"北京时间 {beijing.strftime('%Y-%m-%d %H:%M')}，世界时 {times}"

    def _call(self, interface_id: str, params: dict) -> str:
        base = {
            "serviceNodeId": self.valves.service_id,
            "method": "callAPI_to_serializedStr",
            "userId": self.valves.user_id,
            "interfaceId": interface_id,
            "language": "Python",
            "clientversion": "V2.0.0",
            "timestamp": str(int(datetime.now().timestamp() * 1000)),
            "nonce": str(uuid.uuid1()),
        }
        signed = {**base, **params, "pwd": self.valves.password}
        sign_src = "&".join(f"{k}={signed[k]}" for k in sorted(signed))
        sign = hashlib.md5(sign_src.encode("utf-8")).hexdigest().upper()
        query = {**base, **params, "sign": sign}
        url = (
            f"http://{self.valves.server}:{self.valves.port}/music-ws/api?"
            + urlencode(query)
        )
        with urlopen(url, timeout=self.valves.timeout) as resp:
            return resp.read().decode("utf-8")


def _cell(value, precip: bool) -> str:
    if value is None:
        return "—"
    text = str(value).strip()
    if text in ("", "None", "999999", "999998", "999999.0", "999998.0"):
        return "—"
    try:
        number = float(text)
    except ValueError:
        return text.replace("|", "/")
    if number >= 999998:
        return "—"
    if precip and abs(number - 999990) < 0.1:
        return "微量"
    return f"{number:.1f}"
