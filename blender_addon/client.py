"""HTTP client：把 payload POST 到 Blockbench。标准库，无第三方依赖。

连接复用：SyncClient.shared(port) 返回按 (host, port) 缓存的单例，实例内
持有一条 HTTP/1.1 keep-alive 连接（threading.Lock 串行化）。80ms 防抖同步
下不再每次三次握手；server 重启/空闲断开时自动重建连接重试一次。

默认超时 3s（2026-08-07 从 1s 调大）：超时同时作用于连接与读响应，BB 端
apply 大 payload（几何+动画重建、UV 求解）可能 >1s，1s 会把「服务器仍在
处理」误判为失败 → 面板误报未连接 + 重试风暴（幂等全量重复 apply）。
"""
import json
import threading
import http.client
from typing import Any, Dict, Tuple


def next_retry_delay(attempt: int, base: float = 1.0, cap: float = 10.0) -> float:
    """指数退避：base * 2^attempt，封顶 cap。attempt 从 0 开始。"""
    # clamp 指数：attempt 很大时（持续失败数百次）2**attempt 是巨 int，
    # 与 base 相乘转 float 会 OverflowError（实测 watcher 重试循环炸过）。
    # 2**20 ≈ 1e6 远超任何合理 cap，min 后必为 cap，clamp 到 20 语义不变。
    return min(base * (2.0 ** min(attempt, 20)), cap)


def _error_from_body(status: int, body: str) -> str:
    """从响应体提取 error 字段；无则回退状态码。"""
    try:
        err = json.loads(body).get("error")
        if err:
            return f"HTTP {status}: {err}"
    except Exception:
        pass
    return f"HTTP {status}"


def _extract_warnings(body: str) -> list:
    """从成功响应体提取 warnings 数组（BB 端动画通道跳过提示）。"""
    try:
        data = json.loads(body)
        return list(data.get("warnings") or [])
    except Exception:
        return []


