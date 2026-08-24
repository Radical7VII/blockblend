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


def _lazy_sync():
    """懒同步（2026-08-24 用户需求）：只同步结果、不同步过程。

    开启后关闭**实时预览类**同步（Pose 摆动 / 拖时间轴帧变化跟随），
    保留操作完成的**结果推送**（几何/动画防抖 `_mark_dirty` 链路）与
    手动「推送到 Blockbench」。Preferences 全局设置，每次调用读取
    （切换即时生效，无需监听）。
    """
    prefs = _prefs()
    if prefs is None:
        return False
    v = getattr(prefs, "blockblend_lazy_sync", False)
    return v is True or v == 1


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
    cur = (getattr(scene, "frame_start", None),
           getattr(scene, "frame_end", None))
    if cur != _last_frame_range:
        _last_frame_range = cur
        return True
    return False


def _update_transform_state():
    """depsgraph 更新时同步变换状态：modal 变换中 active_operator 是
    `TRANSFORM_OT_*`，结束（确认/取消）后变非变换/None。

    比轮询更可靠地捕获变换开始（depsgraph 每次更新都检查）；变换结束
    且懒同步 → 调度推送最终结果（取消时内容未变 → 指纹幂等跳过）。
    """
    global _in_transform
    op = getattr(bpy.context, "active_operator", None)
    is_transform = (op is not None
                    and str(getattr(op, "bl_idname", "")).startswith("TRANSFORM_OT_"))
    if is_transform:
        _in_transform = True
    elif _in_transform:
        _in_transform = False
        if _lazy_sync():
            _schedule_sync()


def _mark_dirty():
    """置脏并调度防抖 timer。depsgraph 更新与可见性轮询共用的触发入口。

    懒同步开启：只标记 dirty 不自动调度（变换过程不推）——等 modal 变换
    确认（G/R/S 后左键/Enter，`_update_transform_state`/`_on_transform_poll`
    检测结束）或手动「推送到 Blockbench」才推（不同步过程）。
    """
    global _dirty, _timer
    _dirty = True
    _update_transform_state()
    if _lazy_sync():
        return
    if _timer is None:
        delay = max(0.001, _debounce_ms() / 1000.0)
        _timer = bpy.app.timers.register(_timer_callback, first_interval=delay)


def _schedule_sync():
    """变换确认后立即调度推送。**强制注册**：`_timer_callback` 返回间隔
    持续轮询（Blender 内部续 timer），`_timer` 变量仍指向旧 timer（非 None）
    ——旧实现依赖 `_timer is None` 导致懒同步下调度被跳过（用户实测没效果）。
    先清旧 timer 再注册新（first_interval=0 立即执行）。有 dirty 才推。
    """
    global _timer
    if not _dirty:
        return
    if _timer is not None:
        try:
            bpy.app.timers.unregister(_timer)
        except ValueError:
            pass
        _timer = None
    _timer = bpy.app.timers.register(_timer_callback, first_interval=0)


# 懒同步的变换确认检测（2026-08-24 用户需求）：modal 变换（G/R/S）进行中
# `bpy.context.active_operator` 是 `TRANSFORM_OT_*`；左键/Enter 确认或 Esc
# 取消后变 None。轮询检测「变换中 → 结束」→ 推送一次最终结果（取消时对象
# 弹回原状，序列化内容与 ack 基线一致 → 指纹幂等跳过，不白推）。
_TRANSFORM_POLL_INTERVAL = 0.02
_transform_poll_timer = None
_in_transform = False


def _start_transform_poll():
    """register 时启动变换状态轮询（防重复注册：先清旧的 timer 再注册新的）。"""
    global _transform_poll_timer, _in_transform
    _in_transform = False
    if _transform_poll_timer is not None:
        try:
            bpy.app.timers.unregister(_transform_poll_timer)
        except ValueError:
            pass
    _transform_poll_timer = bpy.app.timers.register(
        _on_transform_poll, first_interval=_TRANSFORM_POLL_INTERVAL)


