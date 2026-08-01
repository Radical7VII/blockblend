"""场景 → BlockBlend 协议 payload。

依赖 mathutils（仅用于 Matrix 操作），但所有坐标转换委托给 coord.py。
测试通过 fake 对象注入，无需真实 bpy。
"""
import uuid
from typing import Any, Dict, List
from . import coord

BB_ROOT = "bb_root"


def _is_empty(obj: Any) -> bool:
    return getattr(obj, "type", None) == 'EMPTY'


def _is_mesh(obj: Any) -> bool:
    return getattr(obj, "type", None) == 'MESH'


def _action_of(obj: Any):
    """对象的活动 action;无 animation_data 或无 action 时返回 None。"""
    ad = getattr(obj, "animation_data", None)
    if ad is None:
        return None
    return getattr(ad, "action", None)


def _action_fcurves(action: Any, obj: Any = None):
    """取 action 的 fcurve 列表,兼容 Blender 4.4+ action slots。

    Blender 4.4 起 Action 不再有 `.fcurves` 属性,keyframe 数据移到
    action slots(经 `action_get_channelbag_for_slot(action, action_slot)`
    取 channelbag 再 .fcurves)。4.3 及更早直接 action.fcurves。
    传 obj 以访问其 animation_data.action_slot(无则回退 action.slots[0])。
    返回空列表表示不可用。
    """
    fcurves = getattr(action, "fcurves", None)
    if fcurves is not None:
        return list(fcurves)
    try:
        from bpy_extras import anim_utils
    except ImportError:
        return []
    slot = None
    if obj is not None:
        ad = getattr(obj, "animation_data", None)
        if ad is not None:
            slot = getattr(ad, "action_slot", None)
    if slot is None:
        slots = getattr(action, "slots", None)
        if slots and len(slots) > 0:
            slot = slots[0]
    if slot is None:
        return []
    cb = anim_utils.action_get_channelbag_for_slot(action, slot)
    if cb is None:
        return []
    return list(getattr(cb, "fcurves", []))


def _fcurve_channel(fcurve: Any) -> str:
    """fcurve.data_path → 通道名('rotation'/'position'/'scale')或 ''(忽略)。"""
    dp = getattr(fcurve, "data_path", "")
    if dp == "location":
        return "position"
    if dp == "rotation_euler":
        return "rotation"
    if dp == "scale":
        return "scale"
    return ""


def _obj_id(obj: Any) -> str:
    """对象的稳定标识（跨会话持久，无需人工干预）。

    优先自定义 blockblend_id property；为空时自动生成 uuid 并写回（随 .blend
    保存）。Blender 的 bpy.types.Object 没有 uuid 属性。

    写回只在值变化时执行：自定义属性赋值不触发 depsgraph（实测），但
    RNA 属性写同值也可能产生更新事件，值不变时跳过可避免多余的同步。
    """
    bid = getattr(obj, "blockblend_id", None)
    if bid:
        return str(bid)
    new_id = uuid.uuid4().hex[:16]
    try:
        if getattr(obj, "blockblend_id", None) != new_id:
            obj.blockblend_id = new_id
    except Exception:
        # 只读/异常对象：回退会话内指针 id（不持久，下次仍尝试自动生成）
        return f"p{getattr(obj, 'as_pointer', lambda: 0)()}"
    return new_id


def _find_empty_ancestor(obj: Any) -> Any:
    """沿 parent 链向上找第一个 Empty；带循环检测。"""
    seen = set()
    cur = obj
    while cur is not None:
        key = id(cur)
        if key in seen:
            return None  # 循环，放弃
        seen.add(key)
        cur = getattr(cur, "parent", None)
        if cur is not None and _is_empty(cur):
            return cur
    return None


def _matrix_parts(obj: Any):
    """返回 (translation_tuple, euler_xyz_tuple, dimensions_tuple) —— 世界空间。

    保留供无父祖先的对象（直接挂 bb_root）使用；bb_root 位于原点且无旋转，
    故世界变换即相对 bb_root 的局部变换。
    """
    mw = obj.matrix_world
    t = mw.to_translation()
    # mathutils Euler 支持 [i] 索引；fake 直接是 tuple
    e = mw.to_euler('XZY')
    try:
        e_tuple = (e[0], e[1], e[2])
    except TypeError:
        e_tuple = tuple(e)
    d = tuple(obj.dimensions)
    return t, e_tuple, d


