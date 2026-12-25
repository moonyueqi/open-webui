"""把每次推送的结果（文案 TXT + 雷达图 PNG）另存到本地产品目录。

目录经 docker-compose 挂到宿主机（默认 /root/opt/data/product/radar-push）供其它系统读取；
与企业微信/FTP 解耦，落盘失败只记日志。文件按观测时间平铺命名，超量按最旧优先清理。
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import List, Optional

from .config import ArchiveSettings

log = logging.getLogger(__name__)


def _write_atomic(path: Path, data: bytes) -> None:
    """先写 .tmp 再 rename：下游按"文件是否存在"消费，直接写会读到半张图。"""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


class ProductArchive:
    def __init__(self, settings: ArchiveSettings):
        self.s = settings

    @property
    def enabled(self) -> bool:
        return bool(self.s.enabled and self.s.output_dir)

    def save_alert(
        self,
        *,
        base_name: str,
        text: str,
        png_bytes: Optional[bytes] = None,
    ) -> List[str]:
        """写出 {base_name}.txt 与 {base_name}.png，返回实际写成功的文件路径。"""
        if not self.enabled:
            return []
        out_dir = Path(self.s.output_dir)
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            log.error("创建产品归档目录失败 %s: %s", out_dir, e)
            return []

        saved: List[str] = []
        items: List[tuple[str, bytes]] = [(f"{base_name}.txt", text.encode("utf-8"))]
        if png_bytes:
            items.append((f"{base_name}.png", png_bytes))
        for name, data in items:
            path = out_dir / name
            try:
                _write_atomic(path, data)
                saved.append(str(path))
                log.info("产品归档写入成功: %s (%d bytes)", path, len(data))
            except Exception as e:
                log.error("产品归档写入失败 %s: %s", path, e)

        self._prune(out_dir)
        return saved

    def _prune(self, out_dir: Path) -> None:
        """按后缀分别保留最新 max_keep 个文件（<=0 表示不清理）。"""
        if self.s.max_keep <= 0:
            return
        for pattern in ("*.txt", "*.png"):
            try:
                files = sorted(out_dir.glob(pattern), key=lambda p: p.stat().st_mtime)
                for p in files[: max(0, len(files) - self.s.max_keep)]:
                    p.unlink(missing_ok=True)
            except Exception as e:
                log.warning("清理旧归档文件失败 %s/%s: %s", out_dir, pattern, e)
