"""双向同步接收端：本地 HTTP server 接收 Blockbench 推送（BB → BL）。

架构（spec 2026-08-04 双向同步 v2）：
- threading http.server 监听 127.0.0.1:32457（固定端口，与 BB 端推送目标一致）
- POST /sync-reverse：body = SyncPayload（source='blockbench'），校验后入缓冲
- 主线程 timer（200ms）消费缓冲 → apply_snapshot（增量对账，bpy 主线程约束）
- 与 watcher（BL → BB）对称，共同构成双向通道；操作完成粒度由发送端
  静默窗口保证（本端只负责接收与应用）

回环终止：apply 写入的值与对方快照一致 → BL 端序列化指纹不变（或 diff 空）
→ 不会形成无限互推。BB 端另有指纹基线重置（见 BB index.ts）。
"""
import json
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

RECEIVER_PORT = 32457
POLL_INTERVAL = 0.2  # 秒，主线程消费缓冲的间隔

_pending = None       # (payload|None, error|None)，接收线程写，主线程消费
_timer = None
_server = None
_thread = None
_last_error = ""


def _scale() -> float:
    try:
        from . import watcher
        return watcher._scale()
    except Exception:
        return 16.0


def validate_payload(payload):
    """SyncPayload 协议校验。返回 None = 合法；否则返回错误描述。

    v3（2026-08-04）：新增增量同步（deleted 字段）。旧端只认 v2，
    收到 v3 会拒绝——保证增量快照不会被旧端当全量误删对象。
    """
    if (not isinstance(payload, dict)
            or payload.get('protocol') != 'blockblend'
            or payload.get('version') != 3):
        return 'protocol mismatch'
    return None


class _Handler(BaseHTTPRequestHandler):
    """极简 HTTP：POST /sync-reverse 收快照；GET /health 诊断。"""

    def do_POST(self):
        if self.path != '/sync-reverse':
            self._respond(404, {"ok": False, "error": "not found"})
            return
        global _pending
        try:
            length = int(self.headers.get('Content-Length', 0) or 0)
            body = self.rfile.read(length).decode('utf-8', errors='replace')
            payload = json.loads(body)
            err = validate_payload(payload)
            if err:
                self._respond(400, {"ok": False, "error": err})
                return
            _pending = (payload, None)
            self._respond(200, {"ok": True})
        except Exception as e:
            self._respond(500, {"ok": False, "error": str(e)})

    def do_GET(self):
        if self.path == '/health':
            self._respond(200, {"ok": True})
        else:
            self._respond(404, {"ok": False, "error": "not found"})

    def log_message(self, *args):
        pass  # 静默，不刷控制台

    def _respond(self, status: int, obj) -> None:
        data = json.dumps(obj).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except Exception:
            pass


def _tick():
    """主线程 timer：消费接收缓冲 → apply_snapshot。返回 0.2 持续轮询。

    「停止」= 双向全停：blockblend_enabled 为 False 时丢弃缓冲（BB 推送
    不再应用）。手动「同步到 Blender」绕过本缓冲，不受影响。
    """
    global _pending, _timer
    if _pending is not None:
        payload, _ = _pending
        _pending = None
        if payload is not None:
            import bpy
            scene = bpy.context.scene
            if scene is not None and scene.blockblend_enabled:
                from datetime import datetime
                from .importer import apply_snapshot
                try:
                    stats, warnings = apply_snapshot(scene, payload, _scale())
                    # 回声抑制：应用 BB 推送后抑制 watcher 自动回推 2s，
                    # 防止 depsgraph 触发 → 推回全量 → 覆盖 BB（漂移缩小）
                    from . import watcher
                    watcher.suppress(2.0)
                    scene.blockblend_status = "已连接"
                    scene.blockblend_last_sync = datetime.now().strftime("%H:%M:%S")
                    scene.blockblend_last_error = (
                        "; ".join(warnings) if warnings else "")
                except Exception as e:
                    scene.blockblend_last_error = f"接收失败: {e}"
                    print(f"[blockblend] 接收失败: {e}\n{traceback.format_exc()}")
    return POLL_INTERVAL


def start() -> bool:
    """启动接收端（addon 启用时调用）。端口被占时记录错误并返回 False。"""
    global _server, _thread, _timer, _last_error
    if _server is not None:
        return True
    try:
        _server = ThreadingHTTPServer(('127.0.0.1', RECEIVER_PORT), _Handler)
    except OSError as e:
        _last_error = f"接收端口 {RECEIVER_PORT} 被占用: {e}"
        print(f"[blockblend] 接收端口 {RECEIVER_PORT} 被占用: {e}")
        return False
    _last_error = ""
    _thread = threading.Thread(target=_server.serve_forever, daemon=True)
    _thread.start()
    import bpy
    _timer = bpy.app.timers.register(_tick, first_interval=POLL_INTERVAL)
    return True


def stop() -> None:
    """停止接收端（addon 卸载时调用）。"""
    global _server, _thread, _timer
    if _timer is not None:
        import bpy
        try:
            bpy.app.timers.unregister(_timer)
        except Exception:
            pass
        _timer = None
    if _server is not None:
        try:
            _server.shutdown()
            _server.server_close()
        except Exception:
            pass
        _server = None
    _thread = None
