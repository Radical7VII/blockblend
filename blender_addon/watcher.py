"""监听 depsgraph 变更，防抖后触发序列化+发送。

序列化在主线程（bpy 数据线程不安全），发送在子线程（避免阻塞 UI）。
发送失败后按指数退避（1s→2s→4s→8s→10s 封顶）自动重试，成功后清零；
错误详情写入 scene.blockblend_last_error，供面板展示。
"""
import bpy
import math
import queue
import threading
import time
import traceback
import uuid
from datetime import datetime
from typing import Dict
from .serializer import to_incremental, _cube_visible
from .client import SyncClient, next_retry_delay
from .coord import effective_fps, frame_to_time, payload_fingerprint
from .animlib import time_origin
from . import debuglog

_timer = None
_dirty = False
# 尾沿防抖时间戳（time.monotonic()）：非模态连续变更（如 N 面板数值拖动）
# 每次 _mark_dirty() 刷新，_timer_callback 到期若距上次变更不足 debounce_ms
# 则顺延，避免中间态按固定周期泄漏。0.0 表示立即发送（模态确认收尾或单测直调）。
_last_dirty_at = 0.0
# 拉取后抑制首次 sync_now（2026-08-18）：PullOperator 置 enabled 前设 True，
# props 回调跳过全量推——拉取刚应用 BB 内容，立即推回会覆盖 BB 导致错位。
_suppress_next_sync = False
_retry_attempt = 0
_retry_timer = None
_retry_manual = False
_retry_full = False
_retry_force_rebind = False
_explicit_timer = None
_explicit_request = None
# 超时幂等重试：同一内容指纹在网络/超时失败重试时复用同一 request_id，
# BB 端已应用则直接返回 duplicate=true，不重复写 Undo 也不误判 revision 过期。
_inflight_request_id: str | None = None
_inflight_request_fp: str | None = None
_last_pending_count = 0
# 场景对象集合签名：删除最后一个 cube 时 Blender 5.3 只发 Scene/Collection，
# 靠对象集合变化即时捕获删除，不等 250ms 可见性轮询。
_last_obj_set_sig: tuple = ()
# 上次通知过 /anim-active 的 (arm_id, anim_id)：原生 Action Editor 切动作时跟随通知 BB
_last_active_action_binding: tuple | None = None
# 是否有发送线程在途（主线程读写；子线程不碰）。全量快照幂等，
# 在途时跳过新发送不会丢数据：期间变更置 _dirty 后由 depsgraph 重新注册 timer 补发
_sending = False
_send_result_timer = None
# 方向感知（双向同步）：BL 端最后确认的序列化指纹（ack 基线）。
# watcher 序列化后对比：相同 = 内容与 BB 最后推来的一致（回声/幂等）→ 不推；
# 不同 = BL 侧真实编辑 → 推。receiver apply 成功后调用 ack_fingerprint()
# 刷新基线——「BB 操作 → BL」与「BL 操作 → BB」严格单向，无回声、无定时抑制。
_last_acked_fp: str | None = None
# 上次记过日志的回声指纹（2026-08-23 空场景刷屏修复）：内容与 ack 基线一致
# 但 depsgraph 事件反复触发时，同一 fp 的回声每 500ms 刷一条日志——只在
# fp 变化时记一次。stop/unregister 时清零。
_last_echo_fp: str | None = None
# 在途发送的内容指纹（_timer_callback 设置，_update_ui 成功时前移 ack 基线）。
# 模块级：_update_ui 是 _send 的嵌套闭包，看不到 _timer_callback 的局部变量。
# _sending 保证同一时刻只有一个在途发送，无并发竞争。
_outgoing_fp: str | None = None
# 上次成功推送的对象指纹表（BL→BB 增量同步基线）：_update_ui 成功后前移。
# None/空 = 未推送过（首推全量）；增量 payload 只带变化对象 + deleted。
# 失败重试不更新 → 重发全部未确认变化（与 BB→BL sentFps 语义对称）。
_sent_fps: Dict[str, str] | None = None
# _sent_fps 所属的 scene_id：场景切换（scene_id 变化）时旧场景指纹表不能
# 当新场景的 diff 基线——新场景对象全部算「新增」本无碍，但旧场景对象
# 会全部进 deleted 被 BB 端误删（复制场景时 blockblend_id 保留 → 共享 id
# 对象被删）。切场景强制回退全量首推（2026-08-07 修）。
_sent_fps_scene_id: str | None = None
# 在途发送的 per-object 指纹表（_start_send 设置，_update_ui 成功时前移 _sent_fps）。
# 模块级：与 _outgoing_fp 同理（_update_ui 是 _send 的嵌套闭包）。
_pending_next_fps: Dict[str, str] | None = None
_pending_next_fps_scene_id: str | None = None
# 发送代际：_start_send 每次递增并捕获进 _send 线程；stop/unregister 时递增
# 使所有在途线程的结果作废——否则 stop→start 快速切换时，旧线程的
# _update_ui 会把新发送的 _outgoing_fp/_pending_next_fps 当作自己的成功
# 结果（ack 基线错乱、增量基线前移到错误内容），且误清新发送的 _sending
# 标志导致并发发送（2026-08-07 竞态修复）。
_send_id = 0
_active_send_id = 0
# apply 代际：receiver apply 成功（ack_fingerprint）时递增，作废在途发送的
# 基线前移。在途 BL→BB 发送期间，一次 BB→BL apply 已经把基线推进到 apply 后
# 状态；若在途 _update_ui 仍用发送前快照覆盖，基线被回滚 → 下次序列化把
# 对端刚推来并应用的内容当变化重发（回声往返）。与 _send_id 的 stop→start
# 作废区别：这里无新发送在途，_update_ui 必须仍清 _sending（否则永久卡死）。
_apply_epoch = 0
# 上次同步时的播放范围;变化时强制触发(改 frame_start/end 的 depsgraph 事件
# 里 id 是 scene 本身,不是 MESH/EMPTY,会被 _has_relevant_change 过滤)
_last_frame_range: tuple = None
# 可见性轮询：按 H / Outliner 眼睛 / 显示器图标都是 view layer / UI 状态，
# **不产生 depsgraph 更新**（_on_depsgraph_update 收不到 MESH 事件），隐藏/
# 显示永远不触发同步（2026-08-16 修）。常驻轻量轮询补这个盲区：enabled 时
# 每 _VIS_POLL_INTERVAL 秒对比一次场景可见性快照，变化 → _mark_dirty() 走
# 常规防抖+发送。enabled=False 时空转（只读一个布尔，无副作用）。
_VIS_POLL_INTERVAL = 0.25
_vis_timer = None
_last_vis_sig: tuple = ()

# 模式轮询（2026-08-22）：BL 进入 Pose Mode → BB 切动画模式（animate），
# 切回 Object/其它 → BB 编辑模式（edit）。模式变化不产生 depsgraph 更新
#（无数据变更），只能靠常驻轻量轮询补盲区（与可见性轮询同构）。enabled 时
# 每 _MODE_POLL_INTERVAL 秒对比一次 bpy.context.mode，变化 → 后台 POST /mode
# （fire-and-forget：控制消息可丢失，下次变化重发）。本地预览独立更新。
_MODE_POLL_INTERVAL = 0.25
_mode_timer = None
_last_mode: str | None = None
_last_preview_binding = None
# 动画脏标记(2026-08-16)：True = 动画输出可能变了，serialize 必须重算动画
# 指纹(_anim_fingerprint 遍历 fcurve)；False = 动画一定没变，serializer 懒算
# 直接复用缓存。仅当 depsgraph 含 Action 事件(增删/编辑 keyframe)或播放范围
# 变化或场景切换时置 True；纯几何编辑(MESH/EMPTY 无 Action)不动它，动画指纹
# 懒算跳过。serialize 成功后清 False。首次(初始 True)必须全算。
_anim_dirty = True
# 上次序列化的场景 id：切场景(blockblend_id 变)时新场景动画不同，强制重算
_serialized_scene_id: str | None = None

# Pose Mode 插帧检测：不依赖 Action 数据块（5.x 按 I 可能只发 ARMATURE）。
# 比 fcurve 点的帧/值/插值，变了才 /sync。摆骨不改 fcurve → 不同步位移。
_last_kf_sig: tuple | None = None


def _merge_acked(payload: Dict) -> None:
    """把 BB 推来并 apply 的对象指纹并入增量基线 _sent_fps。

    只 upsert payload 实际包含的对象，其余对象保留旧基线——否则用整场景
    to_incremental(payload, None) 覆盖会把「apply 时场景里已存在的本地未推送
    编辑」也记为已同步（_sent_fps 前移 → 下次增量 diff 判该对象无变化 →
    编辑永久吞掉）。deleted 的对象不在此处理：它们已被 BL 删除，下次序列化
    的增量 diff 会自然产出 deleted。
    """
    global _sent_fps, _sent_fps_scene_id
    _, next_fps = to_incremental(payload, None)
    cur = dict(_sent_fps) if _sent_fps else {}
    for prefix, key in (("b", "bones"), ("c", "cubes"), ("a", "animations")):
        for item in payload.get(key) or []:
            k = f"{prefix}:{item['id']}"
            if k in next_fps:
                cur[k] = next_fps[k]
    _sent_fps = cur
    _sent_fps_scene_id = payload.get("scene_id")


def ack_fingerprint(payload: Dict | None = None, force: bool = False) -> None:
    """receiver apply 成功后调用：把 BB 推来并应用的内容记为已确认。

    之后 watcher 检测到与 BB 推来内容相同的状态（回声）时不推；
    BL 侧真实编辑使指纹变化时才推。成本 = 一次全量序列化
    （操作完成粒度 apply 频率低，可接受）。

    同时前移增量基线 _sent_fps：BB 推来并 apply 后场景内容已变，
    若基线不动，下次 BL 编辑会把 BB 推来的内容当「变化」重发。

    并发语义（2026-08-13 审计修复）：
    - 递增 _apply_epoch 作废在途 BL→BB 发送——其 _update_ui 若用发送前
      快照覆盖基线，会把 apply 刚推进的基线回滚，产生回声往返。
    - 防抖窗口内有挂起的本地编辑（_dirty/_timer）时，**不能**用「apply 后
      整场景」覆盖基线：那会把这条还没推出去的编辑一并记为已确认而永久
      吞掉（LWW 只该丢同对象冲突，不该吞无关对象）。此时只把 apply 涉及的
      对象并入 _sent_fps，整场景 ack 基线保持不动（允许一次回声，比吞编辑
      安全——回声在 BB 端幂等，一次往返即止）。

    force=True（2026-08-18 Pull 场景）：用户主动拉取，apply 覆盖一切——
    此时 _dirty 是 apply 的场景变更触发（BB 权威内容），不是本地编辑。
    若走 _dirty 分支不覆盖基线，防抖 timer 会在 execute 返回后推全量
    （指纹 ≠ 旧基线）→ BL 的表示覆盖回 BB → 用户实测「拉取后 BB 全部
    偏移」（模型坐标 vs BB 局部语义）。force 清 dirty/timer + 覆盖基线，
    拉取后静默；用户后续编辑指纹变化才推。
    """
    global _last_acked_fp, _sent_fps, _sent_fps_scene_id, _apply_epoch, _dirty, _timer
    _apply_epoch += 1
    scene = bpy.context.scene
    if scene is None:
        return
    if _dirty or _timer is not None:
        if payload is not None and not force:
            _merge_acked(payload)
            return
        if force:
            # Pull 场景：apply 触发的防抖取消，基线用 BB 权威内容覆盖
            _dirty = False
            if _timer is not None:
                try:
                    bpy.app.timers.unregister(_timer)
                except (ValueError, RuntimeError):
                    pass
            _timer = None
    if force:
        # 基线 = BL 当前 serialize（apply 后 = BB 内容）：BL 的表示才是后续
        # 增量对比的基准——用 BB payload 的话，BL serialize 与 payload 的
        # 53 个视觉等效差异（欧拉歧义/镜像）会每次编辑都当「变化」重推。
        # 序列化失败回退 payload（至少基线存在，防抖已清不推）。
        p = _serialize(scene) or payload
    else:
        p = payload if payload is not None else _serialize(scene)
    if p is not None:
        _last_acked_fp = payload_fingerprint(p)
        _, _sent_fps = to_incremental(p, None)
        _sent_fps_scene_id = p.get("scene_id")