def _local_matrix_parts(obj: Any, ancestor: Any):
    """返回 obj 相对 ancestor 的 (translation_tuple, euler_xyz_tuple, dimensions_tuple)。

    Blockbench/Bedrock 的层级模型中，子节点的 origin/rotation 是相对父 bone 的
    局部值，且 **cube 的 pivot/from/to 数值不随父 bone 旋转而改变**（cube 视觉上
    跟着 bone 转，但其坐标在 bone 未旋转的局部坐标系里是固定的）。

    因此：
    - 局部旋转 = (obj.matrix_world @ ancestor.matrix_world.inverted()).to_euler('XZY')
      —— 消掉父旋转，得到子自身旋转。否则父转 θ、子继承 θ，payload 又写 θ，
      Blockbench 端叠成 2θ（用户报告的「转 45° 变 90°」）。
    - 局部位置 = 父旋转的逆 作用于 (子世界位置 − 父世界位置)
      即 R_parent⁻¹ · (t_child − t_parent)。不能用上式矩阵的 to_translation()：
      那会等于 R_child·(−t_parent)+t_child，在父有旋转时被错误地卷进子的世界旋转，
      导致 pivot 随父旋转漂移（用户报告的「pivot point 跟着动」）。

    ancestor 为 None 时（无 Empty 祖先，挂 bb_root）回退到世界变换
    （bb_root 位于原点且无旋转，世界即局部）。
    """
    if ancestor is None:
        return _matrix_parts(obj)
    obj_mw = obj.matrix_world
    anc_mw = ancestor.matrix_world
    # 局部旋转
    rel = obj_mw @ anc_mw.inverted()
    e = rel.to_euler('XZY')
    try:
        e_tuple = (e[0], e[1], e[2])
    except TypeError:
        e_tuple = tuple(e)
    # 局部位置：父旋转的逆作用于位置差
    t_child = obj_mw.to_translation()
    t_anc = anc_mw.to_translation()
    diff = (t_child[0] - t_anc[0], t_child[1] - t_anc[1], t_child[2] - t_anc[2])
    local_t = _apply_rot_inv(diff, anc_mw)
    d = tuple(obj.dimensions)
    return local_t, e_tuple, d


def _apply_rot_inv(vec: Any, matrix: Any):
    """用 matrix 旋转部分的逆作用于向量 vec（忽略平移）。

    mathutils Matrix 索引为 [row][col]，左上 3x3 为旋转。
    取 matrix.inverted() 的旋转部分（前 3 行前 3 列）乘以 vec。
    """
    inv = matrix.inverted()
    x = float(vec[0]); y = float(vec[1]); z = float(vec[2])
    nx = inv[0][0] * x + inv[0][1] * y + inv[0][2] * z
    ny = inv[1][0] * x + inv[1][1] * y + inv[1][2] * z
    nz = inv[2][0] * x + inv[2][1] * y + inv[2][2] * z
    return (nx, ny, nz)


def _local_matrix_scale(obj: Any, ancestor: Any):
    """返回 obj 相对 ancestor 的局部 scale 分量 (sx, sy, sz)。

    动画 scale 通道必须用矩阵 scale 而非 obj.dimensions：Empty 的
    dimensions 恒为 (0,0,0)（bound_box 全零），scale 动画会静默丢失。
    mcblend 同款（get_local_matrix().to_scale()）。
    """
    if ancestor is None:
        rel = obj.matrix_world
    else:
        rel = obj.matrix_world @ ancestor.matrix_world.inverted()
    s = rel.to_scale()
    try:
        return (s[0], s[1], s[2])
    except TypeError:
        return tuple(s)


def _collect_action_frames(action: Any, obj: Any = None) -> List[float]:
    """action 全部 keyframe 帧号并集,去重排序。

    不做 scene.frame range 裁剪:keyframe 是 action 的固有数据,
    Blender 默认 frame_start=1,若按它裁剪,帧 0 的 keyframe 会被静默
    丢弃(动画起点错/整段动画丢失)。action.frame_range 才是权威范围。
    """
    frames: set = set()
    for fc in _action_fcurves(action, obj):
        if not _fcurve_channel(fc):
            continue
        for kp in getattr(fc, "keyframe_points", []):
            frames.add(float(kp.co[0]))
    return sorted(frames)