def _on_transform_poll():
    """变换状态轮询：检测 modal 变换结束 → 懒同步时推送一次最终结果。

    只认 `TRANSFORM_OT_*`（G/R/S 变换）；其他 modal 算子结束不触发。
    非懒同步时空转（_mark_dirty 已按防抖推，无需变换确认触发）。
    """
    global _in_transform
    op = getattr(bpy.context, "active_operator", None)
    is_transform = (op is not None
                    and str(getattr(op, "bl_idname", "")).startswith("TRANSFORM_OT_"))
    if _in_transform and not is_transform:
        _in_transform = False
        debuglog.log("[BL→BB] 变换结束（确认/取消）"
                     + ("，懒同步调度推送" if _lazy_sync() else ""))
        if _lazy_sync():
            _schedule_sync()
    elif is_transform and not _in_transform:
        _in_transform = True
        debuglog.log("[BL→BB] 变换开始（modal）")
    return _TRANSFORM_POLL_INTERVAL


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
    _pose_timer = bpy.app.timers.register(
        _on_pose_timer, first_interval=_POSE_DEBOUNCE_MS / 1000.0)


def _on_pose_timer():
    """防抖到期：序列化当前帧 pose delta → POST /pose（fire-and-forget）。

    控制消息语义（同 /mode）：失败只记日志不重试，下次 pose 变化重发。
    enabled=False / 挂起 / 非 Pose Mode 时空转（停止后不拽 BB 姿势）。
    """
    global _pose_timer, _pose_dirty
    _pose_timer = None
    if not _pose_dirty:
        return None
    _pose_dirty = False
    scene = bpy.context.scene
    if scene is None:
        return None
    if not scene.blockblend_enabled or _suspend_depth:
        return None
    if _current_bb_mode() != 'animate':
        return None
    if _lazy_sync():
        return None  # 懒同步：不实时预览（只同步结果不同步过程）
    _send_pose_preview(scene)
    return None


def _send_pose_preview(scene) -> None:
    """序列化当前帧 pose delta → POST /pose（fire-and-forget，内容指纹幂等）。

    操作骨骼（_on_pose_timer 防抖）与帧变化（_on_frame_change 节流）共用。
    调用方负责前置条件（enabled/挂起/动画模式）。幂等：内容与上次发送一致
    （静止/空场景事件循环）→ 不重发也不刷日志；pose 变化或归零（ESC）都
    改变 payload 指纹 → 正常发送。
    """
    global _last_pose_fp
    try:
        from .serialize_mc import serialize_pose_preview
        pose = serialize_pose_preview(scene, scale=_scale())
    except Exception as e:
        debuglog.log(f"[BL→BB] pose 预览序列化异常: {e}")
        return
    if pose is None:
        return
    fp = payload_fingerprint(pose)
    if fp == _last_pose_fp:
        return
    _last_pose_fp = fp

    def _do():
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
    threading.Thread(target=_do, daemon=True).start()


def _on_frame_change(scene):
    """frame_change_post：BL 播放/拖动时间轴 → 同步当前帧姿态到 BB 动画模式。

    F3.10 只同步「操作骨骼」（depsgraph 事件）；拖时间轴/播放（frame_set）
    **完全不触发 depsgraph**（CLAUDE.md 硬边界）→ BB 停在旧帧姿态。本
    handler 补盲区：帧变化时若动画模式（BL Pose Mode），**节流**发送当前帧
    pose delta（BB 播放头跟随 + 姿态预览）。节流而非防抖：播放中每帧触发，
    防抖会等播放结束才发（播放中不跟随）。帧内容不变时指纹幂等跳过。
    """
    global _last_frame_pose_time
    if _suspend_depth:
        return
    scn = bpy.context.scene
    if scn is None:
        return
    if not scn.blockblend_enabled:
        return
    if _current_bb_mode() != 'animate':
        return
    if _lazy_sync():
        return  # 懒同步：不实时跟随帧变化（只同步结果不同步过程）
    now = time.time()
    if now - _last_frame_pose_time < _FRAME_POSE_MIN_INTERVAL:
        return
    _last_frame_pose_time = now
    _send_pose_preview(scn)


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
    _last_frame_seen = None
    _last_frame_change_time = 0.0
    if _frame_poll_timer is not None:
        try:
            bpy.app.timers.unregister(_frame_poll_timer)
        except ValueError:
            pass
    _frame_poll_timer = bpy.app.timers.register(
        _on_frame_poll, first_interval=_FRAME_POLL_INTERVAL)


