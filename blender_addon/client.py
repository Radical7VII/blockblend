"""HTTP client：把 payload POST 到 Blockbench。标准库，无第三方依赖。"""
import json
import urllib.request
import urllib.error
from typing import Any, Dict, Tuple


def next_retry_delay(attempt: int, base: float = 1.0, cap: float = 10.0) -> float:
    """指数退避：base * 2^attempt，封顶 cap。attempt 从 0 开始。"""
    # clamp 指数：attempt 很大时（持续失败数百次）2**attempt 是巨 int，
    # 与 base 相乘转 float 会 OverflowError（实测 watcher 重试循环炸过）。
    # 2**20 ≈ 1e6 远超任何合理 cap，min 后必为 cap，clamp 到 20 语义不变。
    return min(base * (2.0 ** min(attempt, 20)), cap)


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

    def get_snapshot(self) -> Tuple[Any, str]:
        """GET /snapshot，返回 (payload|None, error)。

        成功且 protocol/version 匹配时 error 为空串；网络错误/协议不匹配返回
        (None, 错误信息)。错误处理风格与 post_sync 完全一致。
        """
        url = f"{self._base}/snapshot"
        try:
            with urllib.request.urlopen(url, timeout=self._timeout) as resp:
                if not (200 <= resp.status < 300):
                    return None, _extract_error(resp)
                payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                # 老插件没有 /snapshot 路由：运行中的 Blockbench 还是旧构建
                return None, ("HTTP 404: Blockbench 插件版本过旧，缺少 /snapshot 路由，"
                              "请重新加载插件（或完全重启 Blockbench）")
            return None, _extract_error(e)
        except urllib.error.URLError as e:
            return None, f"连接失败: {e.reason}"
        except (OSError, TimeoutError) as e:
            return None, f"连接失败: {e}"
        except ValueError:
            return None, "响应解析失败"
        if not isinstance(payload, dict) or \
                payload.get("protocol") != "blockblend" or \
                payload.get("version") != 2:
            return None, "协议不匹配"
        return payload, ""

    def health(self) -> bool:
        url = f"{self._base}/health"
        try:
            with urllib.request.urlopen(url, timeout=self._timeout) as resp:
                return resp.status == 200
        except (urllib.error.URLError, OSError, TimeoutError):
            return False