def _channel_frames(action: Any, channel: str, obj: Any = None) -> List[float]:
    """指定通道 keyframe 帧号并集,去重排序。

    用于通道独立帧集输出:每个通道只输出该通道有 keyframe 的帧。
    同样不做 scene.frame range 裁剪(见 _collect_action_frames)。
    """
    frames: set = set()
    for fc in _action_fcurves(action, obj):
        if _fcurve_channel(fc) != channel:
            continue
        for kp in getattr(fc, "keyframe_points", []):
            frames.add(float(kp.co[0]))
    return sorted(frames)


def _frame_interpolation(action: Any, channel: str, frame: float, obj: Any = None) -> str:
    """该通道在指定帧的 keyframe 插值映射;无匹配 keyframe 时默认 linear。

    LINEAR→linear, CONSTANT→step, 其余(BEZIER 等)→catmullrom。
    """
    for fc in _action_fcurves(action, obj):
        if _fcurve_channel(fc) != channel:
            continue
        for kp in getattr(fc, "keyframe_points", []):
            if abs(float(kp.co[0]) - frame) < 1e-9:
                interp = getattr(kp, "interpolation", "LINEAR")
                if interp == "CONSTANT":
                    return "step"
                if interp == "LINEAR":
                    return "linear"
                return "catmullrom"
    return "linear"


def _anim_fingerprint(scene: Any, scale: float, fps: float,
                      by_action: Dict[str, List], ignored_mesh: int,
                      time_mode: str) -> tuple:
    """动画输出的只读指纹(不 frame_set,无副作用)。

    覆盖所有影响 animations 输出的因素:scale/fps/时间模式/播放范围
    (scene.frame_start/end 决定 length 与 keyframe time 偏移)/action 结构
    (frame_range/use_cyclic/fcurves 的 keyframe 帧-值-插值)/绑定对象 bone_id
    /被忽略 mesh 数。任一变化(编辑 keyframe、加删 action、改循环、改 ID、
    切时间模式、改播放范围)指纹即变。纯几何变更(旋转/移动未插帧的物体)
    不影响指纹。
    """
    parts: List = [float(scale), float(fps), time_mode, ignored_mesh]
    # 播放范围参与 length(跟随起始/结束帧)与 frame 模式 keyframe time 偏移
    parts.append(float(getattr(scene, "frame_start", 1) or 1))
    parts.append(float(getattr(scene, "frame_end", 250) or 250))
    for action_name in sorted(by_action):
        entries = by_action[action_name]
        action = _action_of(entries[0][0])
        if action is None:
            continue
        parts.append(action_name)
        fr = getattr(action, "frame_range", None)
        parts.append(tuple(float(x) for x in fr) if fr else None)
        parts.append(bool(getattr(action, "use_cyclic", False)))
        # 绑定对象 bone_id(影响输出骨头 id)
        parts.append(tuple(sorted(bid for _, bid in entries)))
        # fcurves:data_path + array_index + (帧,值,插值) 列表
        fc_sigs = []
        for fc in _action_fcurves(action, entries[0][0]):
            kfs = tuple(
                (float(kp.co[0]), float(kp.co[1]),
                 getattr(kp, "interpolation", "LINEAR"))
                for kp in getattr(fc, "keyframe_points", []))
            fc_sigs.append((getattr(fc, "data_path", ""),
                            getattr(fc, "array_index", 0), kfs))
        parts.append(tuple(sorted(fc_sigs, key=lambda s: (s[0], s[1]))))
    return tuple(parts)


# 动画指纹缓存:几何变更时避免重复 frame_set 采样(会打断 Blender 交互)。
# 键 = 指纹,值 = (animations, ignored_mesh)。上限 128 条,超限清空。
_anim_cache: Dict[tuple, tuple] = {}


