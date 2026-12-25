"""气象产品浏览接口：短临提醒（雷达推送）与实况监测（实况告警）。

产品由 sz_tools 下两个独立的推送服务生成，每次推送把文案（和雷达图）落到宿主机
目录，本容器只读挂载（见仓库根目录 docker-compose.yaml 的 volumes）：

  短临提醒 nowcast  /app/backend/data/product/radar-push
      radar_YYYYMMDD_HHMM.txt + radar_YYYYMMDD_HHMM.png
  实况监测 monitor  /app/backend/data/product/obs-warning-push
      obswarn_YYYYMMDD_HHMM.txt

文件名里的时间戳是观测时刻（北京时）。本接口只做"列目录 + 读文件"，文案的分段解析
交给前端（两个产品的文案格式一致：【标题】+ 若干「▶ 段落名：内容」）。
"""

from __future__ import annotations

import logging
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Response, status
from fastapi.responses import FileResponse
from pydantic import BaseModel

from open_webui.env import DATA_DIR
from open_webui.utils.auth import get_verified_user

log = logging.getLogger(__name__)

router = APIRouter()

# 产品 id 即文件名里的时间戳部分：YYYYMMDD_HHMM。用它做白名单校验，杜绝路径穿越。
PRODUCT_ID_RE = re.compile(r"^\d{8}_\d{4}$")

DEFAULT_PRODUCT_DIR = DATA_DIR / "product"


@dataclass(frozen=True)
class ProductKind:
    key: str
    name: str
    directory: Path
    prefix: str
    has_image: bool
    # 有配图的产品：txt 与 png 是两次写盘，只有两份都在才算一期完整产品。
    # 但推送侧渲染雷达图失败时会只有 txt（见 radar_push 的 archive.save_alert），
    # 那种情况不能永久不显示——txt 落盘超过这个秒数仍没等到图，就认为这期确实没有图。
    image_grace_sec: int = 180


PRODUCT_KINDS = {
    "nowcast": ProductKind(
        key="nowcast",
        name="短临提醒",
        directory=Path(
            os.environ.get(
                "NOWCAST_PRODUCT_DIR", str(DEFAULT_PRODUCT_DIR / "radar-push")
            )
        ),
        prefix="radar_",
        has_image=True,
    ),
    "monitor": ProductKind(
        key="monitor",
        name="实况监测",
        directory=Path(
            os.environ.get(
                "MONITOR_PRODUCT_DIR", str(DEFAULT_PRODUCT_DIR / "obs-warning-push")
            )
        ),
        prefix="obswarn_",
        has_image=False,
    ),
}


class ProductItem(BaseModel):
    id: str
    time: str          # ISO 本地时间字符串，如 2026-08-15T14:30
    label: str         # 展示用，如 08-15 14:30
    has_image: bool


class ProductDetail(ProductItem):
    text: str


class ProductListResponse(BaseModel):
    kind: str
    name: str
    items: List[ProductItem]


class ProductSummaryItem(BaseModel):
    kind: str
    name: str
    latest_id: Optional[str] = None
    latest_label: Optional[str] = None


class ProductSummaryResponse(BaseModel):
    items: List[ProductSummaryItem]


def _get_kind(kind: str) -> ProductKind:
    product = PRODUCT_KINDS.get(kind)
    if product is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"未知的产品类型：{kind}"
        )
    return product


def _validate_id(product_id: str) -> str:
    if not PRODUCT_ID_RE.match(product_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="产品编号格式不正确（应为 YYYYMMDD_HHMM）",
        )
    return product_id


def _image_path(product: ProductKind, product_id: str) -> Path:
    return product.directory / f"{product.prefix}{product_id}.png"


def _build_item(product: ProductKind, product_id: str) -> ProductItem:
    y, mo, d = product_id[0:4], product_id[4:6], product_id[6:8]
    hh, mi = product_id[9:11], product_id[11:13]
    return ProductItem(
        id=product_id,
        time=f"{y}-{mo}-{d}T{hh}:{mi}",
        label=f"{mo}-{d} {hh}:{mi}",
        has_image=product.has_image and _image_path(product, product_id).is_file(),
    )


