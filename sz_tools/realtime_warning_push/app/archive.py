"""推送文案归档：每次推送另存一份 TXT 到本地产品目录。

与企业微信推送解耦，落盘失败只记日志。目录经 docker-compose 挂到宿主机
（默认 /root/opt/data/product/obs-warning-push），文件按触发时刻平铺命名，超量按最旧清理。
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Optional

from .config import ArchiveSettings

log = logging.getLogger(__name__)


class ProductArchive:
    def __init__(self, settings: ArchiveSettings):
        self.s = settings

    @property
    def enabled(self) -> bool:
        return bool(self.s.enabled and self.s.output_dir)

    def save_text(self, *, base_name: str, text: str) -> Optional[str]:
        """写出 {base_name}.txt，返回文件路径；未启用或失败返回 None。"""
        if not self.enabled:
            return None
        out_dir = Path(self.s.output_dir)
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            log.error("创建产品归档目录失败 %s: %s", out_dir, e)
            return None

        path = out_dir / f"{base_name}.txt"
        try:
            data = text.encode("utf-8")
            # 先写 .tmp 再 rename，保证消费方读到的文件完整。
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_bytes(data)
            os.replace(tmp, path)
            log.info("产品归档写入成功: %s (%d bytes)", path, len(data))
        except Exception as e:
            log.error("产品归档写入失败 %s: %s", path, e)
            return None

        self._prune(out_dir)
        return str(path)

    def _prune(self, out_dir: Path) -> None:
        """只保留最新 max_keep 个 txt（<=0 表示不清理）。"""
        if self.s.max_keep <= 0:
            return
        try:
            files = sorted(out_dir.glob("*.txt"), key=lambda p: p.stat().st_mtime)
            for p in files[: max(0, len(files) - self.s.max_keep)]:
                p.unlink(missing_ok=True)
        except Exception as e:
            log.warning("清理旧归档文件失败 %s: %s", out_dir, e)