def serialize_animations(scene: Any, scale: float = 16.0,
                         time_mode: str = 'frame') -> tuple:
    """序列化场景中 Empty 的动画为 animations 数组。

    采样式导出(mcblend 同款):
    1. 按 action 名分组(共享 action 合并为一个 animation)。
    2. rest pose:frame_set(首帧−1)采样每个 Empty 的局部变换(动画开始前静止)。
    3. 逐 keyframe 帧 frame_set 重采样,相对 rest 算 delta,套 [-x,z,y] 映射。
    4. 通道独立帧集:每个通道只输出该通道有 keyframe 的帧(spec §4.3)。

    time_mode:
    - 'frame'(默认):帧号直映,time=frame/fps(Blender 帧 N ↔ Blockbench 帧 N)
    - 'normalized':时间归一化,time=(frame−first)/fps(动画首帧映射到 0)

    返回 (animations_list, ignored_mesh_count)。
    """
    if isinstance(scene, dict):
        return [], 0
    objects = getattr(scene, "objects", [])
    fps = float(getattr(getattr(scene, "render", None), "fps", 24) or 24)

    # 按 action 名分组:action -> [(obj, bone_id), ...]
    by_action: Dict[str, List] = {}
    ignored_mesh = 0
    for obj in objects:
        action = _action_of(obj)
        if action is None:
            continue
        otype = getattr(obj, "type", None)
        if otype != 'EMPTY':
            if otype == 'MESH':
                ignored_mesh += 1
            continue
        by_action.setdefault(action.name, []).append((obj, _obj_id(obj)))

    if not by_action:
        return [], ignored_mesh

    # 指纹缓存:动画结构未变时复用上次采样结果,避免 frame_set 打断交互
    fp = _anim_fingerprint(scene, scale, fps, by_action, ignored_mesh,
                            time_mode)
    cached = _anim_cache.get(fp)
    if cached is not None:
        return cached

    animations: List[Dict[str, Any]] = []
    original_frame = getattr(scene, "frame_current", 1)
    try:
        for action_name, entries in by_action.items():
            action = _action_of(entries[0][0])
            if action is None:
                continue
            frames = _collect_action_frames(action, entries[0][0])
            if not frames:
                continue
            frame_range = getattr(action, "frame_range", None)
            # 动画起点取两者较小:frame_range 首帧可能大于实际 keyframe 帧
            # (如 keyframe 在帧 0、frame_range=(1,40) 时起点应为 0)
            first = min(
                float(frame_range[0]) if frame_range else frames[0],
                frames[0])
            # rest 帧必须在动画时间轴之前(≤ 首 keyframe 帧−1),否则会取到
            # 插值而非静止值。frame_start 不参与:frame_set 任意帧 Blender
            # 均允许,fcurve 在首 keyframe 前取首值(静止)。
            rest_frame = max(first - 1, 0)

            # 每个 Empty 的 ancestor 在动画评估期间静态,帧循环外缓存一次
            anc_cache: Dict[str, Any] = {}
            for obj, bid in entries:
                anc_cache[bid] = _find_empty_ancestor(obj)

            # rest pose:每个 Empty 的 (pivot, rot, scale)
            # frame_set 要求 int 参数(Blender 5.1 实测拒绝 float)
            scene.frame_set(int(rest_frame))
            rest: Dict[str, tuple] = {}
            for obj, bid in entries:
                ancestor = anc_cache[bid]
                t, e, _ = _local_matrix_parts(obj, ancestor)
                s = _local_matrix_scale(obj, ancestor)
                rest[bid] = (
                    coord.pivot_from_translation(t, scale),
                    coord.rotation_from_xzy_euler(e),
                    coord.cube_size_from_dims(s, scale),
                )

            # 逐帧采样,按 bid 索引缓存(共享 action 多对象互不覆盖)
            per_bone: Dict[str, Dict[str, Dict[float, list]]] = {}
            for _, bid in entries:
                per_bone[bid] = {"rotation": {}, "position": {}, "scale": {}}
            for f in frames:
                scene.frame_set(int(f))
                for obj, bid in entries:
                    ancestor = anc_cache[bid]
                    t, e, _ = _local_matrix_parts(obj, ancestor)
                    s = _local_matrix_scale(obj, ancestor)
                    pivot = coord.pivot_from_translation(t, scale)
                    rot = coord.rotation_from_xzy_euler(e)
                    size = coord.cube_size_from_dims(s, scale)
                    rp, rr, rs = rest[bid]
                    per_bone[bid]["rotation"][f] = coord.rotation_delta_near(rot, rr)
                    per_bone[bid]["position"][f] = [pivot[i] - rp[i] for i in range(3)]
                    per_bone[bid]["scale"][f] = [
                        size[i] / rs[i] if rs[i] else 1.0 for i in range(3)]

            # 通道独立帧集:每个通道只输出该通道有 keyframe 的帧(spec §4.3)
            bones_out: Dict[str, Dict[str, list]] = {}
            for obj, bid in entries:
                chans: Dict[str, list] = {"rotation": [], "position": [], "scale": []}
                for channel in ("rotation", "position", "scale"):
                    for f in _channel_frames(action, channel, entries[0][0]):
                        interp = _frame_interpolation(action, channel, f, entries[0][0])
                        val = per_bone[bid][channel][f]
                        if time_mode == 'normalized':
                            t = (f - first) / fps
                        else:
                            # 帧号直映:Blender 帧 N 对应 Blockbench 帧 N,
                            # 相对播放范围起点偏移,负帧(帧 0 < frame_start)clamp 到 0
                            t = max(f - scene.frame_start, 0.0) / fps
                        chans[channel].append({
                            "time": round(t, 4),
                            "value": [round(v, 4) for v in val],
                            "interpolation": interp,
                        })
                bones_out[bid] = chans

            use_cyclic = bool(getattr(action, "use_cyclic", False))
            # 播放长度跟随 Blender 时间轴起始/结束帧(scene.frame_start..frame_end),
            # 两种模式统一;keyframe time 已相对播放范围起点偏移,首帧映射到 0
            lo = float(getattr(scene, "frame_start", 1) or 1)
            hi = float(getattr(scene, "frame_end", 250) or 250)
            length = max(hi - lo, 0.0) / fps
            animations.append({
                "id": action_name,
                "name": action_name,
                "length": round(length, 4),
                "loop": "loop" if use_cyclic else "once",
                "fps": fps,
                "bones": bones_out,
            })
    finally:
        scene.frame_set(original_frame)

    result = (animations, ignored_mesh)
    if len(_anim_cache) >= 128:
        _anim_cache.clear()
    _anim_cache[fp] = result
    return result