def _on_frame_poll():
    """帧轮询回调（常驻 timer，register 启动 / unregister 停止）。

    帧变化 → 记录变化时刻；帧稳定（距上次变化 ≥ _FRAME_SETTLE_MS）→ 触发
    一次当前帧姿态同步（拖动完成/跳帧的最终帧）。持续变化（播放/快拖）
    不触发（由 frame_change_post 节流覆盖）；慢拖（停留超阈值）渐进同步。
    enabled=False / 挂起 / 非动画模式空转。
    """
    if _suspend_depth:
        return _FRAME_POLL_INTERVAL
    scene = bpy.context.scene
    if scene is None:
        return _FRAME_POLL_INTERVAL
    if not scene.blockblend_enabled:
        return _FRAME_POLL_INTERVAL
    if _current_bb_mode() != 'animate':
        return _FRAME_POLL_INTERVAL
    if _lazy_sync():
        return _FRAME_POLL_INTERVAL  # 懒同步：不实时跟随帧变化
    global _last_frame_seen, _last_frame_change_time
    frame = getattr(scene, "frame_current", None)
    if frame != _last_frame_seen:
        _last_frame_seen = frame
        _last_frame_change_time = time.time()
        return _FRAME_POLL_INTERVAL
    if _last_frame_change_time and \
            time.time() - _last_frame_change_time >= _FRAME_SETTLE_MS:
        _last_frame_change_time = 0.0  # 触发一次，下次帧变化再重置
        _send_pose_preview(scene)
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
    global _anim_dirty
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
        clear_uv_cache()
    # 播放范围变化(动画 length 跟随)或几何/动画变更 → 触发
    if _frame_range_changed(scene):
        # 播放范围决定动画 length 与 keyframe time 偏移：必须重算动画
        _anim_dirty = True
        _mark_dirty()
        return
    # Pose 预览（2026-08-23）：Pose Mode 移动/旋转骨骼（不插帧）→
    # POST /pose 动画模式操作同步。检查放在 _has_relevant_change **之前**：
    # pose 数据块事件 type 无值，会被 MESH/EMPTY/ARMATURE 门拦截。
    if _is_pose_event(depsgraph):
        _mark_pose_dirty()
        # 纯 pose 事件（Pose Mode 摆骨，无 Action/几何变更）只走 /pose 通道，
        # 不进主同步——主序列化输出（几何 rest + keyframe）不受实时 pose
        # 影响，进了只会回声空转（空场景/无内容时每个 ARMATURE 事件都全量
        # 序列化一次 + 回声日志刷屏，2026-08-23 用户实测）。
        if not _has_action_change(depsgraph) \
                and not _has_mesh_empty_update(depsgraph):
            return
    if not _has_relevant_change(depsgraph):
        return
    # 只有 Action 事件才可能改动画输出(keyframe/结构)；纯几何编辑(MESH/EMPTY)
    # 不动动画 → 动画指纹可懒算复用。绑定结构变化(增删挂动画对象)由
    # serializer._anim_binding_from 兜底，无 Action 事件也会触发重算。
    if _has_action_change(depsgraph):
        _anim_dirty = True
    _mark_dirty()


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
    _vis_timer = bpy.app.timers.register(_on_vis_poll,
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
    def _do():
        try:
            from .client import SyncClient
            ok, err = SyncClient.shared(_port()).post_mode(mode)
            if not ok:
                debuglog.log(f"[BL→BB] 模式切换失败({mode}): {err}")
        except Exception as e:
            debuglog.log(f"[BL→BB] 模式切换异常: {e}")
    threading.Thread(target=_do, daemon=True).start()


def _on_mode_poll():
    """模式轮询回调（常驻 timer，register 启动 / unregister 停止）。

    enabled=False / 导入挂起时空转（不更新基线也不发送——停止后不应再把
    BB 的模式拽来拽去，导入期间模式切换是噪音）。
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
    _mode_timer = bpy.app.timers.register(_on_mode_poll,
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
    try:
        from .serialize_mc import serialize_mc_scene
        time_mode = getattr(scene, "blockblend_time_mode", "frame") or "frame"
        payload, ignored = serialize_mc_scene(
            scene, scale=_scale(), time_mode=time_mode,
            anim_dirty=_anim_dirty, return_ignored=True)
    except Exception as e:
        scene.blockblend_last_error = f"序列化失败: {e}"
        print(f"[blockblend] 序列化失败: {e}\n{traceback.format_exc()}")
        return None
    _anim_dirty = False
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
    # 动画域推送时清理插件管理的孤儿 action（无引用 + 有 blockblend_id）
    from .serializer import prune_orphan_actions
    try:
        prune_orphan_actions()
    except Exception:
        pass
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
    ok, error, warnings = client.post_sync(payload)

    def _update_ui():
        global _retry_attempt, _retry_timer, _sending, _timer, _sent_fps, _sent_fps_scene_id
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
            _timer = bpy.app.timers.register(_timer_callback, first_interval=0)
        if ok:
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
    _retry_timer = bpy.app.timers.register(_retry_callback, first_interval=delay)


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
    if not scene.blockblend_enabled:
        global _retry_attempt
        _retry_attempt = 0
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
    inc_payload, next_fps = to_incremental(payload, _sent_fps)
    fp = payload_fingerprint(payload)
    port = _port()
    if not _start_send(inc_payload, port, next_fps=next_fps, outgoing_fp=fp):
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
    # stop 后动画可能变：重开时强制全算（懒算缓存不可信）
    global _anim_dirty
    global _pose_timer, _pose_dirty, _last_pose_fp, _last_echo_fp
    _anim_dirty = True
    _pose_dirty = False
    _last_pose_fp = None
    _last_echo_fp = None
    try:
        from .serialize_mc import reset_pose_tracking
        reset_pose_tracking()
    except Exception:
        pass
    # 代际作废：在途线程的 _update_ui 与本代际不符 → 直接丢弃，不碰
    # _sending/基线。否则 stop→start 快速切换时旧线程结果污染新发送状态。
    _active_send_id += 1
    for t in (_timer, _retry_timer, _pose_timer):
        if t is not None:
            try:
                bpy.app.timers.unregister(t)
            except ValueError:
                pass
    _timer = None
    _retry_timer = None
    _pose_timer = None
    _dirty = False
    _sending = False
    _retry_attempt = 0
    scene = bpy.context.scene
    if scene is not None:
        scene.blockblend_status = "已停止"


def sync_now(manual: bool = False):
    """立即推送一次全量快照（「开启」按钮/勾选启用时调用；亦作手动对齐手段）。

    manual=True（「推送到 Blockbench」按钮，2026-08-22）：同步开关未开启
    也执行（手动全量同步），发送完成回调不因 enabled=False 丢弃结果。
    """
    if _suspend_depth:
        return
    scene = bpy.context.scene
    if scene is None:
        return
    payload = _serialize(scene)
    if payload is None:
        return
    # 手动对齐：增量基线重置为全量（对齐语义，后续增量从此刻状态 diff）；
    # 在途时静默跳过（在途快照即对齐快照，幂等）
    _, next_fps = to_incremental(payload, None)
    port = _port()
    _start_send(payload, port, next_fps=next_fps, manual=manual)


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
    _start_vis_poll()
    _start_mode_poll()
    _start_frame_poll()
    _start_transform_poll()


def unregister():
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
    global _timer, _retry_timer, _sending, _active_send_id, _vis_timer, _last_vis_sig
    global _mode_timer, _last_mode
    global _pose_timer, _pose_dirty, _last_pose_fp, _last_echo_fp
    global _last_frame_pose_time
    global _frame_poll_timer, _last_frame_seen, _last_frame_change_time
    global _transform_poll_timer, _in_transform
    global _anim_dirty, _serialized_scene_id
    _anim_dirty = True
    _serialized_scene_id = None
    _last_pose_fp = None
    _last_echo_fp = None
    _last_frame_pose_time = 0.0
    _last_frame_seen = None
    _last_frame_change_time = 0.0
    _in_transform = False
    try:
        from .serialize_mc import reset_pose_tracking
        reset_pose_tracking()
    except Exception:
        pass
    _active_send_id += 1
    for t in (_timer, _retry_timer):
        if t is not None:
            try:
                bpy.app.timers.unregister(t)
            except ValueError:
                pass
    for t in (_vis_timer, _mode_timer, _pose_timer, _frame_poll_timer,
              _transform_poll_timer):
        if t is not None:
            try:
                bpy.app.timers.unregister(t)
            except ValueError:
                pass
    _vis_timer = None
    _last_vis_sig = ()
    _mode_timer = None
    _last_mode = None
    _pose_timer = None
    _pose_dirty = False
    _frame_poll_timer = None
    _transform_poll_timer = None
    _timer = None
    _retry_timer = None
    _sending = False
