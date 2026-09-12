"""监听 depsgraph 变更，防抖后触发序列化+发送。

序列化在主线程（bpy 数据线程不安全），发送在子线程（避免阻塞 UI）。
发送失败后按指数退避（1s→2s→4s→8s→10s 封顶）自动重试，成功后清零；
错误详情写入 scene.blockblend_last_error，供面板展示。
"""
import bpy
import threading
import time
import traceback
from datetime import datetime
from typing import Dict
from .serializer import to_incremental, _cube_visible
from .client import SyncClient, next_retry_delay
from .coord import payload_fingerprint
from . import debuglog

_timer = None
_dirty = False
# 拉取后抑制首次 sync_now（2026-08-18）：PullOperator 置 enabled 前设 True，
# props 回调跳过全量推——拉取刚应用 BB 内容，立即推回会覆盖 BB 导致错位。
_suppress_next_sync = False
_retry_attempt = 0
_retry_timer = None
_retry_manual = False
_retry_full = False
_explicit_timer = None
_explicit_request = None
# 是否有发送线程在途（主线程读写；子线程不碰）。全量快照幂等，
# 在途时跳过新发送不会丢数据：期间变更置 _dirty 后由 depsgraph 重新注册 timer 补发
_sending = False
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
# （fire-and-forget：控制消息可丢失，下次变化重发）。enabled=False 空转。
_MODE_POLL_INTERVAL = 0.25
_mode_timer = None
_last_mode: str | None = None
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


def _prefs():
    """当前 addon 的偏好设置；未注册/不可用时返回 None。"""
    addon = bpy.context.preferences.addons.get(__package__)
    return addon.preferences if addon is not None else None


def _debounce_ms():
    prefs = _prefs()
    return prefs.blockblend_debounce_ms if prefs is not None else 500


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

    双向同步 v2（2026-08-04）：去掉分域方向锁，几何/动画变更一律放行；
    触发粒度由防抖静默窗口（默认 500ms）控制。
    """
    try:
        for upd in depsgraph.updates:
            obj = upd.id
            if isinstance(obj, bpy.types.Action):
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


def _mark_dirty():
    """置脏并调度防抖 timer。depsgraph 更新与可见性轮询共用的触发入口。"""
    global _dirty, _timer
    _dirty = True
    if _timer is None:
        delay = max(0.001, _debounce_ms() / 1000.0)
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
# 纯视角导航类 modal（不改同步数据）不该把一次变更拖到导航结束才同步。
# 它们不产生相关 depsgraph 变更，正常本不会触发门控；列出以防脚本/视图事件
# 撞上长时间行走/飞行导航时挂起。变换的 Alt 导航仍包在 TRANSFORM_OT_* 里，
# 不受此影响（那个该门控）。
_IGNORED_MODAL_PREFIXES = (
    "VIEW3D_OT_move", "VIEW3D_OT_rotate", "VIEW3D_OT_zoom",
    "VIEW3D_OT_dolly", "VIEW3D_OT_walk", "VIEW3D_OT_fly",
    "VIEW3D_OT_navigate", "VIEW3D_OT_orbit",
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
    都会移除 modal handler）→ 补发一次终态并停止。cancel 内容已恢复，回声
    判定吞掉。
    """
    global _gate_timer, _pending_edit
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
        _mark_dirty()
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
_POSE_DEBOUNCE_MS = 50
_pose_timer = None
_pose_dirty = False
# 帧变化同步（2026-08-24）：拖时间轴/播放（frame_set 不触发 depsgraph）→
# frame_change_post 节流同步当前帧姿态。节流而非防抖：播放中每帧触发，
# 防抖会等播放结束才发（播放中不跟随）。50ms 与 _POSE_DEBOUNCE_MS 一致。
_FRAME_POSE_MIN_INTERVAL = 0.05
_last_frame_pose_time = 0.0
# 上次发送的 pose 预览内容指纹（2026-08-23 空场景刷屏修复）：静止/无内容时
# depsgraph ARMATURE 事件持续触发，序列化结果每次相同——内容指纹不变就不
# 重发（与主同步 _last_acked_fp 回声判定同构）。stop/unregister 时清零。
_last_pose_fp: str | None = None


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
    """pose 变化 → 重置 50ms 防抖（操作完成粒度，同几何）。"""
    global _pose_timer, _pose_dirty
    _pose_dirty = True
    if _pose_timer is not None:
        try:
            bpy.app.timers.unregister(_pose_timer)
        except ValueError:
            pass
    _pose_timer = _register_timer(
        _on_pose_timer, first_interval=_POSE_DEBOUNCE_MS / 1000.0)


