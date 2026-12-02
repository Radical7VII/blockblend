"""HTTP client：把 payload POST 到 Blockbench。标准库，无第三方依赖。

连接复用：SyncClient.shared(port) 返回按 (host, port) 缓存的单例，实例内
持有一条 HTTP/1.1 keep-alive 连接（threading.Lock 串行化）。80ms 防抖同步
下不再每次三次握手；server 重启/空闲断开时自动重建连接重试一次。

默认超时 3s（2026-08-07 从 1s 调大）：超时同时作用于连接与读响应，BB 端
apply 大 payload（几何+动画重建、UV 求解）可能 >1s，1s 会把「服务器仍在
处理」误判为失败 → 面板误报未连接 + 重试风暴（幂等全量重复 apply）。
"""
import json
import socket
import threading
import http.client
from typing import Any, Dict, Optional, Tuple


_STALE_CONN_ERRORS = (
    http.client.RemoteDisconnected,
    http.client.CannotSendRequest,
    http.client.BadStatusLine,
    http.client.ResponseNotReady,
    BrokenPipeError,
    ConnectionResetError,
)


def next_retry_delay(attempt: int, base: float = 1.0, cap: float = 10.0) -> float:
    """指数退避：base * 2^attempt，封顶 cap。attempt 从 0 开始。"""
    # clamp 指数：attempt 很大时（持续失败数百次）2**attempt 是巨 int，
    # 与 base 相乘转 float 会 OverflowError（实测 watcher 重试循环炸过）。
    # 2**20 ≈ 1e6 远超任何合理 cap，min 后必为 cap，clamp 到 20 语义不变。
    return min(base * (2.0 ** min(attempt, 20)), cap)


def _parse_json_body(body: str) -> Dict[str, Any]:
    try:
        data = json.loads(body)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _error_from_body(status: int, body: str) -> str:
    """从响应体提取 error 字段；无则回退状态码。"""
    err = _parse_json_body(body).get("error")
    if err:
        return f"HTTP {status}: {err}"
    return f"HTTP {status}"


def _extract_warnings(body: str) -> list:
    """从成功响应体提取 warnings 数组（BB 端动画通道跳过提示）。"""
    return list(_parse_json_body(body).get("warnings") or [])