def note_model_applied(scene, before):
    """Merge only the Blender fingerprints changed by a remote apply."""
    global _apply_epoch, _last_acked_fp, _sent_fps, _sent_fps_scene_id
    global _anim_dirty, _last_vis_sig, _last_obj_set_sig, _last_kf_sig
    _apply_epoch += 1
    _anim_dirty = True
    after = _serialize(scene)
    if after is None:
        raise RuntimeError("无法建立增量确认基线")
    _, old = to_incremental(before, None) if before else ({}, {})
    _, current = to_incremental(after, None)
    merged = dict(_sent_fps if _sent_fps_scene_id == after["scene_id"]
                  and _sent_fps is not None else old)
    for key in old.keys() - current.keys():
        merged.pop(key, None)
    for key, fp in current.items():
        if old.get(key) != fp:
            merged[key] = fp
    _sent_fps, _sent_fps_scene_id = merged, after["scene_id"]
    if merged == current:
        _last_acked_fp = payload_fingerprint(after)
    else:
        _last_acked_fp = None
        _mark_dirty()
    _last_vis_sig = _visibility_sig(scene)
    _last_obj_set_sig = _scene_obj_set_sig(scene)
    _last_kf_sig = _keyframe_sig(scene)
    note_action_activated(scene, _active_managed_arm(scene))
    _reset_live_pose(scene, send_clear=False, handoff=False)


def _scene_str(scene, attr: str) -> str:
    """安全读取场景字符串属性（忽略离线测试 MagicMock 返回的非 str 值）。"""
    if scene is None:
        return ""
    v = getattr(scene, attr, "")
    return v if isinstance(v, str) else ""


def _scene_int(scene, attr: str, default: int = -1) -> int:
    """安全读取场景整数属性（排除 bool 与 MagicMock）。"""
    if scene is None:
        return default
    v = getattr(scene, attr, default)
    if isinstance(v, int) and not isinstance(v, bool):
        return v
    return default


def bind_project_from_payload(scene, data: Dict | None) -> None:
    """从 /snapshot 或 /sync ACK 更新场景的 Blockbench 工程绑定与 revision。"""
    if scene is None or not isinstance(data, dict):
        return
    pid = data.get("project_id")
    if isinstance(pid, str) and pid:
        try:
            scene.blockblend_target_project_id = pid
        except Exception:
            pass
    pname = data.get("project_name")
    if isinstance(pname, str):
        try:
            scene.blockblend_target_project_name = pname
        except Exception:
            pass
    sid = data.get("session_id")
    if isinstance(sid, str) and sid:
        try:
            scene.blockblend_session_id = sid
        except Exception:
            pass
    rev = data.get("revision")
    if isinstance(rev, int) and not isinstance(rev, bool) and rev >= 0:
        try:
            scene.blockblend_last_revision = rev
        except Exception:
            pass
    for attr in ("blockblend_conflict_code", "blockblend_conflict_detail"):
        try:
            if hasattr(scene, attr):
                setattr(scene, attr, "")
        except Exception:
            pass


def _binding_fields(scene, *, full: bool, force_rebind: bool,
                    outgoing_fp: str) -> Dict:
    """主线程采集出站 /sync 的幂等 request_id、目标工程绑定与 base_revision。"""
    global _inflight_request_id, _inflight_request_fp
    meta: Dict = {}
    if _inflight_request_id and _inflight_request_fp == outgoing_fp:
        req_id = _inflight_request_id
    else:
        req_id = uuid.uuid4().hex
        _inflight_request_id = req_id
        _inflight_request_fp = outgoing_fp
    meta["request_id"] = req_id
    pid = _scene_str(scene, "blockblend_target_project_id")
    sid = _scene_str(scene, "blockblend_session_id")
    rev = _scene_int(scene, "blockblend_last_revision", -1)
    if pid:
        meta["target_project_id"] = pid
    if sid:
        meta["target_session_id"] = sid
    if force_rebind:
        meta["force_rebind"] = True
    elif not full and rev >= 0:
        meta["base_revision"] = rev
    return meta


def _attach_binding_fields(payload: Dict, scene, *, full: bool,
                           force_rebind: bool, outgoing_fp: str) -> Dict:
    """为出站 /sync 附加幂等 request_id、目标工程绑定与 base_revision。"""
    out = dict(payload)
    out.update(_binding_fields(
        scene, full=full, force_rebind=force_rebind, outgoing_fp=outgoing_fp))
    return out


def _count_payload_changes(payload: Dict) -> int:
    return (
        len(payload.get("bones") or ())
        + len(payload.get("cubes") or ())
        + len(payload.get("meshes") or ())
        + len(payload.get("animations") or ())
        + len(payload.get("deleted") or ())
    )


def get_sync_diagnostics(scene) -> Dict:
    """供面板展示的生产诊断快照（无副作用，可在 UI draw 中安全调用）。"""
    conflict_code = _scene_str(scene, "blockblend_conflict_code")
    conflict_detail = _scene_str(scene, "blockblend_conflict_detail")
    last_err = _scene_str(scene, "blockblend_last_error")
    last_sync = _scene_str(scene, "blockblend_last_sync")
    enabled = bool(getattr(scene, "blockblend_enabled", False)) if scene is not None else False
    if _suspend_depth:
        state = "importing"
    elif conflict_code in ("project_mismatch", "revision_stale"):
        state = "conflict"
    elif _pending_edit or _active_modal_edit():
        state = "waiting_confirm"
    elif _sending:
        state = "sending"
    elif _retry_timer is not None:
        state = "retrying"
    elif not enabled:
        state = "paused"
    elif last_err:
        state = "error"
    elif last_sync:
        state = "synced"
    else:
        state = "idle"
    pending = _last_pending_count
    if pending == 0 and (_dirty or _pending_edit):
        pending = 1
    return {
        "state": state,
        "pending_count": pending,
        "retry_attempt": _retry_attempt,
        "project_id": _scene_str(scene, "blockblend_target_project_id"),
        "project_name": _scene_str(scene, "blockblend_target_project_name"),
        "session_id": _scene_str(scene, "blockblend_session_id"),
        "revision": _scene_int(scene, "blockblend_last_revision", -1),
        "conflict_code": conflict_code,
        "conflict_detail": conflict_detail,
    }


def on_active_model_changed(scene) -> None:
    """活动模型切换后清理序列化缓存并按需触发确认同步。"""
    global _anim_dirty, _last_kf_sig, _last_vis_sig, _last_obj_set_sig
    global _last_length_sig, _last_active_action_binding
    _anim_dirty = True
    _last_kf_sig = None
    _last_vis_sig = ()
    _last_obj_set_sig = ()
    _last_length_sig = None
    _last_active_action_binding = None
    try:
        from .serialize_mc import clear_rest_cache, clear_size_cache
        from .serializer import clear_uv_cache
        clear_rest_cache()
        clear_size_cache()
        clear_uv_cache()
    except Exception:
        pass
    if scene is not None and not _suspend_depth and getattr(scene, "blockblend_enabled", False):
        _request_sync()


def _prefs():
    """当前 addon 的偏好设置；未注册/不可用时返回 None。"""
    addon = bpy.context.preferences.addons.get(__package__)
    return addon.preferences if addon is not None else None


def _debounce_ms():
    prefs = _prefs()
    if prefs is not None:
        val = getattr(prefs, "blockblend_debounce_ms", 80)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return val
    return 80


def _scale():
    prefs = _prefs()
    return prefs.blockblend_scale if prefs is not None else 16.0


def _port():
    prefs = _prefs()
    return prefs.blockblend_port if prefs is not None else 32456


def _is_bpy_type(obj, *type_names: str) -> bool:
    """安全判断 obj 是否为指定 bpy.types 类型（兼容离线 MagicMock）。"""
    types_ns = getattr(bpy, "types", None)
    if types_ns is None:
        return False
    for name in type_names:
        t = getattr(types_ns, name, None)
        if isinstance(t, type) and isinstance(obj, t):
            return True
    return False


def _scene_obj_set_sig(scene) -> tuple:
    """场景内同步相关对象名集合签名（捕获删除最后一个 cube 等仅发 Scene 的事件）。"""
    if scene is None:
        return ()
    try:
        names = tuple(sorted(
            getattr(o, "name", "")
            for o in (getattr(scene, "objects", ()) or ())
            if getattr(o, "type", None) in ('MESH', 'EMPTY', 'ARMATURE')
        ))
        return (id(scene), names)
    except Exception:
        return ()


def _has_relevant_change(depsgraph):
    """MESH/EMPTY/ARMATURE 对象，或 Action/Mesh/Armature/Material/Image 数据块变更。"""
    try:
        for upd in depsgraph.updates:
            obj = upd.id
            if _is_bpy_type(obj, "Action", "Mesh", "Armature", "Material", "Image"):
                return True
            if getattr(obj, "type", None) in ('MESH', 'EMPTY', 'ARMATURE'):
                return True
    except Exception:
        return True
    return False


def _has_mesh_empty_update(depsgraph) -> bool:
    """depsgraph 是否有 MESH/EMPTY 数据块更新（几何/对象变更）。

    Pose 预览专用（2026-08-23）：区分「纯 pose 事件」与「混入几何编辑」——
    Pose Mode 摆骨发 ARMATURE 事件，主序列化输出（几何 rest + keyframe）不
    变，只有 ARMATURE 的批次可跳过主同步；混入 MESH/EMPTY 时必须进主同步。
    """
    try:
        for upd in depsgraph.updates:
            if getattr(upd.id, "type", None) in ('MESH', 'EMPTY'):
                return True
    except Exception:
        return True
    return False


def _frame_range_changed(scene) -> bool:
    """播放范围(frame_start/end)是否与上次同步时不同。"""
    global _last_frame_range
    cur = (id(scene), getattr(scene, "frame_start", None),
           getattr(scene, "frame_end", None))
    if cur != _last_frame_range:
        previous = _last_frame_range
        _last_frame_range = cur
        if previous is not None and previous[0] == cur[0]:
            from .animlib import capture_current_scene_range
            capture_current_scene_range(scene)
        return True
    return False


def _register_timer(callback, *, first_interval):
    """Blender register() returns None; the callback itself is the timer handle."""
    bpy.app.timers.register(callback, first_interval=first_interval)
    return callback


def _mark_dirty(immediate: bool = False):
    """置脏并调度尾沿防抖 timer。

    immediate=False（默认）：记录最新变更时刻 _last_dirty_at，连续非模态编辑
    （如 N 面板数值拖动）期间 _timer_callback 会顺延到停手满 debounce_ms 再推。
    immediate=True（模态算子确认收尾）：跳过二次防抖等待，立即落袋。
    """
    global _dirty, _timer, _last_dirty_at
    _dirty = True
    _last_dirty_at = 0.0 if immediate else time.monotonic()
    if _timer is None:
        delay = 0.001 if immediate else max(0.001, _debounce_ms() / 1000.0)
        _timer = _register_timer(_timer_callback, first_interval=delay)


# ── 模态编辑门控（2026-09-06，见 docs/blender/01-operator-edit-lifecycle.md）──
# 需求：只在编辑操作被 confirm(左键/回车) 或 cancel(右键/Esc) 收尾后同步，
# MOUSEMOVE 拖拽过程中的中间态不推。变换是 modal operator，depsgraph 在
# 拖拽中每帧都触发，旧的 80ms 防抖只在「事件流连续」时近似等于操作完成——
# 拖拽中暂停 >80ms 会把中间态推给 Blockbench。门控：检测到有会改同步数据的
# 模态编辑算子运行中（Window.modal_operators，Blender 5.2 实证可用）→ 只置
# _pending_edit，不调度发送；短轮询等到算子结束（confirm/cancel 都会移除
# modal handler）补发一次终态。cancel 路径内容已恢复原值，与 ack 基线一致，
# 由回声/幂等判定吞掉，不会白推。
_GATE_POLL_INTERVAL = 0.02   # 20ms：只在一个编辑手势运行期间轮询，比防抖小得多
_gate_timer = None
_pending_edit = False
# 纯视角导航 / 选区 / 界面布局类 modal（不改同步数据）不该把一次变更拖到导航结束才同步。
# 变换的 Alt 导航仍包在 TRANSFORM_OT_* 里，不受此影响（那个该门控）。
_IGNORED_MODAL_PREFIXES = (
    "VIEW3D_OT_move", "VIEW3D_OT_rotate", "VIEW3D_OT_zoom",
    "VIEW3D_OT_dolly", "VIEW3D_OT_walk", "VIEW3D_OT_fly",
    "VIEW3D_OT_navigate", "VIEW3D_OT_orbit",
    "VIEW3D_OT_ndof_", "VIEW3D_OT_select_box",
    "VIEW3D_OT_select_circle", "VIEW3D_OT_select_lasso",
    "VIEW2D_OT_", "IMAGE_OT_view_",
    "SCREEN_OT_area_", "SCREEN_OT_region_",
    "WM_OT_search_menu", "WM_OT_context_menu_enum",
)