def serialize_scene(scene: Any, scale: float = 16.0,
                    time_mode: str = 'frame') -> Dict[str, Any]:
    """序列化一个 Blender 场景为 BlockBlend payload。

    scale 为 Blender 米 → Blockbench 像素的换算系数，默认 16（1m=16px=1 格）。
    所有坐标（pivot、size、origin）在序列化时统一乘入 scale，接收端无需再乘。

    time_mode 见 serialize_animations：'frame'(帧号直映,默认) / 'normalized'(归一化)。

    scene 预期有 .objects（可迭代）与 .name；兼容 dict 形式 {"objects":[...], "name":...}。
    """
    if isinstance(scene, dict):
        objects = scene["objects"]
        scene_name = scene.get("name", "untitled")
    else:
        objects = scene.objects
        scene_name = getattr(scene, "name", "untitled")

    bones: List[Dict[str, Any]] = [{
        "id": BB_ROOT, "name": BB_ROOT, "parent": None,
        "pivot": [0.0, 0.0, 0.0], "rotation": [0.0, 0.0, 0.0],
    }]
    cubes: List[Dict[str, Any]] = []

    # 第一遍：收集 Empty → bone
    for obj in objects:
        if not _is_empty(obj):
            continue
        parent_empty = _find_empty_ancestor(obj)
        # pivot 绝对（相对模型根，BB/Bedrock 语义：group.origin 就是绝对坐标）；
        # rotation 相对父（局部）
        wt, _, _ = _matrix_parts(obj)
        pivot = coord.pivot_from_translation(wt, scale)
        _, e, _ = _local_matrix_parts(obj, parent_empty)
        rot = coord.rotation_from_xzy_euler(e)
        parent_id = _obj_id(parent_empty) if parent_empty is not None else BB_ROOT
        bones.append({
            "id": _obj_id(obj), "name": obj.name,
            "parent": parent_id, "pivot": pivot, "rotation": rot,
        })

    # 第二遍：收集 mesh → cube
    for obj in objects:
        if not _is_mesh(obj):
            continue
        bone_empty = _find_empty_ancestor(obj)
        # pivot/origin 绝对（相对模型根）；rotation 相对父（局部）
        wt, _, d = _matrix_parts(obj)
        pivot = coord.pivot_from_translation(wt, scale)
        _, e, _ = _local_matrix_parts(obj, bone_empty)
        rot = coord.rotation_from_xzy_euler(e)
        size = coord.cube_size_from_dims(d, scale)
        origin = coord.cube_origin_from_pivot_size(pivot, size)
        bone_id = _obj_id(bone_empty) if bone_empty is not None else BB_ROOT
        cubes.append({
            "id": _obj_id(obj), "name": obj.name, "bone": bone_id,
            "origin": origin, "size": size, "pivot": pivot,
            "rotation": rot, "inflate": 0.0,
        })

    animations, _ = serialize_animations(scene, scale, time_mode)
    return {
        "protocol": "blockblend",
        "version": 2,
        "source": "blender",
        "scene_id": scene_name,
        "scale": float(scale),
        "bones": bones,
        "cubes": cubes,
        "animations": animations,
    }
