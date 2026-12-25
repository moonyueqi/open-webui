"""企业微信群机器人 Webhook 推送（文本/图片），支持多 webhook 依次推送。"""

from __future__ import annotations

import base64
import hashlib
import logging
from typing import List, Optional, Union

import requests

log = logging.getLogger(__name__)

_MAX_IMAGE_BYTES = 2 * 1024 * 1024  # 企业微信图片上限 2MB


class WecomNotifier:
    def __init__(self, webhook_urls: Union[str, List[str]], timeout: int = 15):
        if isinstance(webhook_urls, str):
            webhook_urls = [webhook_urls] if webhook_urls else []
        self.webhook_urls: List[str] = [u for u in webhook_urls if u]
        self.timeout = timeout

    @property
    def enabled(self) -> bool:
        return bool(self.webhook_urls)

    def _post_one(self, url: str, payload: dict) -> bool:
        try:
            resp = requests.post(url, json=payload, timeout=self.timeout)
            data = resp.json()
        except Exception as e:
            log.error("企业微信推送请求失败(%s): %s", url, e)
            return False
        if data.get("errcode") != 0:
            log.error("企业微信推送返回错误(%s): %s", url, data)
            return False
        return True

    def _post(self, payload: dict) -> bool:
        """依次推送到所有已配置的 webhook，全部成功才返回 True。

        单个群失败不跳过其余群；整体失败交调用方重试，重试对所有 webhook 再推一遍，
        已成功的群可能收到重复消息（为不漏推接受的代价）。
        """
        if not self.enabled:
            log.warning("WECOM_WEBHOOK_URL 未配置，跳过推送（payload msgtype=%s）",
                        payload.get("msgtype"))
            return False
        ok_all = True
        for url in self.webhook_urls:
            if not self._post_one(url, payload):
                ok_all = False
        return ok_all

    def send_text(self, content: str) -> bool:
        return self._post({"msgtype": "text", "text": {"content": content}})

    def send_markdown(self, content: str) -> bool:
        return self._post({"msgtype": "markdown", "markdown": {"content": content}})

    def send_image(self, png_bytes: bytes) -> bool:
        if len(png_bytes) > _MAX_IMAGE_BYTES:
            log.error("图片 %d 字节超过企业微信 2MB 限制，跳过图片推送", len(png_bytes))
            return False
        b64 = base64.b64encode(png_bytes).decode("ascii")
        md5 = hashlib.md5(png_bytes).hexdigest()
        return self._post({"msgtype": "image", "image": {"base64": b64, "md5": md5}})

    def send_alert(self, text: str, png_bytes: Optional[bytes] = None) -> bool:
        ok_text = self.send_text(text)
        ok_img = True
        if png_bytes is not None:
            ok_img = self.send_image(png_bytes)
        return ok_text and ok_img
