"""监听 depsgraph 变更，防抖后触发序列化+发送。

序列化在主线程（bpy 数据线程不安全），发送在子线程（避免阻塞 UI）。
发送失败后按指数退避（1s→2s→4s→8s→10s 封顶）自动重试，成功后清零；
错误详情写入 scene.blockblend_last_error，供面板展示。
"""
import bpy
import threading
from datetime import datetime
from .serializer import serialize_scene
from .client import SyncClient, next_retry_delay

_timer = None
_dirty = False
_retry_attempt = 0
_retry_timer = None
# 是否有发送线程在途（主线程读写；子线程不碰）。全量快照幂等，
# 在途时跳过新发送不会丢数据：期间变更置 _dirty 后由 depsgraph 重新注册 timer 补发
_sending = False
# 上次同步时的播放范围;变化时强制触发(改 frame_start/end 的 depsgraph 事件
# 里 id 是 scene 本身,不是 MESH/EMPTY,会被 _has_relevant_change 过滤)
_last_frame_range: tuple = None


def _prefs():
    """当前 addon 的偏好设置；未注册/不可用时返回 None。"""
    addon = bpy.context.preferences.addons.get(__package__)
    return addon.preferences if addon is not None else None


def _debounce_ms():
    prefs = _prefs()
    return prefs.blockblend_debounce_ms if prefs is not None else 80


def _scale():
    prefs = _prefs()
    return prefs.blockblend_scale if prefs is not None else 16.0


def _port():
    prefs = _prefs()
    return prefs.blockblend_port if prefs is not None else 32456


def _has_relevant_change(depsgraph):
    """MESH/EMPTY 变更，或 Action 数据块变更（增删 keyframe 只发 Action 事件）。

    增删 keyframe（keyframe_insert 第二个起、keyframe_delete）的 depsgraph 事件
    里只有 Action 数据块（type=None），会被 MESH/EMPTY 类型过滤吞掉 → BB 不更新。
    拖动已有 keyframe 的 co / 改插值会连带发 EMPTY 事件，原本就能捕获。
    serializer 采样只读不写、frame_set 不触发 depsgraph，故 Action 更新一定是
    外部编辑，无反馈循环风险。Blender 5.1 headless 实测确认（2026-08-01）。

    BB 模型权威模式（分域权威 spec 2026-08-04）：几何域归 BB，MESH/EMPTY
    更新仅当动画相关（对象有 activity action）才触发推送——用户在 Blender 拖
    Empty 摆 pose 是模型域变化，不推（BB 说了算）；拖 keyframe co / 改插值
    发 EMPTY 事件且对象有 action，照常推。
    """
    model_authority = False
    try:
        scene = bpy.context.scene
        model_authority = scene is not None and getattr(
            scene, "blockblend_bb_model_authority", False)
    except Exception:
        pass
    try:
        for upd in depsgraph.updates:
            obj = upd.id
            if isinstance(obj, bpy.types.Action):
                return True
            if getattr(obj, "type", None) in ('MESH', 'EMPTY'):
                if model_authority:
                    # 仅动画相关对象放行；几何变化忽略（不推回 BB）
                    ad = getattr(obj, "animation_data", None)
                    if ad is not None and getattr(ad, "action", None) is not None:
                        return True
                    continue
                return True
    except Exception:
        return True
    return False


def _frame_range_changed(scene) -> bool:
    """播放范围(frame_start/end)是否与上次同步时不同。"""
    global _last_frame_range
    cur = (getattr(scene, "frame_start", None),
           getattr(scene, "frame_end", None))
    if cur != _last_frame_range:
        _last_frame_range = cur
        return True
    return False


def _on_depsgraph_update(scene, depsgraph):
    if not scene.blockblend_enabled or scene.blockblend_paused:
        return
    # 播放范围变化(动画 length 跟随)或几何/动画变更 → 触发
    if not _frame_range_changed(scene) and not _has_relevant_change(depsgraph):
        return
    global _dirty
    _dirty = True
    global _timer
    if _timer is None:
        delay = max(0.001, _debounce_ms() / 1000.0)
        _timer = bpy.app.timers.register(_timer_callback, first_interval=delay)


def _serialize(scene):
    """序列化 + 更新动画警告。返回 payload 或 None(失败)。

    mesh 有 action 时被忽略(Bedrock cube 不能动画),计数写入面板提示。
    BB 模型权威模式（分域权威 spec 2026-08-04）：只序列化动画域
    （bones/cubes 发空 + domains 标记；BB 端 server 用 BB 自身工程填充几何，
    保证模型不被 Blender 覆盖）。
    """
    domains = None
    if getattr(scene, "blockblend_bb_model_authority", False):
        domains = ("animation",)
    try:
        payload = serialize_scene(scene, scale=_scale(),
                                  time_mode=scene.blockblend_time_mode,
                                  domains=domains)
    except Exception as e:
        scene.blockblend_last_error = f"序列化失败: {e}"
        return None
    from .serializer import serialize_animations
    _, ignored = serialize_animations(scene, scale=_scale(),
                                      time_mode=scene.blockblend_time_mode)
    scene.blockblend_anim_warning = (
        f"{ignored} 个 mesh 动画未同步(Bedrock cube 不能动画)"
        if ignored else "")
    return payload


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
    if _sending:
        # 上一次发送仍在途：保留 _dirty、停掉本 timer；
        # _update_ui 清 _sending 后检测到 _dirty 会补发，不会丢
        _timer = None
        return None
    _dirty = False
    payload = _serialize(scene)
    if payload is None:
        _timer = None
        return None
    # 动画域推送时清理插件管理的孤儿 action（无引用 + 有 blockblend_id）
    from .serializer import prune_orphan_actions
    try:
        prune_orphan_actions()
    except Exception:
        pass
    port = _port()
    _start_send(payload, port)
    # 短周期再跑一次，把期间产生的新变更吃掉
    return max(0.001, _debounce_ms() / 1000.0)


