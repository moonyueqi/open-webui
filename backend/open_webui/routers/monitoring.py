import os
import re
import logging
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import FileResponse
from pydantic import BaseModel

from open_webui.models.users import UserModel
from open_webui.models.monitoring import (
    GroundAlarms,
    LightningPushes,
    LightningJumpEvents,
    GroundAlarmListResponse,
    GroundAlarmSummaryResponse,
    LightningPushListResponse,
    LightningPushDetailResponse,
    AlertFeedItem,
    AlertFeedResponse,
    format_ground_alarm_text,
    format_lightning_event_text,
)
from open_webui.utils.auth import get_verified_user
from open_webui.utils.monitoring_ingest import MONITORING_DATA_ROOT
from open_webui.constants import ERROR_MESSAGES

log = logging.getLogger(__name__)

router = APIRouter()


####################
# 地面监测 - 自动站报警
####################


@router.get("/ground/alarms", response_model=GroundAlarmListResponse)
async def get_ground_alarms(
    level: Optional[list[str]] = Query(default=None),
    county: Optional[str] = None,
    station_id: Optional[str] = None,
    start: Optional[int] = None,
    end: Optional[int] = None,
    latest_only: bool = True,
    skip: int = 0,
    limit: int = 50,
    user: UserModel = Depends(get_verified_user),
):
    return GroundAlarms.list_alarms(
        level=level,
        county=county,
        station_id=station_id,
        start=start,
        end=end,
        latest_only=latest_only,
        skip=skip,
        limit=limit,
    )


@router.get("/ground/summary", response_model=GroundAlarmSummaryResponse)
async def get_ground_summary(user: UserModel = Depends(get_verified_user)):
    return GroundAlarms.get_summary()


@router.get("/ground/alarms/{id}")
async def get_ground_alarm_by_id(id: str, user: UserModel = Depends(get_verified_user)):
    alarm = GroundAlarms.get_by_id(id)
    if not alarm:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND
        )
    return alarm


####################
# 高空预警 - 闪电跳增预警
####################


@router.get("/lightning/pushes", response_model=LightningPushListResponse)
async def get_lightning_pushes(
    skip: int = 0,
    limit: int = 30,
    user: UserModel = Depends(get_verified_user),
):
    return LightningPushes.list_pushes(skip=skip, limit=limit)


@router.get("/lightning/pushes/{id}", response_model=LightningPushDetailResponse)
async def get_lightning_push_detail(id: str, user: UserModel = Depends(get_verified_user)):
    push = LightningPushes.get_by_id(id)
    if not push:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND
        )
    events = LightningJumpEvents.get_by_push(id)
    return LightningPushDetailResponse(push=push, events=events)


@router.get("/lightning/pushes/{id}/image")
async def get_lightning_push_image(id: str, user: UserModel = Depends(get_verified_user)):
    push = LightningPushes.get_by_id(id)
    if not push or not push.png_path:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND
        )
    # png_path 是相对 MONITORING_DATA_ROOT 的相对路径，拼回绝对路径再校验存在性，
    # 避免相对路径穿越到数据根目录之外。
    root = os.path.abspath(MONITORING_DATA_ROOT)
    abs_path = os.path.abspath(os.path.join(root, push.png_path))
    if not abs_path.startswith(root) or not os.path.isfile(abs_path):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND
        )
    return FileResponse(abs_path, media_type="image/png")


####################
# 京津冀预警图
####################
# 数据湖挂载到服务器本地的目录，直接读文件不落库：
#   {JJJ_WARNING_PIC_ROOT}/{YYYY-MM-DD}/warning_JJJ_{YYYYMMDDHHMMSS}.color.png

JJJ_WARNING_PIC_ROOT = os.getenv("JJJ_WARNING_PIC_ROOT", "/O9000/WARNING/PIC")

JJJ_DATE_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
JJJ_FILENAME_RE = re.compile(r"^warning_JJJ_(\d{14})\.color\.png$")


