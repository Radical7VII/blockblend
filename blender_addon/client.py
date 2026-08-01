"""HTTP client：把 payload POST 到 Blockbench。标准库，无第三方依赖。"""
import json
import urllib.request
import urllib.error
from typing import Any, Dict, Tuple


def next_retry_delay(attempt: int, base: float = 1.0, cap: float = 10.0) -> float:
    """指数退避：base * 2^attempt，封顶 cap。attempt 从 0 开始。"""
    return min(base * (2 ** attempt), cap)


def _extract_error(resp) -> str:
    """从 HTTP 响应/异常中提取可读错误信息。"""
    status = getattr(resp, "status", getattr(resp, "code", "?"))
    try:
        body = resp.read().decode("utf-8", errors="replace")
        err = json.loads(body).get("error")
        if err:
            return f"HTTP {status}: {err}"
    except Exception:
        pass
    return f"HTTP {status}"


class SyncClient:
    def __init__(self, host: str = "127.0.0.1", port: int = 32456, timeout: float = 1.0):
        self._base = f"http://{host}:{port}"
        self._timeout = timeout

    def post_sync(self, payload: Dict[str, Any]) -> Tuple[bool, str]:
        """POST /sync。返回 (ok, error)：成功时 error 为空串。

        注意：urllib 对 4xx/5xx 抛 HTTPError 而非返回响应，必须单独捕获才能
        读到 server 返回的 error body（否则错误详情被吞成「连接失败」）。
        """
        url = f"{self._base}/sync"
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url, data=data,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                if 200 <= resp.status < 300:
                    return True, ""
                return False, _extract_error(resp)
        except urllib.error.HTTPError as e:
            return False, _extract_error(e)
        except urllib.error.URLError as e:
            return False, f"连接失败: {e.reason}"
        except (OSError, TimeoutError) as e:
            return False, f"连接失败: {e}"

    def health(self) -> bool:
        url = f"{self._base}/health"
        try:
            with urllib.request.urlopen(url, timeout=self._timeout) as resp:
                return resp.status == 200
        except (urllib.error.URLError, OSError, TimeoutError):
            return False