def _active_modal_edit() -> bool:
    """当前是否有运行中、会改同步数据的模态编辑算子（拖拽工具）。

    变换(移动/缩放/旋转/gizmo)、挤出、雕刻/绘制笔刷、UV/曲线/节点/时间轴
    拖拽等都以 modal operator 运行、在 confirm/cancel 才收尾——运行期间就是
    MOUSEMOVE 中间态，按该语义门控（排除纯视角导航）。取不到上下文/异常
    （离线测试桩 MagicMock、无窗口）→ False，退化为不过滤（不因检测失败漏
    同步，中间态回退旧防抖语义，不劣于现状）。
    """
    try:
        ctx = getattr(bpy, "context", None)
        if ctx is None:
            return False
        wm = getattr(ctx, "window_manager", None)
        if wm is None:
            return False
        for win in getattr(wm, "windows", ()) or ():
            for op in getattr(win, "modal_operators", None) or ():
                bid = getattr(op, "bl_idname", "") or ""
                if bid.startswith(_IGNORED_MODAL_PREFIXES):
                    continue
                return True
    except Exception:
        return False
    return False


def _start_gate_timer() -> None:
    global _gate_timer
    if _gate_timer is None:
        _gate_timer = _register_timer(
            _on_gate_poll, first_interval=_GATE_POLL_INTERVAL)


def _stop_gate_timer() -> None:
    global _gate_timer
    if _gate_timer is not None:
        try:
            bpy.app.timers.unregister(_gate_timer)
        except (ValueError, RuntimeError):
            pass
        _gate_timer = None


def _on_gate_poll():
    """模态编辑收尾检测（_pending_edit 置位后短轮询；测试可同步驱动）。

    返回 None 停止；数字 = 下次间隔。任意相关模态算子结束（confirm/cancel
    都会移除 modal handler）→ 立即补发一次终态并停止。cancel 内容已恢复，回声
    判定吞掉。
    """
    global _gate_timer, _pending_edit, _last_dirty_at
    scene = bpy.context.scene
    if _suspend_depth or scene is None or not scene.blockblend_enabled:
        _gate_timer = None
        _pending_edit = False
        return None
    if _active_modal_edit():
        return _GATE_POLL_INTERVAL
    _gate_timer = None
    if _pending_edit:
        _pending_edit = False
        # 兼容单测中对 _mark_dirty() 无参 mock：先调 _mark_dirty() 再清 _last_dirty_at
        _mark_dirty()
        _last_dirty_at = 0.0
    return None


def _request_sync() -> None:
    """同步触发入口（depsgraph 几何/动画/播放范围变化共用）。

    模态编辑算子运行中（拖拽进行时）→ 只置 _pending_edit，不调度发送：
    MOUSEMOVE 中间态不同步。算子结束由 _on_gate_poll 检测 → 补发一次终态。
    无模态算子 → 照旧 _mark_dirty()（一次性操作/脚本/API 直接改即时同步）。
    可见性轮询等非 depsgraph 通道继续直接调 _mark_dirty，不进门控。
    """
    global _pending_edit
    if _active_modal_edit():
        _pending_edit = True
        _start_gate_timer()
        return
    if _pending_edit:
        # 之前被门控的变更已由本条 ungated 路径覆盖（如 cancel 的 restore 事件
        # 在算子结束后才求值）→ 交回常规防抖，清理待发标记与轮询
        _pending_edit = False
    _stop_gate_timer()
    _mark_dirty()


def _has_action_change(depsgraph) -> bool:
    """depsgraph 更新里是否有动画相关事件（动画输出可能变）。

    两类触发都要认，否则漏同步 keyframe 编辑：
    1. Action 数据块事件（增删 keyframe 的一种路径）。
    2. 挂 action 数据的对象事件（EMPTY/MESH/ARMATURE）——实测(Blender
       4.4)：改已有 keyframe 的 co、增删 keyframe(API 路径)、移动动画对象
       都只发对象事件、**不发 Action**；只认 Action 会漏掉 keyframe 编辑
       （懒算复用旧动画）。**ARMATURE（2026-08-23，F3）**：mcblend 场景
       Pose Mode 移动/插帧骨骼发 ARMATURE 事件——不认的话 pose bone 动画
       编辑不置 _anim_dirty → 懒算复用旧动画 → BB 动画模式不更新。
    纯几何编辑（不挂 action 的 MESH/EMPTY/ARMATURE 事件）→ 动画一定没变，
    可懒算（armature 编辑骨骼结构不算动画，但 Edit Mode 骨骼编辑会连带
    _has_relevant_change 放行，动画输出不变 → 无害多算一次）。
    异常时保守返回 True（拿不准就全算，宁慢勿漏）。
    """
    try:
        for upd in depsgraph.updates:
            o = upd.id
            if isinstance(o, bpy.types.Action):
                return True
            if getattr(o, "type", None) in ('EMPTY', 'MESH', 'ARMATURE'):
                ad = getattr(o, "animation_data", None)
                if ad is not None and getattr(ad, "action", None) is not None:
                    return True
    except Exception:
        return True
    return False


def _has_action_datablock_update(depsgraph) -> bool:
    """depsgraph 是否含 Action 数据块本身（插帧 / 改 fcurve）。

    与 `_has_action_change` 的区别：后者把「挂了 action 的 ARMATURE」也算
    动画可能变。Pose Mode 摆骨（不插帧）每个事件都命中 → 主同步
    `frame_set` 扫关键帧 → BL 视口跳、`frame_change_post` 把每一帧 pose
    打到 BB，两边闪同一套动作（2026-08-26）。摆姿势只走 /pose；真正插帧
    才有 Action 数据块事件。
    """
    try:
        for upd in depsgraph.updates:
            if isinstance(upd.id, bpy.types.Action):
                return True
    except Exception:
        return True
    return False


def _keyframe_sig(scene) -> tuple:
    """Action fcurve 的帧/值/插值指纹（不 frame_set）。变了 = 插了/改了 kf。"""
    try:
        from .serialize_mc import _anim_fcurves
    except Exception:
        return ()
    sig: list = []
    try:
        for o in getattr(scene, "objects", ()) or ():
            if getattr(o, "type", None) != "ARMATURE":
                continue
            ad = getattr(o, "animation_data", None)
            action = getattr(ad, "action", None) if ad is not None else None
            if action is None:
                continue
            for fc in _anim_fcurves(action, o):
                pts = tuple(
                    (round(float(kp.co[0]), 4),
                     round(float(kp.co[1]), 4),
                     str(getattr(kp, "interpolation", "")),
                     tuple(getattr(kp, "handle_left", ())),
                     tuple(getattr(kp, "handle_right", ())))
                    for kp in (getattr(fc, "keyframe_points", []) or [])
                )
                sig.append((str(getattr(fc, "data_path", "")),
                            int(getattr(fc, "array_index", 0) or 0),
                            pts))
    except Exception:
        return ()
    return tuple(sig)


# 导入等主线程重活期间暂停 BL→BB 推送（2026-08-21）：modal 分块导入时
# depsgraph 持续变更，不挂起会把半成品场景推给 Blockbench。计数式，
# suspend/resume 成对调用，可嵌套；stop() 是关闭同步，与此正交。
_suspend_depth = 0


def suspend() -> None:
    """暂停 BL→BB 推送（防抖触发与发送全部短路）。导入期间调用。"""
    global _suspend_depth
    _suspend_depth += 1


def resume() -> None:
    """恢复推送（与 suspend 成对）。深度归零即恢复。"""
    global _suspend_depth
    if _suspend_depth > 0:
        _suspend_depth -= 1


# ── 动画模式操作同步（BL Pose 预览，2026-08-23）─────────────────────
# BL Pose Mode 移动骨骼（**不插帧**）→ POST /pose → BB 动画模式纯预览
# 当前帧姿势（不落 keyframe）。与动画同步（F3，插帧后 keyframe）互补：
# 插帧走 /sync 的 fcurve 采样；不插帧的摆动走本通道。
_LIVE_INTERVAL = 1 / 30
_pose_timer = None
_pose_dirty = False
_pose_baseline = None
_last_pose_modal = None
_last_pose_fp = None
_pose_handoff_pending = False
_last_timeline_sent = None
_last_timeline_at = float("-inf")
_timeline_echo_until = 0.0
_last_selection_sent = None


def _live_preference(name):
    return getattr(_prefs(), name, True)


def _rna_key(value):
    pointer = getattr(value, "as_pointer", None)
    return pointer() if callable(pointer) else id(value)


def live_scene_key(scene):
    return (_rna_key(scene), _scene_str(scene, "blockblend_target_project_id"))


def update_live_subscription(scene, snapshot=None):
    from . import events
    if (scene is not None and getattr(scene, "blockblend_enabled", False)
            and live_scene_key(scene)[1]):
        cursor = (snapshot or {}).get("event_seq")
        session = (snapshot or {}).get("session_id")
        checkpoint = (session, cursor) if session and isinstance(cursor, int) else None
        if checkpoint is None:
            events.start(_port(), live_scene_key(scene))
        else:
            events.start(_port(), live_scene_key(scene), checkpoint)
    else:
        events.stop()


def _is_pose_event(depsgraph) -> bool:
    """depsgraph 是否有 pose 变化（Pose Mode 的 ARMATURE/pose 数据块事件）。

    Pose Mode 移动/旋转骨骼（含不插帧）产生 ARMATURE 对象事件或 pose 数据块
    （bpy.types.Pose，type 无值）事件；Edit Mode 改骨骼结构也是 ARMATURE 事件，
    但 mode 是 EDIT 而非 POSE → 不算 pose。pose 数据块用特征检测
    （bone_groups 是 Pose 独有，armature data 没有）。
    """
    if _current_bb_mode() != 'animate':
        return False
    try:
        for upd in depsgraph.updates:
            o = upd.id
            t = getattr(o, "type", None)
            if t == 'ARMATURE':
                return True
            if t is None and hasattr(o, "bones") and hasattr(o, "bone_groups"):
                return True  # bpy.types.Pose（type 无值的非 ID 数据块）
    except Exception:
        return False
    return False


def _mark_pose_dirty() -> None:
    global _pose_timer, _pose_dirty
    _pose_dirty = True
    if _pose_timer is None:
        _pose_timer = _register_timer(_on_pose_timer, first_interval=_LIVE_INTERVAL)


_pose_cond = threading.Condition()
_pose_pending = None
_live_controls = {}
_pose_stop = False
_pose_worker = None
_pose_worker_generation = 0


def _ensure_pose_worker() -> None:
    global _pose_worker, _pose_stop
    if _pose_worker is not None and _pose_worker.is_alive():
        return
    _pose_stop = False
    _pose_worker = threading.Thread(
        target=_pose_worker_loop, args=(_port(), _pose_worker_generation), daemon=True)
    _pose_worker.start()


def _queue_pose(pose: dict) -> None:
    global _pose_pending
    with _pose_cond:
        _pose_pending = pose
        _pose_cond.notify()


def _queue_live_control(method, *args):
    _ensure_pose_worker()
    with _pose_cond:
        # Move replaced values to the tail to preserve the order of latest updates.
        _live_controls.pop(method, None)
        _live_controls[method] = args
        _pose_cond.notify()


def _pose_worker_once(port, generation=None) -> bool:
    global _pose_pending
    with _pose_cond:
        current = lambda: not _pose_stop and (
            generation is None or generation == _pose_worker_generation)
        while current() and _pose_pending is None and not _live_controls:
            _pose_cond.wait()
        if not current():
            return False
        if _live_controls:
            method = next(iter(_live_controls))
            args = _live_controls.pop(method)
        else:
            method, args = "post_pose", (_pose_pending,)
            _pose_pending = None
    try:
        ok, error = getattr(SyncClient.shared(port), method)(*args)
        if not ok:
            print(f"[blockblend] {method}: {error}")
    except Exception as exc:
        print(f"[blockblend] {method}: {exc}")
    return True