class JjjLatestResponse(BaseModel):
    available: bool
    filename: Optional[str] = None
    taken_at: Optional[int] = None  # epoch 纳秒，与其它监测接口的时间单位一致


def _find_latest_jjj_image() -> Optional[str]:
    """返回最新一张京津冀预警图的文件名。

    日期目录倒序扫，命中第一个含有效图片的目录即停（当天没预警时目录可能
    不存在或为空，继续往前找）。文件名里的 14 位时间戳按字典序比较即时间序。
    """
    root = JJJ_WARNING_PIC_ROOT
    if not os.path.isdir(root):
        return None
    try:
        date_dirs = sorted(
            (d for d in os.listdir(root) if JJJ_DATE_DIR_RE.match(d)),
            reverse=True,
        )
    except OSError:
        return None
    for date_dir in date_dirs:
        try:
            names = [
                n
                for n in os.listdir(os.path.join(root, date_dir))
                if JJJ_FILENAME_RE.match(n)
            ]
        except OSError:
            continue
        if names:
            return max(names)
    return None


def _jjj_taken_at_ns(filename: str) -> Optional[int]:
    m = JJJ_FILENAME_RE.match(filename)
    if not m:
        return None
    try:
        dt = datetime.strptime(m.group(1), "%Y%m%d%H%M%S")
        return int(dt.timestamp() * 1_000_000_000)
    except ValueError:
        return None


@router.get("/jjj/latest", response_model=JjjLatestResponse)
async def get_jjj_latest(user: UserModel = Depends(get_verified_user)):
    filename = _find_latest_jjj_image()
    if not filename:
        return JjjLatestResponse(available=False)
    return JjjLatestResponse(
        available=True, filename=filename, taken_at=_jjj_taken_at_ns(filename)
    )


@router.get("/jjj/image/{filename}")
async def get_jjj_image(
    filename: str, user: UserModel = Depends(get_verified_user)
):
    # 文件名必须完全匹配产品命名规则，天然杜绝路径穿越；
    # 落盘日期目录直接由文件名里的时间戳推出，不需要再扫目录。
    m = JJJ_FILENAME_RE.match(filename)
    if not m:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND
        )
    ts = m.group(1)
    date_dir = f"{ts[:4]}-{ts[4:6]}-{ts[6:8]}"
    path = os.path.join(JJJ_WARNING_PIC_ROOT, date_dir, filename)
    if not os.path.isfile(path):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=ERROR_MESSAGES.NOT_FOUND
        )
    return FileResponse(path, media_type="image/png")


####################
# 侧边栏播报 Feed（地面+高空合并，最新优先）
####################


@router.get("/alerts/feed", response_model=AlertFeedResponse)
async def get_alerts_feed(
    limit: int = 5,
    user: UserModel = Depends(get_verified_user),
):
    items: list[AlertFeedItem] = []

    for alarm in GroundAlarms.get_latest_feed_items(limit=limit):
        level_map = {"蓝": "info", "黄": "warning", "橙": "danger", "红": "danger"}
        items.append(
            AlertFeedItem(
                id=f"ground-{alarm.id}",
                type="ground",
                level=level_map.get(alarm.level or "", "info"),
                text=format_ground_alarm_text(alarm),
                target=f"/monitoring/ground?alarm_id={alarm.id}",
                record_id=alarm.id,
                occurred_at=alarm.observed_at,
            )
        )

    for event, push in LightningJumpEvents.get_recent_events(limit=limit):
        items.append(
            AlertFeedItem(
                id=f"lightning-{event.id}",
                type="lightning",
                level="warning",
                text=format_lightning_event_text(event),
                target=(
                    f"/monitoring/upper-air/lightning-jump"
                    f"?push_id={push.id}&event_id={event.id}"
                ),
                record_id=event.id,
                occurred_at=push.push_time or push.created_at,
            )
        )

    items.sort(key=lambda i: i.occurred_at, reverse=True)
    return AlertFeedResponse(items=items[:limit])
