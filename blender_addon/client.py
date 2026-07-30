"""HTTP client：把 payload POST 到 Blockbench。标准库，无第三方依赖。"""
import json
import urllib.request
import urllib.error
from typing import Any, Dict


class SyncClient:
    def __init__(self, host: str = "127.0.0.1", port: int = 32456, timeout: float = 1.0):
        self._base = f"http://{host}:{port}"
        self._timeout = timeout

    def post_sync(self, payload: Dict[str, Any]) -> bool:
        url = f"{self._base}/sync"
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url, data=data,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                return 200 <= resp.status < 300
        except (urllib.error.URLError, OSError, TimeoutError):
            return False

    def health(self) -> bool:
        url = f"{self._base}/health"
        try:
            with urllib.request.urlopen(url, timeout=self._timeout) as resp:
                return resp.status == 200
        except (urllib.error.URLError, OSError, TimeoutError):
            return False