def _pose_worker_loop(port, generation) -> None:
    while _pose_worker_once(port, generation):
        pass


def _stop_pose_worker() -> None:
    global _pose_stop, _pose_pending, _pose_worker, _pose_worker_generation
    with _pose_cond:
        _pose_stop = True
        _pose_pending = None
        _live_controls.clear()
        _pose_worker_generation += 1
        _pose_worker = None
        _pose_cond.notify_all()


def _pose_sample(scene):
    from . import animlib
    from .serialize_mc import serialize_pose_preview
    arm = _active_managed_arm(scene)
    scope = live_scene_key(scene)
    if (arm is None or not scope[1] or _current_bb_mode() != "animate"
            or bpy.context.active_object != arm):
        return None, None
    key = (scope, _rna_key(arm), animlib.active_id(arm),
           float(scene.frame_current_final))
    return key, serialize_pose_preview(scene, scale=_scale(), scoped=True)


def _reset_live_pose(scene, *, send_clear=True, capture=True, handoff=None):
    global _pose_baseline, _last_pose_fp, _pose_pending, _last_pose_modal
    global _pose_dirty, _pose_handoff_pending
    if send_clear and (_last_pose_fp or _pose_handoff_pending):
        frame = float(scene.frame_current_final)
        _ensure_pose_worker()
        _queue_pose({"frame": frame, "time": frame_to_time(frame, effective_fps(scene), time_origin(scene)),
                     "bones": {}, "clear": True, "target_project_id": live_scene_key(scene)[1]})
        _pose_handoff_pending = False
    elif send_clear:
        _pose_handoff_pending = False
    else:
        with _pose_cond:
            _pose_pending = None
        if handoff is not None:
            _pose_handoff_pending = bool(handoff)
    _last_pose_fp = _last_pose_modal = None
    _pose_dirty = False
    if capture and _live_preference("blockblend_live_pose"):
        key, pose = _pose_sample(scene)
        _pose_baseline = (key, pose) if pose is not None else None
    else:
        _pose_baseline = None


def _on_pose_timer():
    global _pose_timer, _pose_dirty
    scene = bpy.context.scene
    try:
        if (scene is not None and scene.blockblend_enabled and not _suspend_depth
                and getattr(bpy.context, "active_object", None) is not None):
            if _pose_dirty or _last_pose_fp:
                _send_pose_preview(scene)
            if _last_pose_fp and _active_modal_edit():
                _pose_dirty = False
                return _LIVE_INTERVAL
    except Exception as exc:
        scene.blockblend_last_error = f"实时姿态采样失败: {exc}"
        print(f"[blockblend] {scene.blockblend_last_error}")
    _pose_timer = None
    _pose_dirty = False
    return None


def _send_pose_preview(scene) -> None:
    global _pose_baseline, _last_pose_fp, _last_pose_modal, _pose_handoff_pending
    if not _live_preference("blockblend_live_pose"):
        _reset_live_pose(scene, capture=False)
        return
    key, pose = _pose_sample(scene)
    if pose is None:
        _reset_live_pose(scene, capture=False)
        return
    if _pose_baseline is None or key != _pose_baseline[0]:
        _reset_live_pose(
            scene,
            send_clear=(_pose_baseline is not None or bool(_last_pose_fp)),
            capture=False,
        )
        _pose_baseline = (key, pose)
        return
    baseline = _pose_baseline[1]
    original_basis = baseline.get("basis", {})
    basis = pose.get("basis", {})

    def changed(axes, reference):
        return any(abs(a - b) > 1e-6 * max(1, abs(b)) for a, b in zip(axes, reference))

    dirty = {
        bid: value for bid, value in pose["bones"].items() if bid in baseline["bones"]
        and (bid not in basis or bid not in original_basis or changed(basis[bid], original_basis[bid]))
        and any(changed(axes, baseline["bones"][bid][channel]) for channel, axes in value.items())
    }
    modal = _active_modal_edit()
    if modal and _last_pose_modal is None:
        _last_pose_modal = _last_pose_fp or {}
    elif not modal and _last_pose_modal is not None:
        cancelled = dirty == _last_pose_modal and dirty != (_last_pose_fp or {})
        _last_pose_modal = None
        if cancelled:
            _reset_live_pose(scene, capture=False)
            _pose_baseline = (key, pose)
            return
    if dirty == (_last_pose_fp or {}):
        return
    _last_pose_fp = dirty or None
    _pose_handoff_pending = False
    _ensure_pose_worker()
    _queue_pose({"frame": pose["frame"], "time": pose["time"], "bones": dirty,
                 "clear": not dirty, "target_project_id": live_scene_key(scene)[1]})


def _timeline_value(scene):
    frame = getattr(scene, "frame_current_final", None)
    if not isinstance(frame, (int, float)):
        return None
    screen = getattr(bpy.context, "screen", None)
    playing = getattr(screen, "is_animation_playing", False) is True
    scope = live_scene_key(scene)
    return (scope, frame_to_time(frame, effective_fps(scene), time_origin(scene)), playing) if scope[1] else None


_last_camera_sent = None
_camera_echo_until = 0.0


def _camera_view(scene):
    wm = getattr(bpy.context, "window_manager", None)
    for window in getattr(wm, "windows", ()):
        if window.scene != scene:
            continue
        for area in getattr(window.screen, "areas", ()):
            if area.type == 'VIEW_3D' and area.spaces.active.region_3d is not None:
                return area, area.spaces.active
    return None, None


def _camera_sample(scene, space):
    from mathutils import Vector
    from .coord import camera_to_bb

    region = space.region_3d
    target = region.view_location
    eye = target + region.view_rotation @ Vector((0, 0, region.view_distance))
    arm = _active_managed_arm(scene)
    centered = bool(arm.get("blockblend_centered_grid", True)) if arm else True
    camera = camera_to_bb(eye, target, region.view_perspective == 'ORTHO',
                          centered_grid=centered,
                          zoom=1 / max(region.view_distance, 0.0001),
                          fov=math.degrees(2 * math.atan(16 / max(space.lens, 1))))
    for key in ("position", "target"):
        camera[key] = [round(axis, 5) for axis in camera[key]]
    return camera


def apply_live_camera(scene, arm, camera):
    from mathutils import Vector
    from .coord import camera_from_bb

    global _camera_echo_until, _last_camera_sent
    area, space = _camera_view(scene)
    if space is None:
        return
    region = space.region_3d
    if region.view_perspective == 'CAMERA':
        return
    centered = bool(arm.get("blockblend_centered_grid", True))
    eye, target = camera_from_bb(camera, centered_grid=centered)
    direction = Vector(target) - Vector(eye)
    if direction.length < 1e-6:
        return
    region.view_perspective = 'ORTHO' if camera["ortho"] else 'PERSP'
    region.view_location = target
    region.view_rotation = direction.to_track_quat('-Z', 'Y')
    region.view_distance = (1 / camera["zoom"] if camera["ortho"] and camera.get("zoom")
                            else direction.length)
    if camera.get("fov") and 0 < camera["fov"] < 180:
        space.lens = 16 / math.tan(math.radians(camera["fov"]) / 2)
    area.tag_redraw()
    _camera_echo_until = time.monotonic() + 0.3
    _last_camera_sent = (live_scene_key(scene), _camera_sample(scene, space))
    with _pose_cond:
        _live_controls.pop("post_camera", None)


def _follow_camera(scene):
    global _last_camera_sent
    if not getattr(scene, "blockblend_enabled", False) or not getattr(scene, "blockblend_sync_camera", False):
        _last_camera_sent = None
        return
    project = _scene_str(scene, "blockblend_target_project_id")
    now = time.monotonic()
    if not project:
        return
    _, space = _camera_view(scene)
    if space is None or space.region_3d.view_perspective == 'CAMERA':
        return
    camera = _camera_sample(scene, space)
    current = (live_scene_key(scene), camera)
    previous, _last_camera_sent = _last_camera_sent, current
    if previous and previous[0] == current[0] and previous != current and now >= _camera_echo_until:
        _queue_live_control("post_camera", dict(camera, target_project_id=project))


def _follow_timeline(scene):
    global _last_timeline_sent, _last_timeline_at
    if (_suspend_depth or scene is None or not scene.blockblend_enabled
            or _current_bb_mode() != "animate"):
        return
    now = time.monotonic()
    value = _timeline_value(scene)
    if value is None or value == _last_timeline_sent:
        return
    if now < _timeline_echo_until:
        # The inbound handler already records the applied frame. Preserve later
        # user changes and let the next poll send them once the window expires.
        return
    if now - _last_timeline_at >= _LIVE_INTERVAL:
        _last_timeline_at = now
        _last_timeline_sent = value
        scope, seconds, playing = value
        _queue_live_control("post_timeline", seconds, playing, scope[1])


def _on_frame_change(scene=None, *_args):
    if (threading.current_thread() is not threading.main_thread()
            or _suspend_depth or scene is None or not scene.blockblend_enabled
            or _current_bb_mode() != "animate" or not live_scene_key(scene)[1]):
        return
    _reset_live_pose(scene, capture=False)
    if _live_preference("blockblend_live_pose"):
        _mark_pose_dirty()
    _follow_timeline(scene)


_FRAME_POLL_INTERVAL = _LIVE_INTERVAL
_frame_poll_timer = None


def _start_frame_poll():
    """register 时启动帧轮询（防重复注册：先清旧的 timer 再注册新的）。

    基线初始化：首次轮询记录当前帧（不触发），只响应之后的帧变化。
    """
    global _frame_poll_timer
    global _last_length_sig, _last_frame_range
    _last_length_sig = None
    _last_frame_range = None
    if _frame_poll_timer is not None:
        try:
            bpy.app.timers.unregister(_frame_poll_timer)
        except ValueError:
            pass
    _frame_poll_timer = _register_timer(
        _on_frame_poll, first_interval=_FRAME_POLL_INTERVAL)


_last_length_sig = None


def _frame_poll_sig(scene):
    """计算动作库元数据、帧率与活动绑定快照（供 _on_frame_poll 与 note_action_activated 共用）。"""
    render = getattr(scene, 'render', None)
    actions = tuple(
        (a.name, bool(getattr(a, 'use_frame_range', False)),
         float(getattr(a, 'frame_start', 0)), float(getattr(a, 'frame_end', 0)),
         bool(getattr(a, 'use_cyclic', False)),
         bool(getattr(a, 'use_fake_user', False)),
         str(a.get('blockblend_kf', '') or '') if hasattr(a, 'get') else '')
        for a in getattr(bpy.data, 'actions', ())
    )
    bindings = tuple(
        (o.name, getattr(getattr(getattr(o, 'animation_data', None), 'action', None), 'name', None))
        for o in getattr(scene, 'objects', ()) if getattr(o, 'type', None) == 'ARMATURE'
    )
    return (id(scene), getattr(render, 'fps', 24), getattr(render, 'fps_base', 1), actions, bindings)


def _active_managed_arm(scene):
    """与 serialize_mc / ui 一致的活动受管理 armature 解析。"""
    managed = [
        o for o in (getattr(scene, "objects", ()) or ())
        if getattr(o, "type", None) == 'ARMATURE' and o.get("blockblend_bb_bones") is not None
    ]
    selected = getattr(scene, "blockblend_active_armature", None)
    if selected in managed:
        return selected
    active = getattr(getattr(bpy, "context", None), "active_object", None)
    if active in managed:
        return active
    return managed[0] if managed else None


def note_action_activated(scene, arm=None) -> None:
    """算子调用 animlib.activate 后刷新帧范围与绑定基线，避免误触发整库重烘焙。"""
    global _last_frame_range, _last_length_sig, _last_active_action_binding
    if scene is None:
        return
    _last_frame_range = (
        id(scene), getattr(scene, "frame_start", None), getattr(scene, "frame_end", None)
    )
    _last_length_sig = _frame_poll_sig(scene)
    target = arm if arm is not None else _active_managed_arm(scene)
    if target is not None:
        from . import animlib
        aid = animlib.active_id(target)
        _last_active_action_binding = (id(target), str(aid) if aid else None)