# pose 发送改为常驻 worker + 最新值合并（2026-08-23 BL 稳定性）：
# 原实现每次发送 spawn 一个 daemon 线程——高频操作（连续拖骨）下线程堆积，
# BB 响应慢时（POST 超时 3s）线程数无界增长。现在单一 daemon worker：主
# 线程只入队最新 pose（在途时覆盖 pending，状态流丢中间帧语义正确），
# worker 串行发送。stop/unregister 停 worker、清 pending。
_pose_cond = threading.Condition()
_pose_pending: dict | None = None
_pose_stop = False
_pose_worker: threading.Thread | None = None


def _ensure_pose_worker() -> None:
    """确保 pose worker 存活（首次入队时懒启动；stop 后重启自动换新）。"""
    global _pose_worker, _pose_stop
    _pose_stop = False
    if _pose_worker is not None and _pose_worker.is_alive():
        return
    _pose_worker = threading.Thread(target=_pose_worker_loop, daemon=True)
    _pose_worker.start()


def _queue_pose(pose: dict) -> None:
    """入队最新 pose（主线程调用）；worker 在途时覆盖为最新（丢中间帧）。"""
    global _pose_pending
    with _pose_cond:
        _pose_pending = pose
        _pose_cond.notify()


def _pose_worker_once() -> bool:
    """取一个待发 pose 并发送（worker 循环单元；测试可同步驱动）。

    返回 False = worker 应退出（stop 信号且无待发）。发送在锁外执行；
    stop 期间已在途的一次发送不拦截（无害：BB 多收一帧预览）。
    """
    global _pose_pending
    with _pose_cond:
        while _pose_pending is None and not _pose_stop:
            _pose_cond.wait()
        if _pose_stop:
            return False
        pose = _pose_pending
        _pose_pending = None
    try:
        from .client import SyncClient
        ok, err = SyncClient.shared(_port()).post_pose(pose)
        if ok:
            debuglog.log(f"[BL→BB] pose 预览已发送 帧={pose.get('frame')} "
                         f"arm={pose.get('armature')} "
                         f"bones={len(pose.get('bones') or {})}"
                         + _pose_preview_sample(pose))
        else:
            debuglog.log(f"[BL→BB] pose 预览发送失败: {err}")
    except Exception as e:
        debuglog.log(f"[BL→BB] pose 预览异常: {e}")
    return True


def _pose_worker_loop() -> None:
    while True:
        if not _pose_worker_once():
            return


def _stop_pose_worker() -> None:
    """停 worker 并丢弃未发送的 pending（stop/unregister 时调用）。"""
    global _pose_stop, _pose_pending
    with _pose_cond:
        _pose_stop = True
        _pose_pending = None
        _pose_cond.notify()


def _on_pose_timer():
    """动画不同步实时位移：摆骨不 POST /pose。插帧走主同步 animations。"""
    global _pose_timer, _pose_dirty
    _pose_timer = None
    _pose_dirty = False
    return None


def _send_pose_preview(scene) -> None:
    """停用。实时位移会带动 bone 下 cube 错位；动画只同步 keyframe 数据。"""
    return None


def _on_frame_change(scene):
    """frame_change_post：不再发送 pose。

    播放/拖时间轴若仍 POST /pose，动画模式会在每一帧写入 keyframe，打乱
    BB 时间轴。摆骨只走 depsgraph → /pose。
    """
    return


