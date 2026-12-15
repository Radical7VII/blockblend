"""场景 → BlockBlend 协议 payload。

依赖 mathutils（仅用于 Matrix 操作），但所有坐标转换委托给 coord.py。
测试通过 fake 对象注入，无需真实 bpy。
"""
import hashlib
import uuid
from typing import Any, Dict, List, Optional, Sequence, Tuple
from . import coord
from . import debuglog

BB_ROOT = "bb_root"


def _is_bone_empty(obj: Any) -> bool:
    """旧版 Empty 骨架不包含独立导出的辅助标记。"""
    if getattr(obj, "type", None) != 'EMPTY':
        return False
    from .exporter_hitbox import is_marker
    return not is_marker(obj)


def _is_mesh(obj: Any) -> bool:
    return getattr(obj, "type", None) == 'MESH'


def _action_of(obj: Any):
    """对象的活动 action;无 animation_data 或无 action 时返回 None。"""
    ad = getattr(obj, "animation_data", None)
    if ad is None:
        return None
    return getattr(ad, "action", None)


def _action_id_or_none(action: Any):
    """只读 action 的 blockblend_id；无则不生成（孤儿清理等场景避免副作用）。"""
    try:
        return action["blockblend_id"]
    except (KeyError, TypeError, AttributeError):
        return getattr(action, "blockblend_id", None)


def _action_id(action: Any) -> str:
    """action 的稳定标识（跨会话持久）：blockblend_id 自定义属性。

    与对象 id（_obj_id）语义一致：首次序列化时生成 uuid 写回（随 .blend
    保存），之后稳定——动画改名不影响 id，BB 端 Animation 不再删旧建新；
    反向拉取时按同一 id 复用 action（动画域双向 id 一致）。
    Blender 5.x 对 RNA 数据块禁止任意属性赋值 → item 语法写自定义属性；
    只读环境写失败时回退 action 名（幂等稳定）。
    """
    existing = _action_id_or_none(action)
    if existing:
        return str(existing)
    new_id = uuid.uuid4().hex[:16]
    try:
        action["blockblend_id"] = new_id
        return new_id
    except (TypeError, AttributeError):
        try:
            action.blockblend_id = new_id
            return new_id
        except Exception:
            return getattr(action, "name", new_id)


def prune_orphan_actions(data: Any = None) -> int:
    """清理插件管理的孤儿 action（有 blockblend_id 且无任何对象引用）。

    动画域 Blender 权威：本地删除/解除动画后，action 块残留在 data.actions；
    动画推送时一并清除，避免堆积。用户自建 action（无 blockblend_id）与
    仍有引用的共享 action 不碰。返回清理数。主线程调用（bpy 数据限制）。

    ⚠ 2026-09-06 起动作库是显式管理的动画集合，**不得再对动画库自动调用
    本函数**：非当前的动画轨道没有对象引用 = 孤儿，自动清理会把用户建的其它
    轨道整条删掉（watcher 已移除该调用）。轨道删除只走面板显式删除。
    """
    if data is None:
        try:
            import bpy
            data = bpy.data
        except Exception:
            return 0
    removed = 0
    for action in list(getattr(data, "actions", [])):
        if not _action_id_or_none(action):
            continue
        referenced = False
        for obj in getattr(data, "objects", []):
            ad = getattr(obj, "animation_data", None)
            if ad is not None and getattr(ad, "action", None) is action:
                referenced = True
                break
        if referenced:
            continue
        try:
            data.actions.remove(action)
            removed += 1
        except Exception:
            pass
    return removed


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
        if cur is not None and _is_bone_empty(cur):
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


def _safe_inverse(matrix: Any):
    """矩阵求逆，不可逆（奇异）时返回 None 而非抛 ValueError。

    父 Empty 的 scale 某轴为 0（或极小，如 1e-8）时 matrix_world 行列式
    为 0 → `.inverted()` 抛 `ValueError: matrix does not have an inverse` →
    整次序列化崩溃（用户「史山」模型实测，2026-08-18）。调用方回退到
    「父只当平移」的近似（局部 ≈ 世界），保证同步不崩、其余对象照常推。
    """
    try:
        return matrix.inverted()
    except ValueError:
        return None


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
    # 局部旋转 = 父旋转逆·子旋转（**左乘**）。
    # rel = obj_mw @ anc_mw.inverted()（右乘）得到的是「世界旋转差」R_c·R_a⁻¹，
    # 只有绕同轴时才等于局部旋转——父旋转时 BB 端显示 = R_a·(R_c·R_a⁻¹) = 共轭，
    # 绕父局部轴转（用户实测「旋转不按世界，沿局部轴」）。
    # 正确：rel = anc⁻¹ @ obj = R_a⁻¹·R_c（父旋转后应用子自身旋转）→
    # BB 显示 = R_a·(R_a⁻¹·R_c) = R_c（世界旋转）✓
    rel = _safe_inverse(anc_mw)
    if rel is None:
        # 父矩阵奇异（scale 轴为 0）：局部变换无法严格定义，回退世界变换
        #（父只当平移）。位置/尺寸照常，旋转用世界欧拉。不崩即可，奇异父
        # 下子几何本就没有确定语义。
        rel = obj_mw
    else:
        rel = rel @ obj_mw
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


def _world_offset(obj: Any, ancestor: Any) -> tuple:
    """子世界平移 − 父世界平移（不反旋转）。

    父**平移**时差值不变，可作缓存键/局部指纹；父**旋转**时 Blender 会改
    子世界坐标，差值变 → 缓存失效，重新用绝对 _model_position 组装。
    不能用 _local_matrix_parts 的 translation：那是 R⁻¹·diff，加上父绝对
    pivot 在父有旋转时得不到模型绝对坐标。
    """
    mw = getattr(obj, "matrix_world", None)
    if mw is None:
        return (0.0, 0.0, 0.0)
    t = mw.to_translation()
    if ancestor is None:
        return (float(t[0]), float(t[1]), float(t[2]))
    at = ancestor.matrix_world.to_translation()
    return (float(t[0] - at[0]), float(t[1] - at[1]), float(t[2] - at[2]))