def _on_frame_poll():
    """Follow native Action metadata and bindings even while sending is paused."""
    global _last_length_sig, _anim_dirty, _last_active_action_binding
    scene = bpy.context.scene
    if scene is None or _suspend_depth:
        return _FRAME_POLL_INTERVAL
    _follow_timeline(scene)
    sig = _frame_poll_sig(scene)
    previous = _last_length_sig
    same_scene = previous is not None and previous[0] == sig[0]
    changed = same_scene and sig != previous
    enabled = scene.blockblend_enabled
    had_range = _last_frame_range is not None and _last_frame_range[0] == id(scene)
    range_changed = enabled and _frame_range_changed(scene) and had_range
    if hasattr(scene, 'get') and scene.get('blockblend_range_owner'):
        from . import animlib
        displayed = scene.get('blockblend_display_range')
        if displayed is None or tuple(displayed) != (scene.frame_start, scene.frame_end):
            animlib.sync_active_range(scene, _active_managed_arm(scene))
    arm = _active_managed_arm(scene) if sig != previous else None

    if arm is not None:
        from . import animlib
        if not animlib.has_registry(arm):
            # Legacy files have no registry. Migrate their already managed Actions.
            animlib.ensure_entries(arm, getattr(bpy.data, "actions", ()))
        prior_id = animlib.active_id(arm)
        animlib.reconcile_native_actions(bpy.data, arm, scene)
        if changed and sig[4] != previous[4]:
            previous_name = dict(previous[4]).get(arm.name)
            current_action = animlib.current_action(arm)
            if previous_name and current_action and previous_name != current_action.name:
                actions = getattr(bpy.data, "actions", ())
                old = next((a for a in actions if a.name == previous_name), None)
                if old and animlib.entry_for_id(arm, animlib._g(old, 'blockblend_id')):
                    animlib.release_pose_channels(arm, old, current_action)
                    if hasattr(scene, 'blockblend_molang_preview'):
                        animlib.activate(scene, arm, animlib.active_id(arm))
        if hasattr(arm, 'blockblend_motion_rows'):
            from . import motion_ui
            motion_ui.sync_motion_rows(arm, sync_index=True)
        if enabled and changed and sig[4] != previous[4]:
            aid = animlib.active_id(arm)
            # A newly adopted native Action is selected after the push ACK.
            if aid and aid == prior_id and animlib.entry_for_id(arm, str(aid)) is not None:
                cur_binding = (id(arm), str(aid))
                if cur_binding != _last_active_action_binding:
                    _last_active_action_binding = cur_binding
                    _send_anim_active(str(aid))
    active_arm = arm or _active_managed_arm(scene)
    if active_arm is not None:
        from . import animlib
        cur_act = animlib.current_action(active_arm)
        if cur_act is not None and hasattr(cur_act, 'pose_markers') and animlib._g(cur_act, 'blockblend_event_markers') is not None:
            from . import action_ui
            action_ui.reconcile_event_markers(scene, active_arm, cur_act)
    _last_length_sig = _frame_poll_sig(scene) if arm is not None else sig

    if enabled and (changed or range_changed):
        _anim_dirty = True
        _request_sync()
    return _FRAME_POLL_INTERVAL


def _on_depsgraph_update(scene, depsgraph):
    global _anim_dirty, _last_kf_sig, _last_obj_set_sig
    if _suspend_depth or threading.current_thread() is not threading.main_thread():
        return
    if not scene.blockblend_enabled:
        return
    # MESH 数据块更新（UV 编辑 / apply 重建 mesh / 材质槽变化）→ UV 提取
    # 缓存失效。拖拽 bone（EMPTY 事件）不改 mesh 数据 → 缓存保留，序列化
    # 省掉 937 cube 的 UV 重提取（2026-08-18 性能优化）。
    try:
        has_mesh_update = any(
            _is_bpy_type(upd.id, "Mesh") for upd in depsgraph.updates)
    except Exception:
        has_mesh_update = False
    if has_mesh_update:
        from .serializer import clear_uv_cache
        from .serialize_mc import clear_size_cache
        clear_uv_cache()
        clear_size_cache()
    # 场景对象增删检测（Blender 5.3 删除最后一个 cube 只发 Scene/Collection 事件）
    obj_sig = _scene_obj_set_sig(scene)
    obj_set_changed = (
        bool(obj_sig) and bool(_last_obj_set_sig)
        and obj_sig[0] == _last_obj_set_sig[0]
        and obj_sig != _last_obj_set_sig
    )
    if obj_sig:
        _last_obj_set_sig = obj_sig
    # 播放范围变化(动画 length 跟随)或几何/动画变更 → 触发
    if _frame_range_changed(scene):
        # 播放范围决定动画 length 与 keyframe time 偏移：必须重算动画
        _anim_dirty = True
        _request_sync()
        return
    if _is_pose_event(depsgraph) or (
            _current_bb_mode() == "animate" and _has_action_datablock_update(depsgraph)):
        sig = _keyframe_sig(scene)
        if sig != _last_kf_sig and (sig or _last_kf_sig is not None):
            if _last_pose_fp:
                # Preserve Blockbench's active externalPose until debounced /sync
                # delivers the keyed frame, avoiding a snap-back flicker to the
                # previous keyframe.
                _reset_live_pose(scene, send_clear=False, capture=True, handoff=True)
            elif _pose_dirty or _pose_baseline is not None:
                _reset_live_pose(scene, send_clear=False, capture=True)
            _anim_dirty = True
            # 模态拖拽中（如 Graph/Dope Sheet 拖关键帧）不能用中间态覆盖 _last_kf_sig，
            # 确认后由 _serialize() 推进；非模态（按 I 插帧）则正常推进。
            if not _active_modal_edit():
                _last_kf_sig = sig
            _request_sync()
        elif _live_preference("blockblend_live_pose"):
            _mark_pose_dirty()
        return
    if not obj_set_changed and not _has_relevant_change(depsgraph):
        return
    # 只有 Action 事件才可能改动画输出(keyframe/结构)；纯几何编辑(MESH/EMPTY)
    # 不动动画 → 动画指纹可懒算复用。绑定结构变化(增删挂动画对象)由
    # serializer._anim_binding_from 兜底，无 Action 事件也会触发重算。
    if _has_action_change(depsgraph):
        _anim_dirty = True
    _request_sync()


def _visibility_sig(scene) -> tuple:
    """场景内所有 mesh（会输出 visibility 的同步对象）的可见性快照。

    与序列化共用 _cube_visible 判据（hide_get 按 H/眼睛、hide_viewport
    显示器图标任一隐藏即藏），保证「轮询检测的变化」与「序列化输出的
    变化」严格一致，不白触发/漏触发。key 用 blockblend_id（与 payload/
    指纹键一致），无 id 的名字兜底（首次序列化时 _obj_id 生成写回）。
    受管理骨架的骨骼隐藏状态也参与轮询。
    """
    from .serialize_mc import _bones_of
    out = []
    for obj in scene.objects:
        kind = getattr(obj, "type", None)
        if kind == 'ARMATURE' and obj.get("blockblend_bb_bones") is not None:
            out.extend(("bone", obj.name, bone.name, not getattr(bone, "hide", False))
                       for bone in _bones_of(obj))
        elif kind == 'MESH':
            cid = getattr(obj, "blockblend_id", None) or obj.name
            out.append(("mesh", cid, _cube_visible(obj)))
    return tuple(sorted(out))


def _selection_targets(arm):
    if arm is None:
        return
    stored = arm.get("blockblend_bb_bones", {})
    mode = getattr(bpy.context, "mode", "OBJECT")
    if bpy.context.active_object == arm and mode in {"POSE", "EDIT_ARMATURE"}:
        bones = arm.pose.bones if mode == "POSE" else arm.data.edit_bones
        for bone in bones:
            data = bone.bone if mode == "POSE" else bone
            bid = data.get("blockblend_id") or stored.get(bone.name, {}).get("id")
            if bid:
                yield "bones", bid, bone if hasattr(bone, "select") else data
    # Bone-parented cubes and meshes belong to this armature only.
    for obj in arm.children:
        metadata = obj.get("blockblend_bb")
        if getattr(obj, "type", None) == "MESH" and metadata and metadata.get("id"):
            yield ("meshes" if metadata.get("type") == "mesh" else "cubes"), metadata["id"], obj


def _live_selection(scene, arm=None):
    values = {"bones": set(), "cubes": set(), "meshes": set()}
    for kind, bid, target in _selection_targets(arm if arm is not None else _active_managed_arm(scene)):
        selected = target.select if kind == "bones" else target.select_get()
        if selected:
            values[kind].add(bid)
    return live_scene_key(scene), tuple(tuple(sorted(ids)) for ids in values.values())


def apply_live_selection(scene, arm, selection):
    selected = {kind: set(selection.get(kind, ())) for kind in ("bones", "cubes", "meshes")}
    for kind, bid, target in _selection_targets(arm):
        wanted = bid in selected[kind]
        if kind == "bones":
            target.select = wanted
            if hasattr(target, "select_head"):
                target.select_head = wanted
                target.select_tail = wanted
        elif bpy.context.mode == "OBJECT" and target.name in bpy.context.view_layer.objects:
            target.select_set(wanted)


def _follow_selection(scene):
    global _last_selection_sent
    arm = _active_managed_arm(scene)
    if arm is None or not _live_preference("blockblend_sync_selection") or _active_modal_edit():
        return
    value = _live_selection(scene, arm)
    previous = _last_selection_sent
    _last_selection_sent = value
    if value[0][1] and previous is not None and previous[0] == value[0] and previous != value:
        _queue_live_control("post_selection", *value[1], value[0][1])


def note_live_event_applied(scene, arm, events):
    global _last_mode, _last_preview_binding, _last_timeline_sent
    global _last_selection_sent, _last_kf_sig
    if any(kind in events for kind in ("mode_changed", "anim_state_changed", "timeline_changed")):
        from . import animlib
        if "mode_changed" in events or "anim_state_changed" in events:
            note_action_activated(scene, arm)
            _last_mode = _current_bb_mode()
            _last_preview_binding = (arm, animlib.current_action(arm), _last_mode)
            _last_kf_sig = _keyframe_sig(scene)
        _last_timeline_sent = _timeline_value(scene)
        _reset_live_pose(scene, send_clear=False, handoff=False)
        with _pose_cond:
            _live_controls.pop("post_timeline", None)
    if "selection_changed" in events or "mode_changed" in events:
        _last_selection_sent = _live_selection(scene, arm)
        with _pose_cond:
            _live_controls.pop("post_selection", None)


def _on_vis_poll():
    """可见性轮询回调（常驻 timer，register 启动 / unregister 停止）。

    隐藏/显示不触发 depsgraph → 只靠轮询发现。变化 → _mark_dirty() 走
    常规防抖+发送链路（序列化/指纹/回声判定全部复用）。返回下次间隔
    保持常驻。enabled=False 时空转（不更新基线：开启后首轮对比旧基线
    若触发，内容与 sync_now 全量一致，被回声判定吞掉，无多余推送）。

    **可见性同步是核心行为（2026-09-03 用户澄清）**：按 H 隐藏/显示必须
    默认自动同步，且只同步该可见性变化——走增量链路（to_incremental 只
    upsert 指纹变化的对象，visibility 在对象指纹里），不推全量、不连带
    其它对象。模式跟随（Pose↔动画）走独立轮询，不影响本轮询。
    """
    global _vis_timer, _last_vis_sig
    scene = bpy.context.scene
    if scene is None:
        _vis_timer = None
        return None
    if not scene.blockblend_enabled:
        return _VIS_POLL_INTERVAL
    if _suspend_depth:
        # 挂起期间基线不动：导入完成后首轮对比旧基线若触发，内容与
        # ack 基线一致会被回声判定吞掉，不会白推
        return _VIS_POLL_INTERVAL
    _follow_selection(scene)
    sig = _visibility_sig(scene)
    if sig != _last_vis_sig:
        from .serialize_mc import sync_group_visibility
        for obj in scene.objects:
            if getattr(obj, "type", None) == 'ARMATURE' and obj.get("blockblend_bb_bones") is not None:
                sync_group_visibility(obj, obj.children)
        _last_vis_sig = sig
        _request_sync()
    return _VIS_POLL_INTERVAL


def _start_vis_poll():
    """register 时启动可见性轮询（防重复注册：先清旧的 timer 再注册新的）。"""
    global _vis_timer, _last_vis_sig
    _last_vis_sig = ()
    if _vis_timer is not None:
        try:
            bpy.app.timers.unregister(_vis_timer)
        except ValueError:
            pass
    _vis_timer = _register_timer(_on_vis_poll,
                                         first_interval=_VIS_POLL_INTERVAL)


