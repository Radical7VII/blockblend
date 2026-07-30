"""监听 depsgraph 变更，防抖后触发序列化+发送。

序列化在主线程（bpy 数据线程不安全），发送在子线程（避免阻塞 UI）。
"""
import bpy
import threading
from datetime import datetime
from .serializer import serialize_scene
from .client import SyncClient

_timer = None
_dirty = False


def _has_relevant_change(depsgraph):
    """只对 MESH/EMPTY 变更感兴趣。"""
    try:
        for upd in depsgraph.updates:
            obj = upd.id
            if getattr(obj, "type", None) in ('MESH', 'EMPTY'):
                return True
    except Exception:
        return True
    return False


def _on_depsgraph_update(scene, depsgraph):
    if not scene.blockblend_enabled or scene.blockblend_paused:
        return
    if not _has_relevant_change(depsgraph):
        return
    global _dirty
    _dirty = True
    global _timer
    if _timer is None:
        delay = max(0.001, scene.blockblend_debounce_ms / 1000.0)
        bpy.app.timers.register(_timer_callback, first_interval=delay)


def _timer_callback():
    """在主线程被 timers 调用。返回 None 取消 timer；返回数字表示下次间隔。"""
    global _timer, _dirty
    scene = bpy.context.scene
    if scene is None:
        _timer = None
        return None
    if scene.blockblend_paused or not scene.blockblend_enabled:
        _dirty = False
        _timer = None
        return None
    if not _dirty:
        _timer = None
        return None
    _dirty = False
    try:
        payload = serialize_scene(scene, scale=scene.blockblend_scale)
    except Exception as e:
        scene.blockblend_status = f"序列化失败: {e}"
        _timer = None
        return None
    port = scene.blockblend_port
    threading.Thread(target=_send, args=(payload, port), daemon=True).start()
    # 短周期再跑一次，把期间产生的新变更吃掉
    return max(0.001, scene.blockblend_debounce_ms / 1000.0)


def _send(payload, port):
    client = SyncClient(port=port)
    ok = client.post_sync(payload)
    def _update_ui():
        s = bpy.context.scene
        if s is None:
            return None
        if ok:
            s.blockblend_status = "已连接"
            s.blockblend_last_sync = datetime.now().strftime("%H:%M:%S")
        else:
            s.blockblend_status = "未连接"
        return None
    bpy.app.timers.register(_update_ui, first_interval=0)


def sync_now():
    """手动触发一次同步（Operator 调用）。"""
    scene = bpy.context.scene
    if scene is None:
        return
    payload = serialize_scene(scene, scale=scene.blockblend_scale)
    port = scene.blockblend_port
    threading.Thread(target=_send, args=(payload, port), daemon=True).start()


_HANDLER_ATTR = "_blockblend_depsgraph_handler"


def register():
    # 防重复注册
    existing = [h for h in bpy.app.handlers.depsgraph_update_post
                if getattr(h, "__name__", "") == "_on_depsgraph_update"]
    for h in existing:
        try:
            bpy.app.handlers.depsgraph_update_post.remove(h)
        except ValueError:
            pass
    bpy.app.handlers.depsgraph_update_post.append(_on_depsgraph_update)


def unregister():
    handlers = [h for h in bpy.app.handlers.depsgraph_update_post
                if getattr(h, "__name__", "") == "_on_depsgraph_update"]
    for h in handlers:
        try:
            bpy.app.handlers.depsgraph_update_post.remove(h)
        except ValueError:
            pass
    global _timer
    if _timer is not None:
        try:
            bpy.app.timers.unregister(_timer)
        except ValueError:
            pass
        _timer = None
