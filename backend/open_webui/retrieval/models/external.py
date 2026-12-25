import logging
import requests
from typing import Optional, List, Tuple
from urllib.parse import quote


from open_webui.env import ENABLE_FORWARD_USER_INFO_HEADERS, REQUESTS_VERIFY
from open_webui.retrieval.models.base_reranker import BaseReranker
from open_webui.utils.headers import include_user_info_headers

log = logging.getLogger(__name__)


class ExternalReranker(BaseReranker):
    def __init__(
        self,
        api_key: str,
        url: str = "http://localhost:8080/v1/rerank",
        model: str = "reranker",
        timeout: Optional[int] = None,
    ):
        self.api_key = api_key
        self.url = self._normalize_url(url)
        self.model = model
        self.timeout = timeout

    @staticmethod
    def _normalize_url(url: str) -> str:
        """
        Accept either a base URL (e.g. ``https://api.siliconflow.cn/v1``)
        or a full rerank endpoint (e.g. ``https://api.siliconflow.cn/v1/rerank``)
        and always return the full rerank endpoint.

        This keeps the configuration consistent with the embedding model
        (where users provide a base URL) while remaining backward compatible
        with existing setups that already point to ``/rerank`` directly.

        阿里云百炼 / 千问平台的 OpenAI 兼容重排序接口路径是
        ``/compatible-api/v1/reranks``（复数，且不在 ``/compatible-mode/`` 下），
        所以 ``/reranks`` 结尾视为完整地址，``/compatible-api/`` 下的 base URL 补 ``/reranks``。
        """
        if not url:
            return url

        normalized = url.rstrip("/")

        lower = normalized.lower()
        if (
            lower.endswith(("/rerank", "/reranks", "/reranker"))
            or "/rerank/" in lower
            or "/reranker/" in lower
        ):
            return normalized

        if "/compatible-api/" in lower:
            return f"{normalized}/reranks"

        return f"{normalized}/rerank"

    def predict(
        self, sentences: List[Tuple[str, str]], user=None
    ) -> Optional[List[float]]:
        query = sentences[0][0]
        docs = [i[1] for i in sentences]

        payload = {
            "model": self.model,
            "query": query,
            "documents": docs,
            "top_n": len(docs),
        }

        try:
            log.info(f"ExternalReranker:predict:model {self.model}")
            log.info(f"ExternalReranker:predict:query {query}")

            headers = {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            }

            if ENABLE_FORWARD_USER_INFO_HEADERS and user:
                headers = include_user_info_headers(headers, user)

            r = requests.post(
                f"{self.url}",
                headers=headers,
                json=payload,
                timeout=self.timeout,
                verify=REQUESTS_VERIFY,
            )

            r.raise_for_status()
            data = r.json()

            if "results" in data:
                sorted_results = sorted(data["results"], key=lambda x: x["index"])
                return [result["relevance_score"] for result in sorted_results]
            else:
                log.error("No results found in external reranking response")
                return None

        except Exception as e:
            log.exception(f"Error in external reranking: {e}")
            return None