# ── 模式轮询（2026-08-22）────────────────────────────────────────────


def _current_bb_mode() -> str:
    """Blender 当前模式 → Blockbench 模式：POSE → 'animate'，其余 → 'edit'。

    bpy.context.mode 取值：'OBJECT'/'EDIT_MESH'/'EDIT_ARMATURE'/'POSE'/
    'SCULPT'/'WEIGHT_PAINT' 等。用户只要求 Pose ↔ 动画、Object ↔ 编辑；
    EDIT/SCULPT 等建模模式归到 'edit'（BB 编辑模式，语义一致）。取不到
    context/mode（离线 fake/异常环境）→ 'edit'，不崩。
    """
    ctx = getattr(bpy, "context", None)
    if ctx is None:
        return "edit"
    try:
        m = getattr(ctx, "mode", "OBJECT") or "OBJECT"
    except Exception:
        return "edit"
    return "animate" if str(m).startswith("POSE") else "edit"


def _send_mode(mode: str, active_anim_id=None, time=None) -> None:
    """BL→BB 模式切换（后台线程 fire-and-forget）。失败只记日志不重试。"""
    port = _port()
    target_pid = _scene_str(getattr(bpy, "context", None) and bpy.context.scene,
                            "blockblend_target_project_id")
    def _do(port, target_pid, mode, active_anim_id, time):
        try:
            from .client import SyncClient
            client = SyncClient.shared(port)
            kwargs = {}
            if target_pid:
                kwargs["target_project_id"] = target_pid
            if active_anim_id is not None:
                kwargs["active_anim_id"] = active_anim_id
            if time is not None:
                kwargs["time"] = time
            ok, err = client.post_mode(mode, **kwargs)
            if not ok:
                print(f"[blockblend] [BL→BB] 模式切换失败({mode}): {err}")
        except Exception as e:
            print(f"[blockblend] [BL→BB] 模式切换异常: {e}")
    threading.Thread(target=_do, args=(port, target_pid, mode, active_anim_id, time),
                     daemon=True).start()


def _send_anim_active(anim_id: str) -> None:
    """BL→BB 设当前动画（后台线程 fire-and-forget）。失败只记日志不重试。

    用户在 BL 激活某动画（面板设当前/新建/复制后）→ BB Animation.select()
    把它设成当前播放/编辑的动画。同 /mode 控制消息语义。
    """
    port = _port()
    target_pid = _scene_str(getattr(bpy, "context", None) and bpy.context.scene,
                            "blockblend_target_project_id")
    def _do(port, target_pid, anim_id):
        try:
            from .client import SyncClient
            client = SyncClient.shared(port)
            if target_pid:
                ok, err = client.post_anim_active(anim_id, target_project_id=target_pid)
            else:
                ok, err = client.post_anim_active(anim_id)
            if not ok:
                debuglog.log(f"[BL→BB] 设当前动画失败({anim_id}): {err}")
        except Exception as e:
            debuglog.log(f"[BL→BB] 设当前动画异常: {e}")
    if _suspend_depth:
        return
    threading.Thread(target=_do, args=(port, target_pid, anim_id), daemon=True).start()


def _on_mode_poll():
    """模式轮询回调（常驻 timer，register 启动 / unregister 停止）。

    本地 REST/POSE 由偏好控制。联网模式跟随只在同步启用时发送，
    导入挂起期间暂停轮询。
    """
    global _mode_timer, _last_mode, _last_preview_binding
    scene = bpy.context.scene
    if scene is None:
        _mode_timer = None
        return None
    if _suspend_depth:
        return _MODE_POLL_INTERVAL
    mode = _current_bb_mode()
    arm = getattr(bpy.context, "active_object", None)
    managed = getattr(arm, "type", None) == 'ARMATURE' and arm.get("blockblend_bb_bones") is not None
    binding = None
    if managed:
        from . import animlib, molang_preview
        from .props import auto_pose_position
        binding = (arm, animlib.current_action(arm), mode)
        position = 'POSE' if mode == 'animate' or molang_preview.timeline_pose(arm) else 'REST'
        position_changed = (not arm.get("blockblend_native_rig") and
                            auto_pose_position() and arm.data.pose_position != position)
        if position_changed:
            arm.data.pose_position = position
            with molang_preview.pause():
                scene.frame_set(scene.frame_current, subframe=scene.frame_subframe)
        if position_changed or binding != _last_preview_binding:
            molang_preview.sync_for_arm(scene, arm)
    if scene.blockblend_enabled:
        update_live_subscription(scene)
        if binding != _last_preview_binding or (
                not _live_preference("blockblend_live_pose") and (_last_pose_fp or _pose_handoff_pending)):
            preserve_handoff = (
                _pose_handoff_pending
                and _live_preference("blockblend_live_pose")
                and binding is not None
                and _last_preview_binding is not None
                and binding[0] is _last_preview_binding[0]
                and _last_preview_binding[1] is None
                and binding[1] is not None
                and _last_preview_binding[2] == "animate"
                and binding[2] == "animate"
            )
            _reset_live_pose(
                scene,
                send_clear=not preserve_handoff,
                capture=preserve_handoff,
            )
    _last_preview_binding = binding
    if scene.blockblend_enabled and mode != _last_mode:
        _last_mode = mode
        if managed and mode == 'animate':
            _send_mode(mode, active_anim_id=animlib.active_id(arm),
                       time=frame_to_time(scene.frame_current_final, effective_fps(scene), time_origin(scene)))
        else:
            _send_mode(mode)
    return _MODE_POLL_INTERVAL


def _start_mode_poll():
    """register 时启动模式轮询（防重复注册：先清旧的 timer 再注册新的）。

    基线初始化为当前模式：首次轮询不发送（对齐现状），只响应之后的切换。
    """
    global _mode_timer, _last_mode, _last_preview_binding
    _last_mode = _current_bb_mode()
    _last_preview_binding = None
    if _mode_timer is not None:
        try:
            bpy.app.timers.unregister(_mode_timer)
        except ValueError:
            pass
    _mode_timer = _register_timer(_on_mode_poll,
                                          first_interval=_MODE_POLL_INTERVAL)


def _serialize(scene):
    """序列化 + 更新动画警告。返回 payload 或 None(失败)。

    2026-08-19 迁移：同步体系改 mcblend（armature + BONE parent + 不翻 X），
    序列化走 serialize_mc（读 jsonimport 存的原始 BB 值）。动画阶段 3
    （2026-08-23）：pose bone 通道 → keyframe delta，懒算靠 _anim_dirty +
    绑定结构指纹（见 serialize_mc._serialize_pose_animations）。
    """
    global _anim_dirty, _serialized_scene_id
    # 场景切换(blockblend_id 变化，重命名场景不触发)：新场景动画不同，动画
    # 指纹必须重算——懒算复用会拿到旧场景动画（2026-08-16）。
    sid = getattr(scene, "blockblend_id", None) or getattr(scene, "name", "")
    if sid != _serialized_scene_id:
        _anim_dirty = True
        _serialized_scene_id = sid
        # 场景切换：rest/size 缓存按内容/对象键，新场景全 miss 也没错，
        # 但旧场景条目残留占内存——随场景切换清空
        try:
            from .serialize_mc import clear_rest_cache, clear_size_cache
            clear_rest_cache()
            clear_size_cache()
        except Exception:
            pass
    try:
        from .serialize_mc import serialize_mc_scene
        # frame_set 采样会同步触发 frame_change_post；挂起避免把扫帧 pose
        # 打到 BB（与摆姿势闪动同源）。
        suspend()
        try:
            payload, ignored = serialize_mc_scene(
                scene, scale=_scale(),
                anim_dirty=_anim_dirty, return_ignored=True)
        finally:
            resume()
    except Exception as e:
        scene.blockblend_last_error = f"序列化失败: {e}"
        print(f"[blockblend] 序列化失败: {e}\n{traceback.format_exc()}")
        return None
    _anim_dirty = False
    if _last_pose_fp:
        _reset_live_pose(scene, send_clear=False, handoff=True)
    global _last_kf_sig, _last_vis_sig, _last_obj_set_sig
    _last_kf_sig = _keyframe_sig(scene)
    try:
        _last_vis_sig = _visibility_sig(scene)
    except Exception:
        pass
    obj_sig = _scene_obj_set_sig(scene)
    if obj_sig:
        _last_obj_set_sig = obj_sig
    scene.blockblend_anim_warning = (
        f"{ignored} 个 mesh 动画未同步(Bedrock cube 不能动画)"
        if ignored else "")
    return payload


def _timer_callback():
    """在主线程被 timers 调用。返回 None 取消 timer；返回数字表示下次间隔。"""
    global _timer, _dirty, _last_dirty_at
    scene = bpy.context.scene
    if scene is None:
        _timer = None
        return None
    if not scene.blockblend_enabled:
        _dirty = False
        _last_dirty_at = 0.0
        _timer = None
        return None
    if _suspend_depth:
        # 挂起中：本次防抖到期直接作废（不保留 _dirty 队列——导入完成后的
        # ack_fingerprint(force=True) 会以 BB 内容覆盖基线，无需补发）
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
    if _active_modal_edit():
        # 模态编辑(拖拽)进行中仍有一个遗留/新防抖到期：不推中间态，短周期
        # 续跑，等算子结束(confirm/cancel 移除 handler)后由门控补发终态。
        # 防拖拽开始前刚有的单次变更在拖拽中被推出去。
        return _GATE_POLL_INTERVAL
    delay = max(0.001, _debounce_ms() / 1000.0)
    if _last_dirty_at > 0.0:
        remaining = delay - (time.monotonic() - _last_dirty_at)
        if remaining > 0.001:
            return remaining
    _dirty = False
    _last_dirty_at = 0.0
    payload = _serialize(scene)
    if payload is None:
        # 序列化失败（异常）：本次编辑的 depsgraph 事件已消费，不会再次
        # 触发——保留 _dirty 并走退避重试，恢复后自动补发，不永久丢编辑。
        _dirty = True
        _timer = None
        _schedule_retry()
        return None
    # 方向感知：内容与最后确认（BB 推来并 apply 后）一致 = 回声 → 不推
    fp = payload_fingerprint(payload)
    if fp == _last_acked_fp:
        if _pose_handoff_pending:
            _reset_live_pose(scene, send_clear=True, capture=True)
        # 同 fp 反复触发（空场景 depsgraph 事件循环）只记一次日志，不刷屏
        global _last_echo_fp
        if fp != _last_echo_fp:
            _last_echo_fp = fp
            debuglog.log(f"[BL→BB] 回声/幂等，跳过推送 fp={fp[:8]}")
        _timer = None
        return None
    # BL→BB 增量同步（2026-08-07，与 BB→BL sentFps 对称）：
    # 只发指纹变化的对象 + deleted，大场景每次编辑不再全量序列化+全量 POST。
    # 首推（_sent_fps 为空）→ 全量（不带 deleted，接收端差集删除）。
    # 场景切换（scene_id 变）：旧场景指纹表不能当 diff 基线（旧对象全部进
    # deleted 被误删）→ 强制全量首推并更新归属 scene_id。
    scene_id = payload.get("scene_id")
    global _sent_fps, _sent_fps_scene_id
    if scene_id != _sent_fps_scene_id:
        _sent_fps = None
        _sent_fps_scene_id = scene_id
    inc_payload, next_fps = to_incremental(payload, _sent_fps)
    # 2026-09-06 起不再自动 prune_orphan_actions：动作库是显式管理的动画集合
    # （面板新建/复制/删除），非当前的动画轨道没有对象 animation_data.action
    # 引用 = "孤儿"，若每次推送前自动清理会把用户建的其它空轨道整条删掉
    # （用户实测：给一条插帧，其余轨道全被删）。轨道删除只走面板显式删除。
    port = _port()
    # outgoing_fp 传全量指纹（ack 基线语义，回声检测用）；inc_payload 是传输内容
    send_options = {}
    arm = _active_managed_arm(scene) if inc_payload.get("animations") else None
    if arm is not None:
        from .animlib import active_id
        aid = active_id(arm)
        if (aid and f"a:{aid}" not in (_sent_fps or {})
                and any(animation["id"] == aid for animation in inc_payload["animations"])):
            send_options["post_anim_active"] = aid
    if not _start_send(inc_payload, port, next_fps=next_fps, outgoing_fp=fp, **send_options):
        # 竞争窗口（_sending 刚置 True）：本次序列化结果不发送。
        # 保留 _dirty 让 _update_ui 完成后补发——在途 payload 不含本次变更，
        # 直接丢弃会永久丢失这些编辑。
        _dirty = True
        _timer = None
        return None
    is_inc = "deleted" in inc_payload
    debuglog.log(f"[BL→BB] 推送 scene={payload.get('scene_id')} "
                 f"bones={len(inc_payload.get('bones') or [])} "
                 f"cubes={len(inc_payload.get('cubes') or [])} "
                 f"animations={len(inc_payload.get('animations') or [])} "
                 f"deleted={len(inc_payload.get('deleted') or [])} "
                 f"{'增量' if is_inc else '全量'} fp={fp[:8]}")
    if is_inc:
        for b in inc_payload.get("bones") or []:
            debuglog.log(f"[BL→BB] bone {b.get('name')}({b.get('id')}) "
                         f"pivot={debuglog.fmt(b.get('pivot') or ())} "
                         f"rot={debuglog.fmt(b.get('rotation') or ())}")
        for c in inc_payload.get("cubes") or []:
            debuglog.log(f"[BL→BB] cube {c.get('name')}({c.get('id')}) "
                         f"origin={debuglog.fmt(c.get('origin') or ())} "
                         f"size={debuglog.fmt(c.get('size') or ())} "
                         f"pivot={debuglog.fmt(c.get('pivot') or ())}")

    # 短周期再跑一次，把期间产生的新变更吃掉
    return delay