class SyncClient:
    """BlockBlend HTTP 客户端。实例复用 keep-alive 连接；数据通道与控制通道分锁。"""

    _shared: Dict[Tuple[str, int], 'SyncClient'] = {}

    def __init__(self, host: str = "127.0.0.1", port: int = 32456, timeout: float = 3.0):
        self._host = host
        self._port = port
        self._timeout = timeout
        self._lock = threading.Lock()
        self._conn: Any = None
        # 控制消息（/mode, /anim-active, /pose）独立连接与锁，避免被大 /sync 阻塞
        self._ctrl_lock = threading.Lock()
        self._ctrl_conn: Any = None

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

    def _close_attr(self, attr: str) -> None:
        conn = getattr(self, attr, None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
            setattr(self, attr, None)

    def _close(self) -> None:
        self._close_attr("_conn")

    def _request_on(self, attr: str, method: str, path: str,
                    body: bytes = None, timeout: Optional[float] = None) -> Tuple[int, str]:
        """在指定连接槽发请求，返回 (status, body)。调用方须持对应锁。

        仅在复用旧连接遇到断链错误时重建重试一次；**绝不对 TimeoutError 盲目
        二次 POST**（BB 可能仍在应用大 payload，立即重发会导致 2× 超时和重复应用）。
        """
        eff_timeout = self._timeout if timeout is None else timeout
        for attempt in (0, 1):
            reused = getattr(self, attr, None) is not None
            try:
                conn = getattr(self, attr, None)
                if conn is None:
                    conn = http.client.HTTPConnection(
                        self._host, self._port, timeout=eff_timeout)
                    setattr(self, attr, conn)
                headers = {}
                if body is not None:
                    headers["Content-Type"] = "application/json; charset=utf-8"
                conn.request(method, path, body=body, headers=headers)
                resp = conn.getresponse()
                data = resp.read().decode("utf-8", errors="replace")
                # server 响应 Connection: close（或 HTTP/1.0）时主动断开：
                # 否则下次 request 会写到已关闭 socket，触发一次失败重试（慢）
                if getattr(resp, "will_close", False):
                    self._close_attr(attr)
                return resp.status, data
            except (TimeoutError, socket.timeout):
                self._close_attr(attr)
                raise
            except _STALE_CONN_ERRORS:
                self._close_attr(attr)
                if attempt == 0 and (reused or method == "GET"):
                    continue
                raise
            except (http.client.HTTPException, OSError):
                self._close_attr(attr)
                if attempt == 0 and reused and method == "GET":
                    continue
                raise
        raise RuntimeError("unreachable")

    def _request(self, method: str, path: str, body: bytes = None) -> Tuple[int, str]:
        """发请求（主连接槽），返回 (status, body)。调用方须持 self._lock。"""
        return self._request_on("_conn", method, path, body=body)

    def post_sync_detailed(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """POST /sync，返回结构化 ACK（支持 409 冲突、project/session/revision 与去重）。"""
        data = json.dumps(payload).encode("utf-8")
        with self._lock:
            try:
                status, body = self._request("POST", "/sync", body=data)
            except (TimeoutError, socket.timeout) as e:
                return {
                    "ok": False, "status": 0, "code": "timeout",
                    "error": f"连接超时: {e}", "warnings": [],
                }
            except (http.client.HTTPException, OSError) as e:
                return {
                    "ok": False, "status": 0, "code": "network",
                    "error": f"连接失败: {e}", "warnings": [],
                }
        parsed = _parse_json_body(body)
        meta: Dict[str, Any] = {
            "status": status,
            "project_id": parsed.get("project_id"),
            "project_name": parsed.get("project_name"),
            "session_id": parsed.get("session_id"),
            "revision": parsed.get("revision"),
        }
        if 200 <= status < 300:
            meta.update({
                "ok": True,
                "code": "",
                "error": "",
                "warnings": list(parsed.get("warnings") or []),
                "applied": parsed.get("applied"),
                "duplicate": bool(parsed.get("duplicate", False)),
            })
            return meta
        code = str(parsed.get("code") or "")
        if not code:
            if status == 409:
                code = "conflict"
            elif status == 400:
                code = "bad_request"
            elif status >= 500:
                code = "server_error"
            else:
                code = f"http_{status}"
        meta.update({
            "ok": False,
            "code": code,
            "error": _error_from_body(status, body),
            "warnings": [],
        })
        return meta

    def post_sync(self, payload: Dict[str, Any]) -> Tuple[bool, str, list]:
        """POST /sync。返回 (ok, error, warnings)：成功时 error 为空串。

        warnings 为 Blockbench 端应用时的非致命提示（如动画引用了不存在的
        bone 被跳过），成功响应里带 warnings 字段时解析返回，用于面板展示。
        """
        r = self.post_sync_detailed(payload)
        return bool(r["ok"]), str(r["error"]), list(r["warnings"])

    def post_mode(self, mode: str,
                  target_project_id: Optional[str] = None,
                  active_anim_id: Optional[str] = None,
                  time: Optional[float] = None) -> Tuple[bool, str]:
        """POST /mode（BL→BB 模式切换控制消息，2026-08-22）。返回 (ok, error)。

        mode ∈ {'edit', 'animate'}：BL 切 Pose Mode → 'animate'（BB 动画模式），
        切回 Object/其它 → 'edit'（BB 编辑模式）。控制消息可丢失（下次模式
        变化会重发），失败只记日志不重试。
        """
        body_obj: Dict[str, Any] = {"mode": mode}
        if target_project_id:
            body_obj["target_project_id"] = target_project_id
        if active_anim_id is not None:
            body_obj["active_anim_id"] = active_anim_id
        if time is not None:
            body_obj["time"] = time
        data = json.dumps(body_obj).encode("utf-8")
        with self._ctrl_lock:
            try:
                status, body = self._request_on(
                    "_ctrl_conn", "POST", "/mode", body=data,
                    timeout=min(self._timeout, 1.5))
            except (http.client.HTTPException, OSError) as e:
                return False, f"连接失败: {e}"
        if 200 <= status < 300:
            return True, ""
        return False, _error_from_body(status, body)

    def post_anim_active(self, anim_id: str,
                         target_project_id: Optional[str] = None) -> Tuple[bool, str]:
        """POST /anim-active（BL→BB 设当前动画控制消息，2026-09-06）。

        用户在 BL 激活某动画 → BB 把对应动画设为当前（Animation.select()，
        时间轴切到它）。控制消息可丢失（下次激活重发），失败只记日志。
        """
        body_obj: Dict[str, Any] = {"id": anim_id}
        if target_project_id:
            body_obj["target_project_id"] = target_project_id
        data = json.dumps(body_obj).encode("utf-8")
        with self._ctrl_lock:
            try:
                status, body = self._request_on(
                    "_ctrl_conn", "POST", "/anim-active", body=data,
                    timeout=min(self._timeout, 1.5))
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
        with self._ctrl_lock:
            try:
                status, body = self._request_on(
                    "_ctrl_conn", "POST", "/pose", body=data,
                    timeout=min(self._timeout, 1.5))
            except (http.client.HTTPException, OSError) as e:
                return False, f"连接失败: {e}"
        if 200 <= status < 300:
            return True, ""
        return False, _error_from_body(status, body)

    def get_state(self) -> Tuple[Any, str]:
        """Read the current Blockbench interaction state."""
        with self._ctrl_lock:
            try:
                status, body = self._request_on(
                    "_ctrl_conn", "GET", "/state", timeout=min(self._timeout, 1.5))
            except (http.client.HTTPException, OSError) as e:
                return None, f"连接失败: {e}"
        if status != 200:
            return None, _error_from_body(status, body)
        state = _parse_json_body(body)
        if not isinstance(state.get("event_seq"), int):
            return None, "响应解析失败"
        return state, ""

    def _post_live_control(self, path, payload, target_project_id):
        if target_project_id:
            payload["target_project_id"] = target_project_id
        with self._ctrl_lock:
            try:
                status, body = self._request_on(
                    "_ctrl_conn", "POST", path, body=json.dumps(payload).encode("utf-8"),
                    timeout=min(self._timeout, 1.5))
            except (http.client.HTTPException, OSError) as e:
                return False, f"连接失败: {e}"
        return (True, "") if 200 <= status < 300 else (False, _error_from_body(status, body))

    def post_timeline(self, time, playing=False, target_project_id=None):
        return self._post_live_control("/timeline", {"time": time, "playing": playing},
                                       target_project_id)

    def post_selection(self, bones, cubes, meshes, target_project_id=None):
        return self._post_live_control("/selection", {
            "bones": list(bones), "cubes": list(cubes), "meshes": list(meshes),
        }, target_project_id)

    def post_camera(self, camera_payload):
        return self._post_live_control("/camera", dict(camera_payload),
                                       camera_payload.get("target_project_id"))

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

    def health_info(self) -> Tuple[bool, Dict[str, Any]]:
        """GET /health，返回 (ok, metadata_dict)。"""
        with self._ctrl_lock:
            try:
                status, body = self._request_on(
                    "_ctrl_conn", "GET", "/health",
                    timeout=min(self._timeout, 1.5))
                if status == 200:
                    return True, _parse_json_body(body)
                return False, {}
            except (http.client.HTTPException, OSError):
                return False, {}

    def health(self) -> bool:
        ok, _ = self.health_info()
        return ok
