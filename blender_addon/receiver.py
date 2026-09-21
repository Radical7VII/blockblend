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
from . import debuglog

RECEIVER_PORT = 32457
POLL_INTERVAL = 0.2  # 秒，主线程消费缓冲的间隔
# 新客户端（带 seq）等待 apply 确认的超时秒数：超过视为失败，发送端退避重试。
# 本地 apply（几何+动画）一般 <1s；8s 覆盖超大 payload 的 UV 求解，同时
# 保证失败可被感知（超时 → 500 → BB 端基线不动、重发）。
APPLY_CONFIRM_TIMEOUT = 8.0

# 接收缓冲。带 seq 的推送：主线程 apply 完成后经 event 通知 handler 线程
# 回 200/500（确认语义，见 do_POST）。(payload, seq, event, holder)
_pending = None
_pending_lock = threading.Lock()  # 保护 _pending 写入与 _is_stale 的 check-then-set
_timer = None
_server = None
_thread = None
_last_seq = 0          # 已接受的最大推送序号（BB→BL 乱序/重试去重；锁内读写）
# 启动失败原因（端口占用等）：addon register 时无 scene 上下文写不了面板
# 属性，存模块级供 ui 面板读取展示——否则 BB 推送静默失效用户完全无感知
# （2026-08-07：端口被常驻 Blender 占用时，BB 端 fetch 失败退避重试，
#  面板只显示「未连接」，不说明为什么）。stop() 清空。
start_error: str = ""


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
    seq（2026-08-07）：BB 端单调递增推送序号，乱序/重试去重用，可选字段。
    列表字段类型校验（2026-08-13）：deleted/bones/cubes/animations 均为可选
    （缺失 = 全量 / 无该数据域），但给了就必须是 list——畸形 deleted（如字符串）
    会被 importer 的 `set(deleted or [])` 拆成单字符 id 删错对象。
    """
    if (not isinstance(payload, dict)
            or payload.get('protocol') != 'blockblend'
            or payload.get('version') != 3
            or payload.get('source') != 'blockbench'):
        return 'protocol mismatch'
    seq = payload.get('seq')
    if seq is not None and (not isinstance(seq, int) or seq < 0):
        return 'invalid seq'
    for key in ('deleted', 'bones', 'cubes', 'animations'):
        value = payload.get(key)
        if value is not None and not isinstance(value, list):
            return f'invalid {key}'
    return None


def _is_stale(payload) -> bool:
    """序号 ≤ 已处理序号 → 陈旧/重复推送，丢弃（后改者赢语义的乱序保护）。

    两次推送并发且乱序到达（fetch1 旧、fetch2 新）时，旧快照后到会
    覆盖新快照（_pending 后写者赢）；带 seq 后旧包被拒，防回退。
    无 seq 字段（旧 BB 端）→ 不判断（兼容）。

    调用方须持 _pending_lock（check-then-set 需原子，ThreadingHTTPServer
    多 handler 线程并发写）。
    """
    global _last_seq
    seq = payload.get('seq')
    if seq is None:
        return False
    if seq <= _last_seq:
        return True
    _last_seq = seq
    return False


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
            try:
                payload = json.loads(body)
            except ValueError as e:
                # 非法 JSON 是协议级坏包，不是服务器错误：回 400。
                # 若回 500，BB 端按「apply 失败」语义对永久坏包无限退避重试。
                self._respond(400, {"ok": False, "error": f"invalid json: {e}"})
                return
            err = validate_payload(payload)
            if err:
                self._respond(400, {"ok": False, "error": err})
                return
            seq = payload.get('seq')
            with _pending_lock:
                if _is_stale(payload):
                    # 旧序号/重复：回 200 + stale 标志（发送端基线不动、不重发），
                    # 不覆盖新快照。新内容已被更新的推送覆盖，无需发送端动作。
                    self._respond(200, {"ok": True, "stale": True})
                    return
                old = _pending
                event = threading.Event()
                holder: dict = {}
                _pending = (payload, seq, event, holder)
            if old is not None and old[1] is not None:
                # 旧包仍排队等待 apply 就被更新的推送覆盖：立即唤醒，别让发送端
                # 干等 8s 超时。语义 = stale（内容已被更新推送取代，后改者赢），
                # 与 _is_stale 分支一致回 200+stale：发送端基线不动且**不重试**。
                # 回 500 会触发退避重试，重试包又去 supersede 新包，冗余往返级联。
                old[3]['stale'] = True
                old[2].set()
            if seq is None:
                # 旧客户端无 seq：入缓冲即确认（不等待 apply，兼容旧行为）
                self._respond(200, {"ok": True})
                return
            # 新客户端：等待主线程 apply 完成。200 = 已应用（增量基线可安全前移）；
            # 500 = 应用失败/禁用/超时（发送端基线不动，退避重试，恢复后补发）
            # —— 杜绝「BB 认为已同步但 BL 没应用」的永久丢失。
            if event.wait(timeout=APPLY_CONFIRM_TIMEOUT):
                if holder.get('stale'):
                    self._respond(200, {"ok": True, "stale": True})
                elif holder.get('ok') is True:
                    self._respond(200, {"ok": True})
                else:
                    self._respond(500, {"ok": False,
                                        "error": holder.get('error') or 'apply failed'})
            else:
                self._respond(500, {"ok": False, "error": 'apply timeout'})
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

    「停止」开关不再阻挡 BB→BL：收到 BB 推送时若同步未开启，自动开启
    同步链接并应用（2026-08-16）——BB 打开工程推全量时 BL 自动导入模型，
    无需用户先手动开「已开启」。开关只控制 BL→BB 方向（watcher 推送）。
    手动「同步到 Blender」绕过本缓冲，不受影响。
    """
    global _pending, _timer
    with _pending_lock:
        item = _pending
        _pending = None
    if item is not None:
        payload, seq, event, holder = item
        applied = False
        if payload is not None:
            import bpy
            scene = bpy.context.scene
            if scene is not None:
                # BB 主动推送 = BB 想同步：BL 同步链接自动开启（2026-08-16）。
                # 用 item 语法写入（不触发 _on_enabled_changed 的 sync_now）——
                # 这里正要应用 BB 推来内容，无需推回（ack 基线回声检测会跳过
                # 回声，但省一次全量序列化往返更干净）。BB→BL 方向不再依赖
                # enabled：用户即使没开「已开启」开关，BB 打开工程推全量也会
                # 自动建立同步链接并导入模型。
                if not scene.blockblend_enabled:
                    scene["blockblend_enabled"] = True
                    debuglog.log("[BB→BL] 收到 BB 推送且 BL 同步未开启 → 自动开启同步链接")
            if scene is not None and scene.blockblend_enabled:
                from datetime import datetime
                from .importer import apply_snapshot
                try:
                    stats, warnings = apply_snapshot(scene, payload, _scale())
                    debuglog.log(
                        f"[BB→BL] 应用快照 scene={payload.get('scene_id')} "
                        f"bones={stats['bones']} cubes={stats['cubes']} "
                        f"animations={stats['animations']} deleted={stats['deleted']} "
                        f"incremental={'deleted' in payload}")
                    # 方向感知：应用 BB 推送后刷新 ack 基线——
                    # 本内容 = BB 推来内容，watcher 检测到相同指纹时不回声推送。
                    # 传 payload：ack_fingerprint 用它做「只确认 apply 对象」的
                    # 合并，而不是无参重序列化（重序列化会把防抖窗口内的本地
                    # 编辑一并吞掉，2026-08-13 审计修复）。
                    from . import watcher
                    watcher.ack_fingerprint(payload)
                    scene.blockblend_status = "已连接"
                    scene.blockblend_last_sync = datetime.now().strftime("%H:%M:%S")
                    scene.blockblend_last_error = (
                        "; ".join(warnings) if warnings else "")
                    applied = True
                except Exception as e:
                    scene.blockblend_last_error = f"接收失败: {e}"
                    print(f"[blockblend] 接收失败: {e}\n{traceback.format_exc()}")
                    holder['error'] = str(e)
        if seq is not None:
            holder['ok'] = applied
            if not applied:
                # 异常分支已写具体 error；未走异常 = 禁用/无场景 → 通用提示
                holder['error'] = holder.get('error') or 'blockblend disabled'
            event.set()
    return POLL_INTERVAL


def start() -> bool:
    """启动接收端（addon 启用时调用）。端口被占时记录错误并返回 False。"""
    global _server, _thread, _timer, start_error
    if _server is not None:
        start_error = ""
        return True
    try:
        _server = ThreadingHTTPServer(('127.0.0.1', RECEIVER_PORT), _Handler)
        start_error = ""
    except OSError as e:
        start_error = (f"接收端口 {RECEIVER_PORT} 被占用，Blockbench→Blender "
                       f"推送不可用（退出占用该端口的 Blender 后重新启用 addon）: {e}")
        print(f"[blockblend] {start_error}")
        return False
    _thread = threading.Thread(target=_server.serve_forever, daemon=True)
    _thread.start()
    import bpy
    _timer = bpy.app.timers.register(_tick, first_interval=POLL_INTERVAL)
    return True


def stop() -> None:
    """停止接收端（addon 卸载时调用）。"""
    global _server, _thread, _timer, start_error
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
    start_error = ""