def _start_send(payload, port, next_fps=None, outgoing_fp=None,
                manual: bool = False, force_rebind: bool = False,
                post_anim_active: str | None = None) -> bool:
    """起一个发送线程；已有在途发送时返回 False。"""
    global _sending, _outgoing_fp, _pending_next_fps, _pending_next_fps_scene_id
    global _send_id, _active_send_id, _last_pending_count, _send_result_timer, _pose_handoff_pending
    if _sending:
        return False
    _sending = True
    _pose_handoff_pending = False
    _outgoing_fp = outgoing_fp if outgoing_fp is not None else payload_fingerprint(payload)
    _pending_next_fps = next_fps
    _pending_next_fps_scene_id = payload.get("scene_id")
    _last_pending_count = _count_payload_changes(payload)
    scene = getattr(getattr(bpy, "context", None), "scene", None)
    binding_meta = _binding_fields(
        scene, full=("deleted" not in payload),
        force_rebind=force_rebind, outgoing_fp=_outgoing_fp,
    )
    # 代际递增：stop/unregister 后旧线程的 _update_ui 与本代际不符 → 作废
    _send_id += 1
    _active_send_id = _send_id
    results = queue.SimpleQueue()

    def consume_result():
        global _send_result_timer
        try:
            apply_result = results.get_nowait()
        except queue.Empty:
            return _LIVE_INTERVAL
        _send_result_timer = None
        return apply_result()

    _send_result_timer = _register_timer(consume_result, first_interval=0)
    threading.Thread(
        target=_send, daemon=True,
        args=(payload, port, _active_send_id, _outgoing_fp,
              _pending_next_fps, _pending_next_fps_scene_id, _apply_epoch,
              manual, force_rebind, post_anim_active, binding_meta, results),
    ).start()
    return True


def _send(payload, port, send_id, outgoing_fp, next_fps, scene_id, apply_epoch,
          manual: bool = False, force_rebind: bool = False,
          post_anim_active: str | None = None,
          binding_meta: Dict | None = None, results=None):
    # shared 实例：跨发送复用 keep-alive 连接（实例内锁串行化）
    client = SyncClient.shared(port)
    wire_payload = {**payload, **binding_meta} if binding_meta else payload
    try:
        if isinstance(client, SyncClient):
            ack = client.post_sync_detailed(wire_payload)
        else:
            ok, error, warnings = client.post_sync(wire_payload)
            ack = {
                "ok": ok, "status": 200 if ok else 0,
                "code": "" if ok else "network",
                "error": error, "warnings": warnings,
            }
    except Exception as exc:
        ack = {
            "ok": False, "status": 0, "code": "network",
            "error": str(exc), "warnings": [],
        }

    ok = bool(ack.get("ok"))
    error = str(ack.get("error") or "")
    warnings = list(ack.get("warnings") or [])
    status = int(ack.get("status") or 0)
    code = str(ack.get("code") or "")

    def _update_ui():
        global _retry_attempt, _retry_timer, _sending, _timer, _sent_fps, _sent_fps_scene_id
        global _retry_manual, _retry_full, _retry_force_rebind
        global _inflight_request_id, _inflight_request_fp, _last_pending_count
        if send_id != _active_send_id:
            return None
        if apply_epoch != _apply_epoch:
            _sending = False
            if _dirty and _timer is None:
                _timer = _register_timer(_timer_callback, first_interval=0)
            return None
        s = bpy.context.scene
        if s is None or (not s.blockblend_enabled and not manual):
            _sending = False
            return None
        _sending = False
        # 在途期间产生了新变更（_dirty 被 _timer_callback 保留）：立即补发，
        # 不等可能残留的 80ms 尾周期 timer。
        if _dirty:
            if _timer is not None:
                try:
                    bpy.app.timers.unregister(_timer)
                except (ValueError, RuntimeError):
                    pass
                _timer = None
            _timer = _register_timer(_timer_callback, first_interval=0)
        if ok:
            _retry_manual = _retry_full = _retry_force_rebind = False
            _inflight_request_id = None
            _inflight_request_fp = None
            _last_pending_count = 0
            s.blockblend_status = "已连接"
            s.blockblend_last_sync = datetime.now().strftime("%H:%M:%S")
            s.blockblend_last_error = ""
            bind_project_from_payload(s, ack)
            debuglog.log(f"[BL→BB] 推送成功 fp={outgoing_fp[:8] if outgoing_fp else '?'}"
                         + (" (去重ACK)" if ack.get("duplicate") else ""))
            global _last_acked_fp
            _last_acked_fp = outgoing_fp
            if next_fps is not None:
                _sent_fps = next_fps
                _sent_fps_scene_id = scene_id
            if warnings:
                base = s.blockblend_anim_warning
                extra = "；".join(str(w) for w in warnings)[:200]
                s.blockblend_anim_warning = f"{base}；{extra}" if base else extra
            _retry_attempt = 0
            if _retry_timer is not None:
                try:
                    bpy.app.timers.unregister(_retry_timer)
                except ValueError:
                    pass
            _retry_timer = None
            if post_anim_active:
                _send_anim_active(post_anim_active)
        elif status == 409 or code in ("project_mismatch", "revision_stale"):
            # 工程不匹配或版本过期：停止盲目重试风暴，由面板提供重拉/强制重绑入口
            _retry_manual = _retry_full = _retry_force_rebind = False
            _retry_attempt = 0
            if _retry_timer is not None:
                try:
                    bpy.app.timers.unregister(_retry_timer)
                except ValueError:
                    pass
                _retry_timer = None
            _inflight_request_id = None
            _inflight_request_fp = None
            conflict = code if code in ("project_mismatch", "revision_stale") else "project_mismatch"
            s.blockblend_status = "工程不匹配" if conflict == "project_mismatch" else "版本冲突"
            s.blockblend_last_error = error
            try:
                s.blockblend_conflict_code = conflict
                detail_parts = []
                if ack.get("project_name"):
                    detail_parts.append(str(ack["project_name"]))
                elif ack.get("project_id"):
                    detail_parts.append(str(ack["project_id"])[:12])
                if isinstance(ack.get("revision"), int):
                    detail_parts.append(f"r{ack['revision']}")
                s.blockblend_conflict_detail = " ".join(detail_parts)
            except Exception:
                pass
            print(f"[blockblend] 同步冲突 ({conflict}): {error}")
        elif status == 400 or code == "bad_request":
            # 协议/数据错误：停止无意义循环重试，直接暴露错误
            _retry_manual = _retry_full = _retry_force_rebind = False
            _retry_attempt = 0
            if _retry_timer is not None:
                try:
                    bpy.app.timers.unregister(_retry_timer)
                except ValueError:
                    pass
                _retry_timer = None
            _inflight_request_id = None
            _inflight_request_fp = None
            s.blockblend_status = "同步错误"
            s.blockblend_last_error = error
            try:
                s.blockblend_conflict_code = "bad_request"
                s.blockblend_conflict_detail = ""
            except Exception:
                pass
            print(f"[blockblend] 推送被拒 (400): {error}")
        else:
            _retry_manual = manual
            _retry_full = "deleted" not in payload
            _retry_force_rebind = force_rebind
            s.blockblend_status = "未连接"
            s.blockblend_last_error = error
            try:
                if hasattr(s, "blockblend_conflict_code"):
                    s.blockblend_conflict_code = ""
            except Exception:
                pass
            print(f"[blockblend] 推送失败: {error}")
            _schedule_retry()
        return None

    if results is not None:
        results.put(_update_ui)
    elif threading.current_thread() is threading.main_thread():
        _register_timer(_update_ui, first_interval=0)


def _schedule_retry():
    """按指数退避调度一次重试；已有排队的重试则不重复排。"""
    global _retry_attempt, _retry_timer
    if _retry_timer is not None:
        return
    delay = next_retry_delay(_retry_attempt)
    _retry_attempt += 1
    _retry_timer = _register_timer(_retry_callback, first_interval=delay)


def _retry_callback():
    """重试 timer 回调（主线程）。重新序列化+发送；全量快照幂等，与防抖并发无害。"""
    global _retry_timer
    _retry_timer = None
    if _suspend_depth:
        # 挂起中（「同步到 Blender」/导入分块）：不得推送 BB——重试会重序列化
        # 当前（半成品）场景推过去（2026-08-23 修，与 _timer_callback/pose/
        # 模式/可见性轮询同门）。改排下一次退避重试，恢复后补发；若导入成功
        # 的 force ack 已覆盖基线，补发被回声/幂等判定吞掉，不会白推。
        _schedule_retry()
        return None
    scene = bpy.context.scene
    if scene is None:
        return None
    if not scene.blockblend_enabled and not _retry_manual:
        global _retry_attempt
        _retry_attempt = 0
        return None
    if _active_modal_edit():
        _schedule_retry()
        return None
    payload = _serialize(scene)
    if payload is None:
        # 序列化失败：继续退避重试（同网络失败路径；恢复后自动补发）
        _schedule_retry()
        return None
    # 增量发送（与防抖路径一致）：重发全部未确认变化（_sent_fps 未前移）。
    # 场景切换（scene_id 变）同样要重置基线：重试可能发生在用户切换场景
    # 之后，旧场景指纹表会让新场景对象全进 deleted 被误删（与
    # _timer_callback 同逻辑，2026-08-07 修）。
    scene_id = payload.get("scene_id")
    global _sent_fps, _sent_fps_scene_id
    if scene_id != _sent_fps_scene_id:
        _sent_fps = None
        _sent_fps_scene_id = scene_id
    inc_payload, next_fps = to_incremental(payload, None if _retry_full else _sent_fps)
    fp = payload_fingerprint(payload)
    if fp == _last_acked_fp and not (_retry_manual or _retry_full):
        return None
    port = _port()
    send_kw = dict(next_fps=next_fps, outgoing_fp=fp, manual=_retry_manual)
    if _retry_force_rebind:
        send_kw["force_rebind"] = True
    if not _start_send(inc_payload, port, **send_kw):
        # 有在途发送：放弃本次重试。在途发送失败时 _update_ui 会重新
        # 排重试，成功则无需重试
        return None
    return None


def _stop_live():
    from . import events
    global _pose_baseline, _last_timeline_sent, _last_timeline_at
    global _last_selection_sent, _last_pose_fp, _last_pose_modal, _timeline_echo_until
    global _pose_timer, _pose_dirty, _pose_handoff_pending, _last_camera_sent, _camera_echo_until
    _last_camera_sent = None
    _camera_echo_until = 0.0
    events.stop()
    _stop_pose_worker()
    if _pose_timer is not None:
        try:
            bpy.app.timers.unregister(_pose_timer)
        except (ValueError, RuntimeError):
            pass
        _pose_timer = None
    _pose_dirty = False
    _pose_handoff_pending = False
    _pose_baseline = _last_pose_fp = _last_pose_modal = None
    _last_timeline_sent = _last_selection_sent = None
    _last_timeline_at = float("-inf")
    _timeline_echo_until = 0.0