class SyncClient:
    """BlockBlend HTTP 客户端。实例复用 keep-alive 连接；多线程串行（锁）。"""

    _shared: Dict[Tuple[str, int], 'SyncClient'] = {}

    def __init__(self, host: str = "127.0.0.1", port: int = 32456, timeout: float = 3.0):
        self._host = host
        self._port = port
        self._timeout = timeout
        self._lock = threading.Lock()
        self._conn: Any = None

    @classmethod
    def shared(cls, port: int, host: str = "127.0.0.1",
               timeout: float = 3.0) -> 'SyncClient':
        """按 (host, port) 缓存单例：watcher 推送与面板拉取共用一条连接。"""
        key = (host, port)
        c = cls._shared.get(key)
        if c is None:
            c = cls(host, port, timeout)
            cls._shared[key] = c
        return c

    def _close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None

    def _request(self, method: str, path: str, body: bytes = None) -> Tuple[int, str]:
        """发请求，返回 (status, body)。连接失效时重建重试一次。调用方须持锁。"""
        for attempt in (0, 1):
            try:
                if self._conn is None:
                    self._conn = http.client.HTTPConnection(
                        self._host, self._port, timeout=self._timeout)
                headers = {}
                if body is not None:
                    headers["Content-Type"] = "application/json; charset=utf-8"
                self._conn.request(method, path, body=body, headers=headers)
                resp = self._conn.getresponse()
                data = resp.read().decode("utf-8", errors="replace")
                # server 响应 Connection: close（或 HTTP/1.0）时主动断开：
                # 否则下次 request 会写到已关闭 socket，触发一次失败重试（慢）
                if getattr(resp, "will_close", False):
                    self._close()
                return resp.status, data
            except (http.client.HTTPException, OSError):
                # 连接失效（server 重启/被回收）→ 重建重试一次
                self._close()
                if attempt == 1:
                    raise
        raise RuntimeError("unreachable")

    def post_sync(self, payload: Dict[str, Any]) -> Tuple[bool, str, list]:
        """POST /sync。返回 (ok, error, warnings)：成功时 error 为空串。

        warnings 为 Blockbench 端应用时的非致命提示（如动画引用了不存在的
        bone 被跳过），成功响应里带 warnings 字段时解析返回，用于面板展示。
        """
        data = json.dumps(payload).encode("utf-8")
        with self._lock:
            try:
                status, body = self._request("POST", "/sync", body=data)
            except (http.client.HTTPException, OSError) as e:
                return False, f"连接失败: {e}", []
        if 200 <= status < 300:
            return True, "", _extract_warnings(body)
        return False, _error_from_body(status, body), []

    def post_mode(self, mode: str) -> Tuple[bool, str]:
        """POST /mode（BL→BB 模式切换控制消息，2026-08-22）。返回 (ok, error)。

        mode ∈ {'edit', 'animate'}：BL 切 Pose Mode → 'animate'（BB 动画模式），
        切回 Object/其它 → 'edit'（BB 编辑模式）。控制消息可丢失（下次模式
        变化会重发），失败只记日志不重试。
        """
        data = json.dumps({"mode": mode}).encode("utf-8")
        with self._lock:
            try:
                status, body = self._request("POST", "/mode", body=data)
            except (http.client.HTTPException, OSError) as e:
                return False, f"连接失败: {e}"
        if 200 <= status < 300:
            return True, ""
        return False, _error_from_body(status, body)

    def post_anim_active(self, anim_id: str) -> Tuple[bool, str]:
        """POST /anim-active（BL→BB 设当前动画控制消息，2026-09-06）。

        用户在 BL 激活某动画 → BB 把对应动画设为当前（Animation.select()，
        时间轴切到它）。控制消息可丢失（下次激活重发），失败只记日志。
        """
        data = json.dumps({"id": anim_id}).encode("utf-8")
        with self._lock:
            try:
                status, body = self._request("POST", "/anim-active", body=data)
            except (http.client.HTTPException, OSError) as e:
                return False, f"连接失败: {e}"
        if 200 <= status < 300:
            return True, ""
        return False, _error_from_body(status, body)

    def post_pose(self, pose: Dict[str, Any]) -> Tuple[bool, str]:
        """POST /pose（BL Pose Mode 操作同步，2026-08-23）。返回 (ok, error)。

        控制消息（同 /mode 语义）：BL 移动骨骼（不插帧）→ BB 动画模式纯
        预览当前帧姿势（不落 keyframe）。可丢失（下次 pose 变化重发），
        失败只记日志不重试。
        """
        data = json.dumps(pose).encode("utf-8")
        with self._lock:
            try:
                status, body = self._request("POST", "/pose", body=data)
            except (http.client.HTTPException, OSError) as e:
                return False, f"连接失败: {e}"
        if 200 <= status < 300:
            return True, ""
        return False, _error_from_body(status, body)

    def get_snapshot(self) -> Tuple[Any, str]:
        """GET /snapshot，返回 (payload|None, error)。

        成功且 protocol/version 匹配时 error 为空串；网络错误/协议不匹配
        返回 (None, 错误信息)。错误处理风格与 post_sync 一致。
        """
        with self._lock:
            try:
                status, body = self._request("GET", "/snapshot")
            except (http.client.HTTPException, OSError) as e:
                return None, f"连接失败: {e}"
            if status == 404:
                # 老插件没有 /snapshot 路由：运行中的 Blockbench 还是旧构建
                return None, ("HTTP 404: Blockbench 插件版本过旧，缺少 /snapshot 路由，"
                              "请重新加载插件（或完全重启 Blockbench）")
            if not (200 <= status < 300):
                return None, _error_from_body(status, body)
        try:
            payload = json.loads(body)
        except ValueError:
            return None, "响应解析失败"
        if not isinstance(payload, dict) or \
                payload.get("protocol") != "blockblend" or \
                payload.get("version") not in (3, 4):
            return None, "协议不匹配"
        return payload, ""

    def health(self) -> bool:
        with self._lock:
            try:
                status, _ = self._request("GET", "/health")
                return status == 200
            except (http.client.HTTPException, OSError):
                return False