def _apply_rot_inv(vec: Any, matrix: Any):
    """用 matrix **旋转部分**的逆作用于向量 vec（忽略平移，**不除缩放**）。

    父 Empty 有 scale 时，子世界位置差 = S_parent·R_parent·p_local（Blender
    标准 parent：子位置随父缩放移动）。BB/Bedrock 的 bone 没有 scale 字段，
    父缩放必须烘进子几何——位置差只反旋转不除缩放（R⁻¹·(S·R·p) = s·p），
    否则子 pivot 不随父缩放移动、只剩尺寸缩放：BL 缩放 empty，BB 里 cube
    各自沿自己中心缩放（用户实测，2026-08-16）。

    实现：matrix.decompose() → (loc, rot_quat, scale)，取 rot_quat 的逆。
    **不能用** matrix.inverted() 的左上 3x3：那是 S⁻¹·R⁻¹，把父缩放一起
    消掉（旧实现即此，缩放 empty 时 pivot 纹丝不动）。
    """
    try:
        _, quat, _ = matrix.decompose()
        v = quat.inverted() @ vec
        return (float(v[0]), float(v[1]), float(v[2]))
    except Exception:
        # 回退：旧路径（含缩放除法）。仅离线 fake/异常矩阵；
        # 真实 bpy 恒走 decompose。奇异矩阵 decompose 通常能成功（scale 0
        # 也返回四元数），真走到这里时 inverted() 也可能抛 → 再回退原向量。
        inv = _safe_inverse(matrix)
        if inv is None:
            return (float(vec[0]), float(vec[1]), float(vec[2]))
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

    左乘 anc⁻¹·obj（与 _local_matrix_parts 旋转路径同一约定）：父有旋转时
    右乘（obj·anc⁻¹）会先旋转再消父旋转，to_scale() 的轴序被父旋转置换
    （BL 局部 X 轴缩放 2 倍 → 误报成父旋转后的轴），2026-08-07 统一。
    """
    if ancestor is None:
        rel = obj.matrix_world
    else:
        inv = _safe_inverse(ancestor.matrix_world)
        rel = inv @ obj.matrix_world if inv is not None else obj.matrix_world
    s = rel.to_scale()
    try:
        return (s[0], s[1], s[2])
    except TypeError:
        return tuple(s)


def _world_scale(obj: Any):
    """物体世界缩放 (sx, sy, sz)，与 `obj.dimensions` 同一口径。

    Blender 的 `dimensions` = bound_box 尺寸 × `matrix_world.to_scale()`，
    而 `bound_box` 本身是局部空间原始网格角点、不含缩放。cube 的 size 走
    dimensions、origin 走 bound_box，两者必须用同一缩放口径，否则用 S 缩放
    物体后盒子尺寸变了、最小角却不动 → BB 里整体偏移（2026-08-13 修）。
    用世界缩放（非局部）：父 Empty 被缩放时 dimensions 同样含父缩放。
    取不到矩阵（离线 fake/异常对象）→ 回退 1，退化为旧行为不崩。
    """
    mw = getattr(obj, "matrix_world", None)
    if mw is None or not hasattr(mw, "to_scale"):
        return (1.0, 1.0, 1.0)
    try:
        s = mw.to_scale()
        return (float(s[0]), float(s[1]), float(s[2]))
    except Exception:
        return (1.0, 1.0, 1.0)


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
                      by_action: Dict[str, List], ignored_mesh: int) -> tuple:
    """动画输出的只读指纹(不 frame_set,无副作用)。

    覆盖所有影响 animations 输出的因素:scale/fps/时间模式/播放范围
    (scene.frame_start/end 决定 length 与 keyframe time 偏移)/action 结构
    (frame_range/use_cyclic/fcurves 的 keyframe 帧-值-插值)/绑定对象 bone_id
    /被忽略 mesh 数。任一变化(编辑 keyframe、加删 action、改循环、改 ID、
    切时间模式、改播放范围)指纹即变。纯几何变更(旋转/移动未插帧的物体)
    不影响指纹。
    """
    parts: List = [float(scale), float(fps), ignored_mesh]
    # 播放范围参与 length(跟随起始/结束帧)与 frame 模式 keyframe time 偏移
    parts.append(float(getattr(scene, "frame_start", 1) or 1))
    parts.append(float(getattr(scene, "frame_end", 250) or 250))
    for action_name in sorted(by_action):
        entries = by_action[action_name]
        action = _action_of(entries[0][0])
        if action is None:
            continue
        parts.append(action_name)
        # 动画输出 id = blockblend_id（首次生成写回）；id 变化必须失效缓存
        parts.append(_action_id(action))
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

# 懒算缓存(2026-08-16)：最近一次动画输出与其绑定结构指纹。anim_dirty=False
# 且绑定结构未变时直接复用(跳过昂贵 _anim_fingerprint 遍历 fcurve)——几何
# 编辑不再重算动画指纹。_anim_cache 是历史指纹表(完整重算命中用)，_anim_last_*
# 是「当前」快照，二者互补；_anim_cache 清空不影响 _anim_last_* 复用。
_anim_last_binding: tuple = None
_anim_last_result: tuple = None


def _anim_binding_from(by_action: Dict[str, List], scene: Any, scale: float,
                       fps: float, ignored_mesh: int) -> tuple:
    """动画绑定结构指纹（便宜，不遍历 fcurve）。

    覆盖动画输出的「结构」依赖：全局参数(scale/fps/time_mode/播放范围/
    ignored_mesh) + 每个 action 的 id/name/use_cyclic/frame_range/绑定 bone_id。
    这些都不读 keyframe（贵）——keyframe 变化由 Action depsgraph 事件置
    anim_dirty 标记，只在标脏时重算 _anim_fingerprint。增删挂动画对象/换父/
    改播放范围/time_mode/scale 这些**无 Action 事件**的动画结构变化靠本指纹
    兜底，懒算才不会漏同步。
    """
    parts: List = [
        float(scale), float(fps), ignored_mesh,
        float(getattr(scene, "frame_start", 1) or 1),
        float(getattr(scene, "frame_end", 250) or 250),
    ]
    acts: List = []
    for action_name in sorted(by_action):
        entries = by_action[action_name]
        action = _action_of(entries[0][0])
        if action is None:
            continue
        fr = getattr(action, "frame_range", None)
        acts.append((
            action_name,
            _action_id(action),
            bool(getattr(action, "use_cyclic", False)),
            tuple(float(x) for x in fr) if fr else None,
            tuple(sorted(bid for _, bid in entries)),
        ))
    parts.append(tuple(acts))
    return tuple(parts)


# 几何指纹缓存:几何(bones/cubes)未变时复用上次序列化结果,避免每 80ms
# 全量 world-matrix/局部逆矩阵运算。键 = 几何指纹(覆盖全部输出依赖),值 =
# (bones, cubes)。场景级指纹一般只有 1-2 个活跃,32 条上限足够。
_geom_cache: Dict[tuple, tuple] = {}
_GEOM_CACHE_LIMIT = 32
# 对象级输出缓存：父 bone 平移时子孙局部签名不变，复用上次局部记录再
# 加上本轮父绝对 pivot。避免 937 cube 每次重算 UV/bbox。
_part_cache: Dict[str, tuple] = {}
_PART_CACHE_LIMIT = 8192


def clear_part_cache() -> None:
    """清空对象级几何输出缓存（测试隔离 / mesh 重建后）。"""
    global _part_cache
    _part_cache = {}


def _add3(a: Sequence[float], b: Sequence[float]) -> List[float]:
    return [float(a[i]) + float(b[i]) for i in range(3)]


def _sub3(a: Sequence[float], b: Sequence[float]) -> List[float]:
    return [float(a[i]) - float(b[i]) for i in range(3)]


def _vec3(v, default=(0.0, 0.0, 0.0)) -> List[float]:
    if not v or len(v) < 3:
        return [float(default[0]), float(default[1]), float(default[2])]
    return [float(v[0]), float(v[1]), float(v[2])]



def _matrix_sig(mw: Any) -> tuple:
    """矩阵指纹:取 4x4 全部元素(真实 bpy Matrix 与测试 FakeMatrix 均支持下标)。"""
    if mw is None:
        return ()
    try:
        return tuple(float(mw[r][c]) for r in range(4) for c in range(4))
    except Exception:
        return ()


def _bbox_sig(obj: Any) -> tuple:
    """bound_box 角点签名：角点相对 pivot 的偏移（BB 坐标 min 角）。

    mesh 顶点编辑（BB 推来的非中心 pivot 角点）不改变 matrix/dims，只有
    bound_box 能捕捉 → 必须进几何指纹，否则缓存复用旧 origin，
    把 BB 的角点编辑当「无变化」漏同步。无 bound_box（离线 fake）→ ()。
    """
    bb = getattr(obj, "bound_box", None)
    if bb is None:
        return ()
    try:
        pts = [coord.to_bb_vec(v) for v in bb]
        return tuple(round(min(float(p[i]) for p in pts), 4) for i in range(3))
    except Exception:
        return ()


def _obj_sig(obj: Any) -> tuple:
    """对象级几何指纹：用**相对父 Empty 的局部**变换，不用 matrix_world。

    父 bone 平移会改所有子孙的 matrix_world。旧实现把世界矩阵进签名 →
    场景级缓存整表失效 → 937 cube 全量重算 UV/origin（挪一个部件全量卡）。
    局部签名下父移子不变，配合 _part_cache 只重算真正动过的对象。
    """
    otype = getattr(obj, "type", None)
    anc = _find_empty_ancestor(obj) if otype in ('EMPTY', 'MESH') else None
    dims = getattr(obj, "dimensions", None) if otype == 'MESH' else None
    if otype in ('EMPTY', 'MESH'):
        _, local_e, _ = _local_matrix_parts(obj, anc)
        xform = (_world_offset(obj, anc),
                 tuple(float(x) for x in local_e))
    else:
        xform = _matrix_sig(getattr(obj, "matrix_world", None))
    scl = _world_scale(obj) if otype == 'MESH' else ()
    return (
        otype,
        _obj_id(obj),
        getattr(obj, "name", ""),
        _obj_id(anc) if anc is not None else None,
        xform,
        tuple(float(v) for v in dims) if dims is not None else (),
        tuple(float(v) for v in scl) if scl else (),
        _bbox_sig(obj) if otype == 'MESH' else (),
        _uv_sig(obj) if otype == 'MESH' else (),
        (_cube_inflate(obj), _mirror_of(obj),
         bool((getattr(obj, "get", lambda *_: None)("blockblend_bb") or {}).get("mirror")))
        if otype == 'MESH' else (),
        _cube_visible(obj) if otype in ('EMPTY', 'MESH') else True,
    )



def _mirror_of(obj: Any) -> tuple:
    """镜像 cube 每轴符号（importer 写入 blockblend_mirror）；缺失 = 全 +1。"""
    m = getattr(obj, "get", lambda k, d=None: d)("blockblend_mirror")
    return tuple(float(x) for x in m) if m else (1.0, 1.0, 1.0)


def _uv_sig(obj: Any) -> tuple:
    """UV 层 / 材质名 / 纹理尺寸的轻量签名。

    直接展开全部 loop 的 uv 值：一个 cube 只有 24 个 loop，成本可忽略，
    而按「UV 层是否存在」这种粗粒度签名会漏掉真正的展开编辑。

    缓存：与 _cube_uv 同 key（id(mesh)），拖拽 bone 不改 mesh 数据 → 复用。
    材质名/纹理尺寸变化也走 depsgraph MESH 更新 → clear_uv_cache() 失效。
    """
    mesh = getattr(obj, "data", None)
    if mesh is None:
        return ()
    cache_key = id(mesh)
    cached = _uv_sig_cache.get(cache_key)
    if cached is not None:
        return cached
    layers = getattr(mesh, "uv_layers", None)
    layer = getattr(layers, "active", None) if layers is not None else None
    data = getattr(layer, "data", None) if layer is not None else None
    uvs: tuple = ()
    if data:
        try:
            uvs = tuple(
                (round(float(d.uv[0]), 6), round(float(d.uv[1]), 6))
                for d in data)
        except (TypeError, IndexError, AttributeError):
            uvs = ()
    result = (_material_name(mesh), tuple(_texture_size(obj, mesh) or ()), uvs)
    if len(_uv_sig_cache) >= _UV_CACHE_LIMIT:
        _uv_sig_cache.clear()
    _uv_sig_cache[cache_key] = result
    return result


def _scene_id(scene: Any, fallback: str) -> str:
    """场景稳定标识：优先 blockblend_id，为空自动生成 uuid 并写回（随 .blend 保存）。

    重命名场景不改变 id，避免 BB 端 sceneChanged 触发全清重建。写回只发生
    一次（值不变不写，避免多余 RNA 更新事件）。
    """
    bid = getattr(scene, "blockblend_id", "") or ""
    if bid:
        return bid
    new_id = uuid.uuid4().hex[:16]
    try:
        scene.blockblend_id = new_id
        return new_id
    except Exception:
        # 只读/异常对象：回退场景名（dict 形式等）
        return fallback


def _geom_fingerprint(objects: Any, scene_id: str, scale: float) -> tuple:
    """几何输出指纹：scene_id（进 payload）+ 缩放 + 全部相关对象的签名。

    含 max_cubes 调试限制：改限制后缓存必须失效，否则复用旧全量 payload。
    """
    return (
        scene_id,
        float(scale),
        debuglog.max_cubes(),
        tuple(_obj_sig(o) for o in objects
              if _is_mesh(o) or _is_bone_empty(o)),
    )


def _model_position(obj: Any, ancestor: Any, scale: float,
                    _visiting: set = None) -> Tuple:
    """BB 语义的模型坐标（未旋转绝对坐标，相对模型根）——pivot 字段的真实语义。

    BB 渲染公式：子显示位置 = 父世界位置 + R_parent·(oc − oc_parent)——cube.origin/
    group.origin 是**未旋转坐标系**的绝对坐标，显示时经父旋转应用。BL 端标准
    parent 下 location = oc − oc_parent（模型坐标差），world = 父世界 + R·location。

    因此序列化 pivot 必须是模型坐标 oc（递归）：oc = R⁻¹·(world − 父世界) + oc_父
    = location + oc_父；顶层（无 Empty 祖先）oc = world（根无旋转）。
    发 world（渲染位置）在父旋转下会让 BB 里对象沿 group 局部轴移动
    （BL 世界移动 Δ → BB 显示移动 R·Δ）——用户实测「BL 世界轴移动，BB 沿局部移动」。

    递归深度 = 父链长度（层级浅，无需缓存）；parent 成环时（_visiting 命中）
    回退世界位置（与旧行为一致，仅防崩溃）。
    """
    if ancestor is None:
        t, _, _ = _matrix_parts(obj)
        return t
    visiting = _visiting if _visiting is not None else set()
    if id(obj) in visiting:
        t, _, _ = _matrix_parts(obj)
        return t
    visiting.add(id(obj))
    try:
        local_t, _, _ = _local_matrix_parts(obj, ancestor)
        anc_t = _model_position(
            ancestor, _find_empty_ancestor(ancestor), scale, visiting)
        return tuple(local_t[i] + anc_t[i] for i in range(3))
    finally:
        visiting.discard(id(obj))


# UV 提取缓存（2026-08-18）：937 cube 全量序列化中 _cube_uv 占 65%。
# 拖拽 bone/移动对象不改 mesh 数据（UV 不变）→ 按 id(mesh) 缓存复用。
# mesh 被修改（UV 编辑/apply 重建）由 watcher 的 depsgraph MESH 更新事件
# 调 clear_uv_cache() 失效。上限防止大场景缓存无限膨胀。
_uv_cache: Dict[int, Any] = {}
_uv_sig_cache: Dict[int, tuple] = {}
# 上限必须覆盖大场景 cube 数（937 cube 模型之前 256 频繁 clear → UV 缓存
# 命中率低，移动 bone 全量重算 UV 97ms；2026-08-18 提到 8192 覆盖千级 cube）
_UV_CACHE_LIMIT = 8192


def clear_uv_cache() -> None:
    """清空 UV 提取/签名缓存。watcher 在 depsgraph 出现 MESH 数据块更新时调用。"""
    global _uv_cache, _uv_sig_cache
    _uv_cache = {}
    _uv_sig_cache = {}


def _material_name(mesh: Any):
    """mesh 的主材质名 → BB 纹理名。无材质槽返回 None。

    与反向 `importer._apply_material` 对称（那边按 payload 的 texture 名
    建/取材质并写进槽 0）。BB 侧按名字查 Project.textures，查不到就保持
    原纹理不动——位图不随协议传输（体积/URL 不可靠，见 README 已知限制）。
    """
    mats = getattr(mesh, "materials", None)
    if not mats:
        return None
    try:
        first = mats[0]
    except (IndexError, TypeError):
        return None
    name = getattr(first, "name", None)
    return name or None


def _texture_size(obj: Any, mesh: Any):
    """UV 归一化用的纹理像素尺寸 [w, h]，取不到返回 None。

    优先级：
    1. 材质里的图像纹理节点尺寸——用户在 Blender 里真的指定了贴图，这是
       最权威也最「原生」的来源（改图换图自动跟随）。
    2. `blockblend_texture_size` 自定义属性——BB→BL 导入时记下的原始尺寸。
       没有它的话，BB 建的模型经 Blender 转一圈再推回去就会因为拿不到尺寸
       而丢掉整个 UV（Blender 侧材质只有名字、没有图）。
    3. 都没有 → None：正向发 uv=null，接收端据此完全不碰 BB 的面数据。
    """
    mats = getattr(mesh, "materials", None)
    if mats:
        try:
            mat = mats[0]
        except (IndexError, TypeError):
            mat = None
        node_tree = getattr(mat, "node_tree", None) if mat is not None else None
        for node in getattr(node_tree, "nodes", None) or []:
            img = getattr(node, "image", None)
            size = getattr(img, "size", None) if img is not None else None
            try:
                if size is not None and int(size[0]) > 0 and int(size[1]) > 0:
                    return [int(size[0]), int(size[1])]
            except (TypeError, IndexError, ValueError):
                continue
    try:
        stored = obj["blockblend_texture_size"]
        if stored is not None and int(stored[0]) > 0 and int(stored[1]) > 0:
            return [int(stored[0]), int(stored[1])]
    except (KeyError, TypeError, IndexError, ValueError):
        pass
    return None


def _cube_uv(obj: Any, mesh: Any, tex_size):
    """Blender UV 层 → BB 每面 UV 矩形 + rotation。取不到返回 None。

    只有 uv 为 None 时接收端才会跳过面更新，所以「没有 UV 层」与「UV 全零」
    必须区分：前者返回 None（保留 BB 现状），后者是真实数据照发。

    面的归属靠**局部法线**判定而非面序号：用户自建的 Blender cube（Add >
    Mesh > Cube）面序/环序与 importer 建的网格完全不同，按下标取面必错。
    角点归属靠顶点在 BB 空间的极值位判定，再交给 coord.solve_face_uv 反解
    矩形与 rotation（importer 写 UV 的严格逆）。

    性能缓存（2026-08-18）：937 cube 模型全量序列化 197ms 中 _cube_uv 占
    127ms。拖拽 bone / 移动对象不改 mesh 数据（UV 不变）→ 提取结果按
    id(mesh) 缓存复用。mesh 被修改（UV 编辑 / apply 重建新 mesh.data）由
    watcher 的 depsgraph MESH 更新事件调 clear_uv_cache() 失效。
    """
    if tex_size is None:
        return None
    cache_key = id(mesh)
    cached = _uv_cache.get(cache_key)
    if cached is not None:
        return cached
    layers = getattr(mesh, "uv_layers", None)
    layer = getattr(layers, "active", None) if layers is not None else None
    data = getattr(layer, "data", None) if layer is not None else None
    polys = getattr(mesh, "polygons", None)
    verts = getattr(mesh, "vertices", None)
    if not data or not polys or not verts:
        return None
    w, h = float(tex_size[0]), float(tex_size[1])
    if w <= 0 or h <= 0:
        return None
    # 非盒子网格守卫：只有严格 6 面且每面法线轴对齐的 mesh 才是 Bedrock cube。
    # 三角化（12 tris）/倒角/细分/多岛网格按法线归类会互相覆盖（out[side] 被
    # 最后一个面顶掉）、三角面 3 角解不出矩形——与其发错 UV 污染 BB 已展好的
    # 面，不如返回 None（接收端据此完全不碰面数据）。
    # 法线取绝对值最大轴并验证其余轴≈0：斜面的 UV 没有正确映射。
    if len(polys) != 6:
        return None
    for poly in polys:
        n = getattr(poly, "normal", None)
        if n is None:
            return None
        nabs = [abs(float(n[0])), abs(float(n[1])), abs(float(n[2]))]
        if max(nabs) < 1 - 1e-6:
            return None
    # 顶点局部坐标 → BB 轴，取包围盒极值用于判定「角点在哪一端」
    bb_co = []
    for v in verts:
        co = getattr(v, "co", None)
        if co is None:
            return None
        bb_co.append(coord.to_bb_vec(co))
    if not bb_co:
        return None
    mins = [min(c[i] for c in bb_co) for i in range(3)]
    maxs = [max(c[i] for c in bb_co) for i in range(3)]

    out: Dict[str, Any] = {}
    for poly in polys:
        normal = getattr(poly, "normal", None)
        if normal is None:
            continue
        side = coord.face_from_local_normal(normal)
        loops = list(getattr(poly, "loop_indices", []) or [])
        pverts = list(getattr(poly, "vertices", []) or [])
        if len(loops) != len(pverts) or not loops:
            continue
        corners = []
        for li, vi in zip(loops, pverts):
            if vi >= len(bb_co) or li >= len(data):
                corners = []
                break
            c = bb_co[vi]
            # 极值位：离 max 更近记 1，离 min 更近记 0（退化轴恒 0）
            bits = tuple(
                1 if (maxs[i] - mins[i]) > 1e-9 and abs(c[i] - maxs[i]) < abs(c[i] - mins[i])
                else 0
                for i in range(3))
            uv = getattr(data[li], "uv", None)
            if uv is None:
                corners = []
                break
            corners.append((bits, coord.bl_uv_to_bb(uv[0], uv[1], w, h)))
        if not corners:
            continue
        rect, rot = coord.solve_face_uv(side, corners)
        # 未展的面：4 角 UV 全同值 → rect 面积 0。跳过它（不放进 out →
        # 接收端把该面 disabled），而不是发一个 0 面积矩形让 BB 端当 autouv
        # 默认展开——「用户没展的面」语义就是不可见纹理。
        if (rect[2] - rect[0]) < 1e-6 and (rect[3] - rect[1]) < 1e-6:
            continue
        entry: Dict[str, Any] = {"uv": [float(x) for x in rect]}
        if rot:
            entry["rotation"] = int(rot)
        out[side] = entry
    result = out or None
    if len(_uv_cache) >= _UV_CACHE_LIMIT:
        _uv_cache.clear()
    _uv_cache[cache_key] = result
    return result


def _cube_inflate(obj: Any) -> float:
    """Bedrock 的 inflate（盒子沿法线整体外扩的像素数）。

    做盔甲层/外套层的标准手法：同一盒子外扩 n 像素套在本体外面。此前正向
    恒发 0，Bedrock 这项能力在 Blender 侧完全没有入口；现在读对象自定义
    属性 `blockblend_inflate`（N 面板可改，随 .blend 保存），反向导入时同样
    写回该属性，round-trip 不丢。取不到/非数值 → 0（旧行为）。
    """
    try:
        return float(obj["blockblend_inflate"])
    except (KeyError, TypeError, ValueError):
        return 0.0


def _cube_visible(obj: Any) -> bool:
    """对象在 Blender 里是否可见 → BB cube 的 visibility。

    同时看两个原生开关：`hide_get()` 是大纲里的眼睛（按 H 隐藏走这条，最
    高频），`hide_viewport` 是显示器图标（随 .blend 保存）。任一为真即视为
    隐藏——「我在 Blender 里把它藏了，Blockbench 里也该藏起来」。
    hide_get() 依赖 view layer，离线/异常环境取不到就只看 hide_viewport。
    """
    hidden = bool(getattr(obj, "hide_viewport", False))
    get = getattr(obj, "get", None)
    if get is not None and get("blockblend_group_hidden"):
        stored_visibility = get("blockblend_bb", {}).get("visibility", True)
        return not hidden and bool(get("blockblend_group_saved_eye", stored_visibility))
    try:
        hidden = hidden or bool(obj.hide_get())
    except Exception:
        pass
    return not hidden


def _dedupe_ids(objects: Any) -> None:
    """场景内 blockblend_id 去重：重复者重新生成 uuid 写回。

    Shift+D 复制对象会复制自定义属性，两个对象共享同一个持久 id。id 是
    payload/指纹/增量 diff 的键（object_fingerprints 用 `c:<id>`），同 id
    互相遮蔽 → 编辑被遮蔽对象不推送、BB 端两个 cube 也分不清。给后出现的
    对象分配新 id（先出现的保留，保证既有同步关系不破坏）。
    """
    seen: set = set()
    for obj in objects:
        if not (_is_mesh(obj) or _is_bone_empty(obj)):
            continue
        bid = getattr(obj, "blockblend_id", None)
        if not bid:
            continue  # 无 id 的由 _obj_id 首次生成，天然唯一
        if bid in seen:
            _regenerate_id(obj)
        else:
            seen.add(bid)


def _regenerate_id(obj: Any) -> None:
    new_id = uuid.uuid4().hex[:16]
    try:
        if getattr(obj, "blockblend_id", None) != new_id:
            obj.blockblend_id = new_id
    except Exception:
        pass  # 只读/异常对象：本次序列化可能仍重复，下轮再试


def _serialize_bones_cubes(objects: Any, scale: float):
    """序列化几何。UV/尺寸按对象缓存；pivot/origin 每帧用世界坐标组装。

    指纹与 _obj_sig 用相对父的世界轴偏移，父平移不重提 UV。发出的仍是
    BB 需要的模型绝对坐标。
    """

    global _part_cache
    bones: List[Dict[str, Any]] = [{
        "id": BB_ROOT, "name": BB_ROOT, "parent": None,
        "pivot": [0.0, 0.0, 0.0], "rotation": [0.0, 0.0, 0.0],
    }]
    cubes: List[Dict[str, Any]] = []
    abs_pivots: Dict[str, List[float]] = {BB_ROOT: [0.0, 0.0, 0.0]}

    bone_locals: List[Dict[str, Any]] = []
    for obj in objects:
        if not _is_bone_empty(obj):
            continue
        parent_empty = _find_empty_ancestor(obj)
        parent_id = _obj_id(parent_empty) if parent_empty is not None else BB_ROOT
        bid = _obj_id(obj)
        sig = _obj_sig(obj)
        key = f"b:{bid}"
        cached = _part_cache.get(key)
        if cached is not None and cached[0] == sig:
            rec = cached[1]
        else:
            _, e, _ = _local_matrix_parts(obj, parent_empty)
            rec = {
                "id": bid, "name": obj.name, "parent": parent_id,
                "rotation": coord.rotation_from_xzy_euler(e),
                "visibility": _cube_visible(obj),
            }
            if len(_part_cache) >= _PART_CACHE_LIMIT:
                _part_cache.clear()
            _part_cache[key] = (sig, rec)
        wt = _model_position(obj, parent_empty, scale)
        rec = dict(rec)
        rec["pivot"] = coord.pivot_from_translation(wt, scale)
        abs_pivots[bid] = rec["pivot"]
        bones.append(rec)


    max_cubes = debuglog.max_cubes()
    for obj in objects:
        if not _is_mesh(obj):
            continue
        if max_cubes is not None and len(cubes) >= max_cubes:
            debuglog.log(f"[BL→BB] 调试限制：只同步前 {max_cubes} 个 cube，跳过 {obj.name}")
            break
        bone_empty = _find_empty_ancestor(obj)
        bone_id = _obj_id(bone_empty) if bone_empty is not None else BB_ROOT
        cid = _obj_id(obj)
        sig = _obj_sig(obj)
        key = f"c:{cid}"
        cached = _part_cache.get(key)
        if cached is not None and cached[0] == sig:
            rec = cached[1]
        else:
            d = tuple(obj.dimensions)
            _, e, _ = _local_matrix_parts(obj, bone_empty)
            rot = coord.rotation_from_xzy_euler(e)
            size = coord.cube_size_from_dims(d, scale)
            mirror = obj.get("blockblend_mirror")
            if mirror:
                size = [size[i] * float(mirror[i]) for i in range(3)]
            mesh = getattr(obj, "data", None)
            tex_name = _material_name(mesh)
            tex_size = _texture_size(obj, mesh)
            uv = _cube_uv(obj, mesh, tex_size)
            rec = {
                "id": cid, "name": obj.name, "bone": bone_id,
                "size": size,
                "rotation": rot, "inflate": _cube_inflate(obj),
                "uv": uv,
                "texture": tex_name,
                "texture_size": tex_size if uv is not None else None,
                "visibility": _cube_visible(obj),
                "mirror": list(mirror) if mirror else None,
            }
            if len(_part_cache) >= _PART_CACHE_LIMIT:
                _part_cache.clear()
            _part_cache[key] = (sig, rec)
        wt = _model_position(obj, bone_empty, scale)
        pivot = coord.pivot_from_translation(wt, scale)
        size = rec["size"]
        bb = getattr(obj, "bound_box", None)
        if bb is not None:
            try:
                origin = coord.cube_origin_from_bbox(
                    bb, pivot, scale, _world_scale(obj), rec.get("mirror"))
            except Exception:
                origin = coord.cube_origin_from_pivot_size(pivot, size)
        else:
            origin = coord.cube_origin_from_pivot_size(pivot, size)
        out = {k: rec[k] for k in rec if k != "mirror"}
        out["pivot"] = pivot
        out["origin"] = origin

        cubes.append(out)
    return bones, cubes



def serialize_animations(scene: Any, scale: float = 16.0,
                         anim_dirty: bool = True) -> tuple:
    """序列化场景中 Empty 的动画为 animations 数组。

    采样式导出(mcblend 同款):
    1. 按 action 名分组(共享 action 合并为一个 animation)。
    2. rest pose:frame_set(首帧−1)采样每个 Empty 的局部变换(动画开始前静止)。
    3. 逐 keyframe 帧 frame_set 重采样,相对 rest 算 delta,套 [-x,z,y] 映射。
    4. 通道独立帧集:每个通道只输出该通道有 keyframe 的帧(spec §4.3)。
    时间 = (frame−1)/fps 秒。

    返回 (animations_list, ignored_mesh_count)。
    """
    if isinstance(scene, dict):
        return [], 0
    global _anim_last_binding, _anim_last_result
    objects = getattr(scene, "objects", [])
    fps = coord.effective_fps(scene)

    # 按 action 名分组:action -> [(obj, bone_id), ...]
    by_action: Dict[str, List] = {}
    ignored_mesh = 0
    for obj in objects:
        action = _action_of(obj)
        if action is None:
            continue
        if not _is_bone_empty(obj):
            if _is_mesh(obj):
                ignored_mesh += 1
            continue
        by_action.setdefault(action.name, []).append((obj, _obj_id(obj)))

    # 懒算(2026-08-16)：动画未标脏且绑定结构没变 → 动画输出一定没变，直接
    # 复用上次结果，连昂贵指纹都不算——几何编辑(移动 cube)不遍历 fcurve。
    # keyframe 变化由 Action depsgraph 事件置 anim_dirty；无 Action 事件的
    # 结构变化(增删挂动画对象/换父/改播放范围/time_mode/scale)由
    # _anim_binding_from 兜底，懒算才不会漏。
    binding = _anim_binding_from(by_action, scene, scale, fps, ignored_mesh)
    if (not anim_dirty) and binding == _anim_last_binding \
            and _anim_last_result is not None:
        return _anim_last_result

    if not by_action:
        result = ([], ignored_mesh)
        _anim_last_binding, _anim_last_result = binding, result
        return result

    # 指纹缓存:动画结构未变时复用上次采样结果,避免 frame_set 打断交互
    fp = _anim_fingerprint(scene, scale, fps, by_action, ignored_mesh)
    cached = _anim_cache.get(fp)
    if cached is not None:
        _anim_last_binding, _anim_last_result = binding, cached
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
            #
            # 帧 0 边界:first=0 时 rest_frame 被 clamp 到 0(不能取 −1),此时
            # rest 采样落在首 keyframe 帧本身。干净状态下自洽——fcurve 默认
            # constant extrapolation,帧 0 keyframe 值即静止值,且打 keyframe
            # 总是记录对象当前变换,BB 端静态 pose 与之一致。仅当用户改动了
            # 对象但不重新打 keyframe(脏状态)时,rest 会取到旧动画值而非
            # 当前变换,导致 delta 相对错误基准计算;该反模式本身就会让几何
            # 快照(pivot/rotation 取当前变换)与动画(取 keyframe)不一致,
            # 属输入脏数据而非映射错误。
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
                        t = coord.frame_to_time(f, fps)
                        chans[channel].append({
                            "time": round(t, 4),
                            "value": [round(v, 4) for v in val],
                            "interpolation": interp,
                        })
                bones_out[bid] = chans

            use_cyclic = bool(getattr(action, "use_cyclic", False))
            # 播放长度对齐 mcblend：(frame_end − 1) / fps
            hi = float(getattr(scene, "frame_end", 250) or 250)
            length = coord.animation_length(hi, fps)
            animations.append({
                "id": _action_id(action),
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
    _anim_last_binding, _anim_last_result = binding, result
    return result


def serialize_scene(scene: Any, scale: float = 16.0,
                    return_ignored: bool = False,
                    anim_dirty: bool = True):
    """序列化一个 Blender 场景为 BlockBlend payload（全量：几何 + 动画）。

    scale 为 Blender 米 → Blockbench 像素的换算系数，默认 16（1m=16px=1 格）。
    所有坐标（pivot、size、origin）在序列化时统一乘入 scale，接收端无需再乘。

    动画时间一律秒（mcblend：帧 1 = 0s）。

    return_ignored=True 时返回 (payload, ignored_mesh)——watcher 面板警告
    需要 ignored 计数，单独再调 serialize_animations 会重复算动画指纹
    （_anim_fingerprint 遍历全部 fcurve），大动画时每次推送多一份开销。

    scene 预期有 .objects（可迭代）与 .name；兼容 dict 形式 {"objects":[...], "name":...}。
    """
    if isinstance(scene, dict):
        objects = scene["objects"]
        scene_name = scene.get("name", "untitled")
        scene_id = scene.get("blockblend_id", "") or scene_name
    else:
        objects = scene.objects
        scene_name = getattr(scene, "name", "untitled")
        scene_id = _scene_id(scene, scene_name)

    # Shift+D 复制对象会一并复制 blockblend_id 自定义属性 → 两个对象同 id，
    # object_fingerprints 以 id 为键互相遮蔽 → 编辑被遮蔽对象时 to_incremental
    # 判「无变化」→ 静默漏推（2026-08-13 审计发现）。必须在指纹缓存**之前**
    # 重生成：写回新 id 后 _geom_fingerprint 键自然变化，缓存自动失效，不会
    # 复用含重复 id 的旧 payload。
    _dedupe_ids(objects)

    # 几何指纹缓存：未变化时复用上次 bones/cubes，跳过矩阵/逆矩阵重算。
    # 键含稳定 scene_id 而非场景名：重命名不失效缓存、不触发 BB 全清重建
    fp = _geom_fingerprint(objects, scene_id, scale)
    cached = _geom_cache.get(fp)
    if cached is not None:
        bones, cubes = (list(x) for x in cached)
    else:
        bones, cubes = _serialize_bones_cubes(objects, scale)
        if len(_geom_cache) >= _GEOM_CACHE_LIMIT:
            _geom_cache.clear()
        _geom_cache[fp] = (bones, cubes)

    animations, ignored_mesh = serialize_animations(
        scene, scale, anim_dirty=anim_dirty)
    payload = {
        "protocol": "blockblend",
        "version": 3,
        "source": "blender",
        "scene_id": scene_id,
        "scale": float(scale),
        "bones": bones,
        "cubes": cubes,
        "animations": animations,
    }
    if return_ignored:
        return payload, ignored_mesh
    return payload


def object_fingerprints(payload: Dict) -> Dict[str, str]:
    """全量 payload → per-object 指纹。pivot/origin 用相对父的局部值。

    父 bone 平移会改所有子孙的绝对 pivot/origin；若指纹用绝对值，增量会
    把整棵子树当「变化」全量 POST。局部指纹下只发真正动过的对象；BB 端
    对未进 payload 的子孙按 bone 平移 delta 跟随。
    """
    abs_p: Dict[str, List[float]] = {BB_ROOT: [0.0, 0.0, 0.0]}
    for b in payload.get("bones") or []:
        abs_p[b["id"]] = _vec3(b.get("pivot"))
    fps: Dict[str, str] = {}
    for b in payload.get("bones") or []:
        parent = b.get("parent") or BB_ROOT
        local = _sub3(_vec3(b.get("pivot")), abs_p.get(parent, [0.0, 0.0, 0.0]))
        geometry = _stable_hash(f"bone|{b.get('name')}|{parent}|{local}|{b.get('rotation')}")
        marker_sig = _stable_hash(str(b['locators'])) if 'locators' in b else ''
        fps[f"b:{b['id']}"] = f"{geometry}:{b.get('visibility', True) is not False}:{marker_sig}"
    for c in payload.get("cubes") or []:
        parent = c.get("bone") or BB_ROOT
        pp = abs_p.get(parent, [0.0, 0.0, 0.0])
        local_o = _sub3(_vec3(c.get("origin")), pp)
        local_pv = _sub3(_vec3(c.get("pivot")), pp)
        fps[f"c:{c['id']}"] = _stable_hash(
            f"cube|{c.get('name')}|{parent}|{local_o}|{c.get('size')}|"
            f"{local_pv}|{c.get('rotation')}|{c.get('inflate')}|{c.get('mirror') is True}|{c.get('uv')}|"
            f"{c.get('texture')}|{c.get('texture_size')}|{c.get('visibility')}")
    for m in payload.get("meshes") or []:
        parent = m.get("bone") or BB_ROOT
        pp = abs_p.get(parent, [0.0, 0.0, 0.0])
        local_pv = _sub3(_vec3(m.get("pivot")), pp)
        fps[f"m:{m['id']}"] = _stable_hash(
            f"mesh|{m.get('name')}|{parent}|{local_pv}|{m.get('rotation')}|"
            f"{m.get('vertices')}|{m.get('faces')}|{m.get('seams')}|"
            f"{m.get('shading')}|{m.get('visibility')}")
    for a in payload.get("animations") or []:
        fps[f"a:{a['id']}"] = _stable_hash(
            str(a))
    return fps



def _stable_hash(s: str) -> str:
    """稳定字符串 hash：增量 diff 用（不要求密码学强度，碰撞只造成多余推送）。"""
    return hashlib.md5(s.encode('utf-8')).hexdigest()[:16]


def to_incremental(payload: Dict,
                   prev_fps: Optional[Dict[str, str]] = None):
    """全量 payload → 增量 payload + 新指纹表（BL→BB 增量同步）。

    - prev_fps 为空（首推/重载/场景切换）→ 全量快照（不带 deleted，
      接收端按差集删除，旧行为）。
    - 增量 → 只含变化的 bones/cubes/animations + deleted（显式删除列表，
      接收端只删列表内 id，不差集）。

    与 BB 端 serializeIncremental（blockbench_plugin/snapshot.ts）同构：
    指纹对比 → 变化对象 + deleted；全量/增量语义由 deleted 字段存在与否区分。
    纯函数，不读 bpy；watcher 先全量序列化一次再转换，避免重复采样。
    """
    curr_fps = object_fingerprints(payload)
    if prev_fps is None:
        return payload, curr_fps

    def _changed(prefix: str, items: List[Dict]) -> List[Dict]:
        return [x for x in items
                if curr_fps.get(f"{prefix}:{x['id']}") != prev_fps.get(f"{prefix}:{x['id']}")]
    inc = dict(payload)
    inc["bones"] = _changed("b", payload.get("bones") or [])
    inc["cubes"] = _changed("c", payload.get("cubes") or [])
    # BB stores absolute model pivots. A moved ancestor requires the current
    # descendant coordinates too, even if their relative fingerprints match.
    # Visibility and locator edits don't change descendant transforms.
    affected = set()
    changed_bones = {b["id"] for b in inc["bones"]}
    for bid in changed_bones:
        key = f"b:{bid}"
        if curr_fps[key].partition(":")[0] != prev_fps.get(key, "").partition(":")[0]:
            affected.add(bid)
    bones = payload.get("bones") or []
    while True:
        expanded = affected | {b["id"] for b in bones if b.get("parent") in affected}
        if expanded == affected:
            break
        affected = expanded
    inc["bones"] = [b for b in bones if b["id"] in affected or b["id"] in changed_bones]
    changed_cubes = {c["id"] for c in inc["cubes"]}
    inc["cubes"] = [c for c in payload.get("cubes") or []
                    if c["id"] in changed_cubes or c.get("bone") in affected]
    inc["meshes"] = [m for m in payload.get("meshes") or []
                     if curr_fps.get(f"m:{m['id']}") != prev_fps.get(f"m:{m['id']}")
                     or m.get("bone") in affected]
    inc["animations"] = _changed("a", payload.get("animations") or [])
    # 上次有、当前没有的对象 → 显式删除（去前缀，与 BB 端 slice(2) 一致）
    inc["deleted"] = [k[2:] for k in prev_fps if k not in curr_fps]
    if any(k.startswith("m:") for k in prev_fps):
        inc["version"] = 4
    return inc, curr_fps