def _cancel_send_result():
    global _send_result_timer
    if _send_result_timer is not None:
        try:
            bpy.app.timers.unregister(_send_result_timer)
        except (ValueError, RuntimeError):
            pass
        _send_result_timer = None


def stop():
    """停止同步：取消排队中的防抖/重试 timer，重置状态显示为「已停止」。

    由「停止」按钮调用。飞行中的发送线程不会回写状态（_update_ui 有
    enabled 守卫）；depsgraph 监听保持挂载，但 enabled=False 时直接短路。
    """
    global _timer, _dirty, _last_dirty_at, _retry_timer, _retry_attempt, _sending, _active_send_id
    global _explicit_timer, _explicit_request, _retry_manual, _retry_full, _retry_force_rebind
    global _inflight_request_id, _inflight_request_fp, _last_pending_count
    if _explicit_timer is not None:
        try:
            bpy.app.timers.unregister(_explicit_timer)
        except (ValueError, RuntimeError):
            pass
    _explicit_timer = None
    _explicit_request = None
    _retry_manual = _retry_full = _retry_force_rebind = False
    _inflight_request_id = None
    _inflight_request_fp = None
    _last_pending_count = 0
    _last_dirty_at = 0.0
    # stop 后动画可能变：重开时强制全算（懒算缓存不可信）
    global _anim_dirty, _last_kf_sig
    global _pose_timer, _pose_dirty, _last_pose_fp, _pose_handoff_pending, _last_echo_fp
    global _gate_timer, _pending_edit
    _anim_dirty = True
    _last_kf_sig = None
    _pose_dirty = False
    _pending_edit = False
    _last_pose_fp = None
    _pose_handoff_pending = False
    _last_echo_fp = None
    _stop_live()
    _cancel_send_result()
    try:
        from .serialize_mc import (reset_pose_tracking,
                                   clear_rest_cache, clear_size_cache)
        reset_pose_tracking()
        clear_rest_cache()
        clear_size_cache()
    except Exception:
        pass
    # 代际作废：在途线程的 _update_ui 与本代际不符 → 直接丢弃，不碰
    # _sending/基线。否则 stop→start 快速切换时旧线程结果污染新发送状态。
    _active_send_id += 1
    for t in (_timer, _retry_timer, _pose_timer, _gate_timer):
        if t is not None:
            try:
                bpy.app.timers.unregister(t)
            except ValueError:
                pass
    _timer = None
    _retry_timer = None
    _pose_timer = None
    _gate_timer = None
    _dirty = False
    _sending = False
    _retry_attempt = 0
    scene = bpy.context.scene
    if scene is not None:
        scene.blockblend_status = "已停止"


def _flush_explicit_sync():
    global _explicit_timer, _explicit_request
    if _suspend_depth or _sending or _active_modal_edit():
        return _GATE_POLL_INTERVAL
    request = _explicit_request
    _explicit_timer = None
    _explicit_request = None
    if request is not None:
        manual, full, force_rebind, post_anim_active = request
        sync_now(manual=manual, full=full, force_rebind=force_rebind,
                 post_anim_active=post_anim_active)
    return None


def sync_now(manual: bool = False, full: bool = False,
             force_rebind: bool = False,
             post_anim_active: str | None = None):
    """立即推送一次快照。

    manual=False（「开启」）：全量几何+动画，增量基线重置。
    manual=True, full=True（「推送到 Blockbench」）：完整数据对齐，关闭自动同步也能用。
    manual=True, full=False（动画操作）：相对当前基线增量，动画整包带上；无基线则全量。
    force_rebind=True：显式忽略工程/revision 冲突并绑定到 Blockbench 当前工程。
    post_anim_active：推送成功 ACK 后再发 /anim-active，避免新建动画竞态。
    所有显式请求在已有发送/模态编辑结束后执行，避免漏操作或发送中间态。
    """
    global _anim_dirty, _explicit_request, _explicit_timer
    if _suspend_depth:
        return
    if _sending or _active_modal_edit():
        old = _explicit_request or (False, False, False, None)
        _explicit_request = (
            manual or old[0],
            full or old[1] or not manual,
            force_rebind or old[2],
            post_anim_active or old[3],
        )
        if _explicit_timer is None:
            _explicit_timer = _register_timer(_flush_explicit_sync,
                                             first_interval=_GATE_POLL_INTERVAL)
        return
    scene = bpy.context.scene
    if scene is None:
        return
    if manual:
        _anim_dirty = True
    payload = _serialize(scene)
    if payload is None:
        return
    port = _port()
    extra_kw = {}
    if force_rebind:
        extra_kw["force_rebind"] = True
    if post_anim_active:
        extra_kw["post_anim_active"] = post_anim_active
    if manual and not full:
        scene_id = payload.get("scene_id")
        prev = _sent_fps if scene_id == _sent_fps_scene_id else None
        inc, next_fps = to_incremental(payload, prev)
        inc["animations"] = list(payload.get("animations") or [])
        _start_send(inc, port, next_fps=next_fps,
                    outgoing_fp=payload_fingerprint(payload), manual=True,
                    **extra_kw)
        return
    _, next_fps = to_incremental(payload, None)
    _start_send(payload, port, next_fps=next_fps, manual=manual, **extra_kw)


_HANDLER_ATTR = "_blockblend_depsgraph_handler"


def _on_undo_post(scene=None, *_args):
    """Undo/redo restore data; they are not notifications for new undo steps."""
    global _anim_dirty
    current = scene if scene is not None else bpy.context.scene
    if _suspend_depth or current is None or not current.blockblend_enabled:
        return
    from .serialize_mc import clear_rest_cache, clear_size_cache
    from .serializer import clear_uv_cache
    clear_rest_cache()
    clear_size_cache()
    clear_uv_cache()
    _anim_dirty = True
    _request_sync()


def _on_load_post(*_args):
    """A .blend load clears ordinary handlers/timers; rebuild them with fresh state."""
    global _sent_fps, _sent_fps_scene_id, _last_acked_fp, _suspend_depth
    global _last_kf_sig, _last_vis_sig, _last_obj_set_sig
    global _last_length_sig, _last_frame_range, _last_active_action_binding
    global _inflight_request_id, _inflight_request_fp, _last_pending_count
    unregister()
    stop()
    _sent_fps = None
    _sent_fps_scene_id = None
    _last_acked_fp = None
    _suspend_depth = 0
    _last_kf_sig = None
    _last_vis_sig = ()
    _last_obj_set_sig = ()
    _last_length_sig = None
    _last_frame_range = None
    _last_active_action_binding = None
    _inflight_request_id = None
    _inflight_request_fp = None
    _last_pending_count = 0
    scene = bpy.context.scene
    if scene is not None:
        scene.blockblend_enabled = False
        # Older workspace projects stored only a per-action duration.
        # Adopt the displayed range without replacing any unsaved edit.
        if not scene.get('blockblend_range_owner'):
            from . import animlib
            arm = getattr(scene, 'blockblend_active_armature', None)
            action = animlib.current_action(arm)
            if action is not None and ('blockblend_length' in action or action.get('blockblend_timeline')):
                scene['blockblend_range_owner'] = animlib.active_id(arm)
                animlib.sync_active_range(scene, arm)
        scene.blockblend_status = "文件已切换，请开启同步"
        for attr in ("blockblend_last_error", "blockblend_anim_warning",
                     "blockblend_conflict_code", "blockblend_conflict_detail"):
            try:
                if hasattr(scene, attr):
                    setattr(scene, attr, "")
            except Exception:
                pass
    register()


def register():
    # File loading removes ordinary callbacks. One persistent lifecycle callback
    # rebuilds the watcher and pauses delivery until the new file is explicitly enabled.
    for h in list(bpy.app.handlers.load_post):
        if getattr(h, '__name__', '') == '_on_load_post':
            bpy.app.handlers.load_post.remove(h)
    bpy.app.handlers.persistent(_on_load_post)
    bpy.app.handlers.load_post.append(_on_load_post)
    # 防重复注册
    existing = [h for h in bpy.app.handlers.depsgraph_update_post
                if getattr(h, "__name__", "") == "_on_depsgraph_update"]
    for h in existing:
        try:
            bpy.app.handlers.depsgraph_update_post.remove(h)
        except ValueError:
            pass
    bpy.app.handlers.depsgraph_update_post.append(_on_depsgraph_update)
    # frame_change_post follows the playhead independently of pose edits.
    existing_fc = [h for h in bpy.app.handlers.frame_change_post
                   if getattr(h, "__name__", "") == "_on_frame_change"]
    for h in existing_fc:
        try:
            bpy.app.handlers.frame_change_post.remove(h)
        except ValueError:
            pass
    bpy.app.handlers.frame_change_post.append(_on_frame_change)
    # undo/redo 只通知撤销/重做后的数据恢复；新编辑的 confirm 由 modal 门控收尾。
    for _handlers in (bpy.app.handlers.undo_post, bpy.app.handlers.redo_post):
        for h in [h for h in _handlers
                  if getattr(h, "__name__", "") == "_on_undo_post"]:
            try:
                _handlers.remove(h)
            except ValueError:
                pass
        _handlers.append(_on_undo_post)
    _start_vis_poll()
    _start_mode_poll()
    _start_frame_poll()
    update_live_subscription(getattr(bpy.context, "scene", None))


def unregister():
    _stop_live()
    _cancel_send_result()
    for h in list(bpy.app.handlers.load_post):
        if getattr(h, '__name__', '') == '_on_load_post':
            bpy.app.handlers.load_post.remove(h)
    handlers = [h for h in bpy.app.handlers.depsgraph_update_post
                if getattr(h, "__name__", "") == "_on_depsgraph_update"]
    for h in handlers:
        try:
            bpy.app.handlers.depsgraph_update_post.remove(h)
        except ValueError:
            pass
    fc_handlers = [h for h in bpy.app.handlers.frame_change_post
                   if getattr(h, "__name__", "") == "_on_frame_change"]
    for h in fc_handlers:
        try:
            bpy.app.handlers.frame_change_post.remove(h)
        except ValueError:
            pass
    for _handlers in (bpy.app.handlers.undo_post, bpy.app.handlers.redo_post):
        for h in [h for h in _handlers
                  if getattr(h, "__name__", "") == "_on_undo_post"]:
            try:
                _handlers.remove(h)
            except ValueError:
                pass
    global _timer, _retry_timer, _sending, _active_send_id, _vis_timer, _last_vis_sig
    global _mode_timer, _last_mode, _last_preview_binding
    global _pose_timer, _pose_dirty, _last_pose_fp, _pose_handoff_pending, _last_echo_fp
    global _gate_timer, _pending_edit
    global _frame_poll_timer
    global _anim_dirty, _serialized_scene_id
    _anim_dirty = True
    _serialized_scene_id = None
    _last_pose_fp = None
    _pose_handoff_pending = False
    _last_echo_fp = None
    _pending_edit = False
    try:
        from .serialize_mc import (reset_pose_tracking,
                                   clear_rest_cache, clear_size_cache)
        reset_pose_tracking()
        clear_rest_cache()
        clear_size_cache()
    except Exception:
        pass
    _active_send_id += 1
    for t in (_timer, _retry_timer):
        if t is not None:
            try:
                bpy.app.timers.unregister(t)
            except ValueError:
                pass
    global _explicit_timer, _explicit_request, _last_dirty_at
    global _last_obj_set_sig, _last_active_action_binding
    global _inflight_request_id, _inflight_request_fp, _last_pending_count, _retry_force_rebind
    for t in (_vis_timer, _mode_timer, _pose_timer, _frame_poll_timer, _gate_timer, _explicit_timer):
        if t is not None:
            try:
                bpy.app.timers.unregister(t)
            except ValueError:
                pass
    _explicit_timer = None
    _explicit_request = None
    _last_dirty_at = 0.0
    _last_obj_set_sig = ()
    _last_active_action_binding = None
    _inflight_request_id = None
    _inflight_request_fp = None
    _last_pending_count = 0
    _retry_force_rebind = False
    _vis_timer = None
    _last_vis_sig = ()
    _mode_timer = None
    _last_mode = None
    _last_preview_binding = None
    _pose_timer = None
    _pose_dirty = False
    _gate_timer = None
    _frame_poll_timer = None
    _timer = None
    _retry_timer = None
    _sending = False