# 帧轮询兜底（2026-08-24 用户需求补充）：frame_change_post 在部分 Blender
# 版本/操作（时间轴拖动 scrub）可能不触发 → 常驻轮询检测 frame_current，
# 帧稳定 _FRAME_SETTLE_MS 后触发一次当前帧姿态同步（拖动完成/跳帧）。
# 播放中每帧变化不触发（frame_change_post 已做播放节流跟随）；慢拖
#（每帧停留超阈值）渐进同步。与 frame_change 共用 _send_pose_preview
# 的内容指纹幂等，重复场景不重发。
_FRAME_POLL_INTERVAL = 0.1
_FRAME_SETTLE_MS = 0.2
_frame_poll_timer = None
_last_frame_seen: float | None = None
_last_frame_change_time = 0.0


def _start_frame_poll():
    """register 时启动帧轮询（防重复注册：先清旧的 timer 再注册新的）。

    基线初始化：首次轮询记录当前帧（不触发），只响应之后的帧变化。
    """
    global _frame_poll_timer, _last_frame_seen, _last_frame_change_time
    global _last_length_sig, _last_frame_range
    _last_length_sig = None
    _last_frame_range = None
    _last_frame_seen = None
    _last_frame_change_time = 0.0
    if _frame_poll_timer is not None:
        try:
            bpy.app.timers.unregister(_frame_poll_timer)
        except ValueError:
            pass
    _frame_poll_timer = _register_timer(
        _on_frame_poll, first_interval=_FRAME_POLL_INTERVAL)


_last_length_sig = None


def _on_frame_poll():
    """Watch animation duration metadata, never the playback cursor or pose."""
    global _last_length_sig, _anim_dirty
    scene = bpy.context.scene
    if scene is None or _suspend_depth or not scene.blockblend_enabled:
        return _FRAME_POLL_INTERVAL
    render = getattr(scene, 'render', None)
    actions = tuple((a.name, bool(getattr(a, 'use_frame_range', False)),
                     float(getattr(a, 'frame_start', 0)), float(getattr(a, 'frame_end', 0)))
                    for a in getattr(bpy.data, 'actions', ()))
    bindings = tuple((o.name, getattr(getattr(getattr(o, 'animation_data', None), 'action', None), 'name', None))
                     for o in getattr(scene, 'objects', ()) if getattr(o, 'type', None)=='ARMATURE')
    sig = (id(scene), getattr(render, 'fps', 24), getattr(render, 'fps_base', 1), actions, bindings)
    had_range = _last_frame_range is not None and _last_frame_range[0] == id(scene)
    changed = _frame_range_changed(scene) and had_range
    if (_last_length_sig is not None and _last_length_sig[0] == id(scene)
            and sig != _last_length_sig):
        changed = True
    _last_length_sig = sig
    if changed:
        _anim_dirty = True
        _request_sync()
    return _FRAME_POLL_INTERVAL


def _pose_preview_sample(pose: dict) -> str:
    """pose 预览内容采样（诊断 2026-08-23：排查子 bone 连带旋转）。

    只打 **delta 非 0** 的 bone（前 3 个）——用户操作哪个 bone 就显示哪个，
    全 0 时打前 1 个作为基线。阈值与 serialize_mc 的 float32 噪声阈值一致
    （静止 pose 的 ~1e-7 噪声不算变化，2026-08-23 空场景刷屏修复）。
    """
    from .serialize_mc import _POSE_DELTA_EPS
    bones = pose.get("bones") or {}
    changed = []
    for bid, b in bones.items():
        r = b.get("rotation") or [0.0, 0.0, 0.0]
        p = b.get("position") or [0.0, 0.0, 0.0]
        if any(abs(v) > _POSE_DELTA_EPS for v in r + p):
            changed.append((bid, b))
        if len(changed) >= 3:
            break
    sample = changed or list(bones.items())[:1]
    parts = [f"{bid} r={b.get('rotation')} p={b.get('position')}"
             for bid, b in sample]
    return " | " + " ; ".join(parts) + f" | 变化{len(changed)}/共{len(bones)}"