def _list_ids(product: ProductKind, limit: Optional[int] = None) -> List[str]:
    """目录内的产品编号，按时间从新到旧。目录不存在（未挂载）时返回空列表。

    配图产品在图未落盘期间不列出，避免推送刚写完 txt、png 还没写完的一瞬间被
    前端抓到、显示成一期没有图的产品。

    编号先排序再逐个做「配图是否就绪」检查，凑够 limit 个就停：目录里可能积压上千期，
    而调用方（列表最多几十条、汇总只要 1 条）从不需要全部，这样能省掉绝大部分 stat。
    """
    if not product.directory.is_dir():
        log.debug("产品目录不存在，返回空列表: %s", product.directory)
        return []

    candidates = []
    for path in product.directory.glob(f"{product.prefix}*.txt"):
        product_id = path.stem[len(product.prefix) :]
        if PRODUCT_ID_RE.match(product_id):
            candidates.append((product_id, path))
    candidates.sort(reverse=True)

    now = time.time()
    ids: List[str] = []
    for product_id, path in candidates:
        if product.has_image and not _image_path(product, product_id).is_file():
            try:
                age = now - path.stat().st_mtime
            except OSError:
                continue
            if age < product.image_grace_sec:
                log.debug("产品 %s 的图还未落盘（%.0fs），本次不列出", product_id, age)
                continue
        ids.append(product_id)
        if limit is not None and len(ids) >= limit:
            break
    return ids


@router.get("/", response_model=ProductSummaryResponse)
async def get_product_summary(response: Response, user=Depends(get_verified_user)):
    """各产品最新一期的编号，供侧边栏做未读提示。

    很轻量：只列目录、不读文件内容，适合前端每分钟轮询一次。
    注意必须声明在 /{kind} 之前，否则会被后者抢先匹配。
    """
    response.headers["Cache-Control"] = "no-store"
    items = []
    for product in PRODUCT_KINDS.values():
        ids = _list_ids(product, limit=1)
        latest = ids[0] if ids else None
        items.append(
            ProductSummaryItem(
                kind=product.key,
                name=product.name,
                latest_id=latest,
                latest_label=_build_item(product, latest).label if latest else None,
            )
        )
    return ProductSummaryResponse(items=items)


@router.get("/{kind}", response_model=ProductListResponse)
async def get_product_list(
    kind: str, response: Response, limit: int = 60, user=Depends(get_verified_user)
):
    # 列表分钟级更新，禁止任何一级缓存，避免浏览器/代理拿到过期的期次
    response.headers["Cache-Control"] = "no-store"
    product = _get_kind(kind)
    limit = max(1, min(limit, 500))
    items = [_build_item(product, i) for i in _list_ids(product, limit=limit)]
    return ProductListResponse(kind=product.key, name=product.name, items=items)


@router.get("/{kind}/{product_id}", response_model=ProductDetail)
async def get_product(
    kind: str, product_id: str, response: Response, user=Depends(get_verified_user)
):
    """取一期产品的文案；product_id 传 latest 表示最新一期。"""
    response.headers["Cache-Control"] = "no-store"
    product = _get_kind(kind)

    if product_id == "latest":
        ids = _list_ids(product, limit=1)
        if not ids:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="暂无产品"
            )
        product_id = ids[0]
    else:
        _validate_id(product_id)

    path = product.directory / f"{product.prefix}{product_id}.txt"
    if not path.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="产品不存在")

    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except Exception as e:
        log.exception("读取产品文件失败 %s", path)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"读取失败：{e}"
        )

    item = _build_item(product, product_id)
    return ProductDetail(**item.model_dump(), text=text)


@router.get("/{kind}/{product_id}/image")
async def get_product_image(
    kind: str, product_id: str, user=Depends(get_verified_user)
):
    product = _get_kind(kind)
    _validate_id(product_id)

    path = _image_path(product, product_id)
    if not product.has_image or not path.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="图片不存在")

    return FileResponse(path, media_type="image/png")