def _start_send(payload, port) -> bool:
    """起一个发送线程；已有在途发送时返回 False。

    全量快照幂等，跳过不会丢数据：被跳过的变更已在 _dirty 里，
    depsgraph 事件会重新注册 timer 补发。避免快速编辑时多个全量
    快照并发 POST（独立连接不保序，旧快照后到会在 BB 端闪回）。
    """
    global _sending
    if _sending:
        return False
    _sending = True
    threading.Thread(target=_send, args=(payload, port), daemon=True).start()
    return True


def _send(payload, port):
    # shared 实例：跨发送复用 keep-alive 连接（实例内锁串行化）
    client = SyncClient.shared(port)
    ok, error, warnings = client.post_sync(payload)

    def _update_ui():
        global _retry_attempt, _retry_timer, _sending, _timer
        s = bpy.context.scene
        # 已停止：丢弃飞行中线程的结果，不覆盖「已停止」状态；
        # 仍清 in-flight 标志，避免停止后同步被永久跳过
        if s is None or not s.blockblend_enabled:
            _sending = False
            return None
        _sending = False
        # 在途期间产生了新变更（_dirty 被 _timer_callback 保留）：补发一次
        if _dirty and _timer is None:
            _timer = bpy.app.timers.register(_timer_callback, first_interval=0)
        if ok:
            s.blockblend_status = "已连接"
            s.blockblend_last_sync = datetime.now().strftime("%H:%M:%S")
            s.blockblend_last_error = ""
            # BB 端应用时的非致命警告（动画引用不存在的 bone 等）追加到提示框
            if warnings:
                base = s.blockblend_anim_warning
                extra = "；".join(str(w) for w in warnings)[:200]
                s.blockblend_anim_warning = f"{base}；{extra}" if base else extra
            _retry_attempt = 0
            _retry_timer = None
        else:
            s.blockblend_status = "未连接"
            s.blockblend_last_error = error
            _schedule_retry()
        return None

    bpy.app.timers.register(_update_ui, first_interval=0)


def _schedule_retry():
    """按指数退避调度一次重试；已有排队的重试则不重复排。"""
    global _retry_attempt, _retry_timer
    if _retry_timer is not None:
        return
    delay = next_retry_delay(_retry_attempt)
    _retry_attempt += 1
    _retry_timer = bpy.app.timers.register(_retry_callback, first_interval=delay)


def _retry_callback():
    """重试 timer 回调（主线程）。重新序列化+发送；全量快照幂等，与防抖并发无害。"""
    global _retry_timer
    _retry_timer = None
    scene = bpy.context.scene
    if scene is None:
        return None
    if not scene.blockblend_enabled or scene.blockblend_paused:
        global _retry_attempt
        _retry_attempt = 0
        return None
    payload = _serialize(scene)
    if payload is None:
        return None
    port = _port()
    if not _start_send(payload, port):
        # 有在途发送：放弃本次重试。在途发送失败时 _update_ui 会重新
        # 排重试，成功则无需重试
        return None
    return None


def stop():
    """停止同步：取消排队中的防抖/重试 timer，重置状态显示为「已停止」。

    由「停止」按钮调用。飞行中的发送线程不会回写状态（_update_ui 有
    enabled 守卫）；depsgraph 监听保持挂载，但 enabled=False 时直接短路。
    """
    global _timer, _dirty, _retry_timer, _retry_attempt, _sending
    for t in (_timer, _retry_timer):
        if t is not None:
            try:
                bpy.app.timers.unregister(t)
            except ValueError:
                pass
    _timer = None
    _retry_timer = None
    _dirty = False
    _sending = False
    _retry_attempt = 0
    scene = bpy.context.scene
    if scene is not None:
        scene.blockblend_status = "已停止"


def sync_now():
    """立即推送一次全量快照（「开启」按钮/勾选启用时调用；亦作手动对齐手段）。"""
    scene = bpy.context.scene
    if scene is None:
        return
    payload = _serialize(scene)
    if payload is None:
        return
    port = _port()
    # 手动对齐：在途时静默跳过（在途快照即对齐快照，幂等）
    _start_send(payload, port)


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
    global _timer, _retry_timer, _sending
    for t in (_timer, _retry_timer):
        if t is not None:
            try:
                bpy.app.timers.unregister(t)
            except ValueError:
                pass
    _timer = None
    _retry_timer = None
    _sending = False