def _on_depsgraph_update(scene, depsgraph):
    global _anim_dirty, _last_kf_sig
    if _suspend_depth:
        return
    if not scene.blockblend_enabled:
        return
    # MESH 数据块更新（UV 编辑 / apply 重建 mesh / 材质槽变化）→ UV 提取
    # 缓存失效。拖拽 bone（EMPTY 事件）不改 mesh 数据 → 缓存保留，序列化
    # 省掉 937 cube 的 UV 重提取（2026-08-18 性能优化）。
    try:
        has_mesh_update = any(
            isinstance(upd.id, bpy.types.Mesh) for upd in depsgraph.updates)
    except Exception:
        has_mesh_update = False
    if has_mesh_update:
        from .serializer import clear_uv_cache
        from .serialize_mc import clear_size_cache
        clear_uv_cache()
        clear_size_cache()
    # 播放范围变化(动画 length 跟随)或几何/动画变更 → 触发
    if _frame_range_changed(scene):
        # 播放范围决定动画 length 与 keyframe time 偏移：必须重算动画
        _anim_dirty = True
        _request_sync()
        return
    if _is_pose_event(depsgraph):
        sig = _keyframe_sig(scene)
        if sig != _last_kf_sig:
            _last_kf_sig = sig
            _anim_dirty = True
            _request_sync()
        return
    if not _has_relevant_change(depsgraph):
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
    bone(EMPTY) 协议不输出 visibility，不进快照。
    """
    out = []
    for obj in scene.objects:
        if getattr(obj, "type", None) != 'MESH':
            continue
        cid = getattr(obj, "blockblend_id", None) or obj.name
        out.append((cid, _cube_visible(obj)))
    return tuple(sorted(out))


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
    sig = _visibility_sig(scene)
    if sig != _last_vis_sig:
        _last_vis_sig = sig
        _mark_dirty()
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


def _send_mode(mode: str) -> None:
    """BL→BB 模式切换（后台线程 fire-and-forget）。失败只记日志不重试。"""
    port = _port()
    def _do():
        try:
            from .client import SyncClient
            ok, err = SyncClient.shared(port).post_mode(mode)
            if not ok:
                debuglog.log(f"[BL→BB] 模式切换失败({mode}): {err}")
        except Exception as e:
            debuglog.log(f"[BL→BB] 模式切换异常: {e}")
    threading.Thread(target=_do, daemon=True).start()


def _send_anim_active(anim_id: str) -> None:
    """BL→BB 设当前动画（后台线程 fire-and-forget）。失败只记日志不重试。

    用户在 BL 激活某动画（面板设当前/新建/复制后）→ BB Animation.select()
    把它设成当前播放/编辑的动画。同 /mode 控制消息语义。
    """
    port = _port()
    def _do():
        try:
            from .client import SyncClient
            ok, err = SyncClient.shared(port).post_anim_active(anim_id)
            if not ok:
                debuglog.log(f"[BL→BB] 设当前动画失败({anim_id}): {err}")
        except Exception as e:
            debuglog.log(f"[BL→BB] 设当前动画异常: {e}")
    if _suspend_depth:
        return
    threading.Thread(target=_do, daemon=True).start()


def _on_mode_poll():
    """模式轮询回调（常驻 timer，register 启动 / unregister 停止）。

    enabled=False / 导入挂起时空转（不更新基线也不发送——停止后不应再把
    BB 的模式拽来拽去，导入期间模式切换是噪音）。

    模式跟随常开（2026-09-06）：Pose Mode → BB 动画模式、其它 → 编辑模式。
    """
    global _mode_timer, _last_mode
    scene = bpy.context.scene
    if scene is None:
        _mode_timer = None
        return None
    if not scene.blockblend_enabled:
        return _MODE_POLL_INTERVAL
    if _suspend_depth:
        return _MODE_POLL_INTERVAL
    mode = _current_bb_mode()
    if mode != _last_mode:
        _last_mode = mode
        _send_mode(mode)
    return _MODE_POLL_INTERVAL


def _start_mode_poll():
    """register 时启动模式轮询（防重复注册：先清旧的 timer 再注册新的）。

    基线初始化为当前模式：首次轮询不发送（对齐现状），只响应之后的切换。
    """
    global _mode_timer, _last_mode
    _last_mode = _current_bb_mode()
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
    global _last_kf_sig
    _last_kf_sig = _keyframe_sig(scene)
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
    if not scene.blockblend_enabled:
        _dirty = False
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
    _dirty = False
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
    if not _start_send(inc_payload, port, next_fps=next_fps, outgoing_fp=fp):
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
    return max(0.001, _debounce_ms() / 1000.0)


def _start_send(payload, port, next_fps=None, outgoing_fp=None,
                manual: bool = False) -> bool:
    """起一个发送线程；已有在途发送时返回 False。

    全量快照幂等，跳过不会丢数据：被跳过的变更已在 _dirty 里，
    depsgraph 事件会重新注册 timer 补发。避免快速编辑时多个全量
    快照并发 POST（独立连接不保序，旧快照后到会在 BB 端闪回）。

    _outgoing_fp 在这里统一设置（所有发送入口：防抖/重试/立即同步），
    在途时不覆盖——_update_ui 成功时用它前移 ack 基线，若入口漏设会
    把基线前移到旧值/None（回声推回或漏推，见 sync_now/_retry_callback）。

    next_fps：本次发送内容的 per-object 指纹表（增量基线）。成功时
    _update_ui 前移 _sent_fps；失败不更新 → 重发全部未确认变化。
    outgoing_fp：ack 基线指纹。增量发送时传全量指纹（回声检测语义），
    缺省回退 payload 指纹（全量发送场景一致）。

    manual=True（「推送到 Blockbench」手动按钮，2026-08-22）：同步开关
    （blockblend_enabled）未开启也执行；成功回调不因 enabled=False 丢弃
    结果（状态/ack/增量基线照常前移，失败照常退避重试并写错误——手动
    推送不能静默吞失败）。
    """
    global _sending, _outgoing_fp, _pending_next_fps, _pending_next_fps_scene_id, _send_id, _active_send_id
    if _sending:
        return False
    _sending = True
    _outgoing_fp = outgoing_fp if outgoing_fp is not None else payload_fingerprint(payload)
    _pending_next_fps = next_fps
    _pending_next_fps_scene_id = payload.get("scene_id")
    # 代际递增：stop/unregister 后旧线程的 _update_ui 与本代际不符 → 作废
    _send_id += 1
    _active_send_id = _send_id
    # 捕获 apply 代际：发送在途期间若发生 BB→BL apply（ack_fingerprint 递增
    # _apply_epoch），本线程的成功回调不得覆盖已推进的基线
    # （_update_ui 里 apply_epoch != _send_apply_epoch 分支，见 _send）。
    # 发送上下文必须显式传参：_send 读捕获值而非模块级（stop→start 快速切换
    # 时模块级已被新发送覆盖）。args 漏传会让线程直接 TypeError，_sending
    # 永久卡 True → 同步彻底静默（2026-08-13 回归修复）。
    threading.Thread(
        target=_send, daemon=True,
        args=(payload, port, _active_send_id, _outgoing_fp,
              _pending_next_fps, _pending_next_fps_scene_id, _apply_epoch,
              manual),
    ).start()
    return True


def _send(payload, port, send_id, outgoing_fp, next_fps, scene_id, apply_epoch,
          manual: bool = False):
    # shared 实例：跨发送复用 keep-alive 连接（实例内锁串行化）
    client = SyncClient.shared(port)
    try:
        ok, error, warnings = client.post_sync(payload)
    except Exception as exc:
        ok, error, warnings = False, str(exc), []

    def _update_ui():
        global _retry_attempt, _retry_timer, _sending, _timer, _sent_fps, _sent_fps_scene_id
        global _retry_manual, _retry_full
        # 代际作废：stop→start 快速切换后，旧发送线程的 _update_ui 仍在
        # timer 队列。若继续执行会把**新**发送的 _outgoing_fp/_pending_next_fps
        # 当作自己发送的结果前移基线（内容不匹配 → 回声检测错乱），且误清
        # 新发送的 _sending 标志（并发发送）。send_id 不匹配 = 已作废，丢弃。
        if send_id != _active_send_id:
            return None
        # apply 作废：发送在途期间发生了一次 BB→BL apply，ack_fingerprint
        # 已把基线推进到 apply 后状态。若继续用发送前快照覆盖，基线被回滚
        # → 下次序列化把对端刚推来并应用的内容当变化重发（回声）。与
        # stop→start 不同，这里没有新发送在途，必须仍清 _sending。
        if apply_epoch != _apply_epoch:
            _sending = False
            return None
        s = bpy.context.scene
        # 已停止：丢弃飞行中线程的结果，不覆盖「已停止」状态；
        # 仍清 in-flight 标志，避免停止后同步被永久跳过。
        # manual（「推送到 Blockbench」按钮）不受开关约束：手动推送在
        # enabled=False 时也执行，成功/失败结果必须照常回写，不能静默吞掉。
        if s is None or (not s.blockblend_enabled and not manual):
            _sending = False
            return None
        _sending = False
        # 在途期间产生了新变更（_dirty 被 _timer_callback 保留）：补发一次
        if _dirty and _timer is None:
            _timer = _register_timer(_timer_callback, first_interval=0)
        if ok:
            _retry_manual = _retry_full = False
            s.blockblend_status = "已连接"
            s.blockblend_last_sync = datetime.now().strftime("%H:%M:%S")
            s.blockblend_last_error = ""
            debuglog.log(f"[BL→BB] 推送成功 fp={outgoing_fp[:8] if outgoing_fp else '?'}")
            # 推送成功 → ack 基线前移（本内容已确认；失败重试基线不动，重发不丢）
            global _last_acked_fp
            _last_acked_fp = outgoing_fp
            # 增量基线前移：下次只发新变化；失败不更新 → 重发全部未确认变化
            if next_fps is not None:
                _sent_fps = next_fps
                _sent_fps_scene_id = scene_id
            # BB 端应用时的非致命警告（动画引用不存在的 bone 等）追加到提示框
            if warnings:
                base = s.blockblend_anim_warning
                extra = "；".join(str(w) for w in warnings)[:200]
                s.blockblend_anim_warning = f"{base}；{extra}" if base else extra
            _retry_attempt = 0
            # 成功路径必须 unregister 陈旧重试定时器：只置 None 的话，定时器
            # 还在 bpy 队列里，到期照常触发 _retry_callback → 恢复后多发一个
            # 空增量，且期间若再失败 _schedule_retry 见 _retry_timer is None
            # 会再注册一个 → 两个重试定时器并存（2026-08-13 审计发现）。
            if _retry_timer is not None:
                try:
                    bpy.app.timers.unregister(_retry_timer)
                except ValueError:
                    pass
            _retry_timer = None
        else:
            _retry_manual = manual
            _retry_full = "deleted" not in payload
            s.blockblend_status = "未连接"
            s.blockblend_last_error = error
            print(f"[blockblend] 推送失败: {error}")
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
    if not _start_send(inc_payload, port, next_fps=next_fps, outgoing_fp=fp, manual=_retry_manual):
        # 有在途发送：放弃本次重试。在途发送失败时 _update_ui 会重新
        # 排重试，成功则无需重试
        return None
    return None


def stop():
    """停止同步：取消排队中的防抖/重试 timer，重置状态显示为「已停止」。

    由「停止」按钮调用。飞行中的发送线程不会回写状态（_update_ui 有
    enabled 守卫）；depsgraph 监听保持挂载，但 enabled=False 时直接短路。
    """
    global _timer, _dirty, _retry_timer, _retry_attempt, _sending, _active_send_id
    global _explicit_timer, _explicit_request, _retry_manual, _retry_full
    if _explicit_timer is not None:
        try:
            bpy.app.timers.unregister(_explicit_timer)
        except (ValueError, RuntimeError):
            pass
    _explicit_timer = None
    _explicit_request = None
    _retry_manual = _retry_full = False
    # stop 后动画可能变：重开时强制全算（懒算缓存不可信）
    global _anim_dirty, _last_kf_sig
    global _pose_timer, _pose_dirty, _last_pose_fp, _last_echo_fp
    global _gate_timer, _pending_edit
    _anim_dirty = True
    _last_kf_sig = None
    _pose_dirty = False
    _pending_edit = False
    _last_pose_fp = None
    _last_echo_fp = None
    _stop_pose_worker()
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
        sync_now(manual=request[0], full=request[1])
    return None


def sync_now(manual: bool = False, full: bool = False):
    """立即推送一次快照。

    manual=False（「开启」）：全量几何+动画，增量基线重置。
    manual=True, full=True（「推送到 Blockbench」）：完整数据对齐，关闭自动同步也能用。
    manual=True, full=False（动画操作）：相对当前基线增量，动画整包带上；无基线则全量。
    所有显式请求在已有发送/模态编辑结束后执行，避免漏操作或发送中间态。
    """
    global _anim_dirty, _explicit_request, _explicit_timer
    if _suspend_depth:
        return
    if _sending or _active_modal_edit():
        old = _explicit_request or (False, False)
        _explicit_request = (manual or old[0], full or old[1] or not manual)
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
    if manual and not full:
        scene_id = payload.get("scene_id")
        prev = _sent_fps if scene_id == _sent_fps_scene_id else None
        inc, next_fps = to_incremental(payload, prev)
        inc["animations"] = list(payload.get("animations") or [])
        _start_send(inc, port, next_fps=next_fps,
                    outgoing_fp=payload_fingerprint(payload), manual=True)
        return
    _, next_fps = to_incremental(payload, None)
    _start_send(payload, port, next_fps=next_fps, manual=manual)


_HANDLER_ATTR = "_blockblend_depsgraph_handler"


def _on_undo_post(scene):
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


def _on_load_post(_unused):
    """A .blend load clears ordinary handlers/timers; rebuild them with fresh state."""
    global _sent_fps, _sent_fps_scene_id, _last_acked_fp, _suspend_depth
    unregister()
    stop()
    _sent_fps = None
    _sent_fps_scene_id = None
    _last_acked_fp = None
    _suspend_depth = 0
    scene = bpy.context.scene
    if scene is not None:
        scene.blockblend_enabled = False
        scene.blockblend_status = "文件已切换，请开启同步"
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
    # frame_change_post：播放/拖动时间轴 → 同步当前帧姿态（2026-08-24）。
    # frame_set 不触发 depsgraph，只能靠这个 handler 补盲区（防重复注册）。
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


def unregister():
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
    global _mode_timer, _last_mode
    global _pose_timer, _pose_dirty, _last_pose_fp, _last_echo_fp
    global _gate_timer, _pending_edit
    global _last_frame_pose_time
    global _frame_poll_timer, _last_frame_seen, _last_frame_change_time
    global _anim_dirty, _serialized_scene_id
    _anim_dirty = True
    _serialized_scene_id = None
    _last_pose_fp = None
    _last_echo_fp = None
    _pending_edit = False
    _stop_pose_worker()
    _last_frame_pose_time = 0.0
    _last_frame_seen = None
    _last_frame_change_time = 0.0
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
    global _explicit_timer, _explicit_request
    for t in (_vis_timer, _mode_timer, _pose_timer, _frame_poll_timer, _gate_timer, _explicit_timer):
        if t is not None:
            try:
                bpy.app.timers.unregister(t)
            except ValueError:
                pass
    _explicit_timer = None
    _explicit_request = None
    _vis_timer = None
    _last_vis_sig = ()
    _mode_timer = None
    _last_mode = None
    _pose_timer = None
    _pose_dirty = False
    _gate_timer = None
    _frame_poll_timer = None
    _timer = None
    _retry_timer = None
    _sending = False
