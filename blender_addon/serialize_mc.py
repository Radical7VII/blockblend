"""导入的 armature/cube → Blockbench 几何与动画快照。

骨骼沿父链还原未旋转模型 pivot；cube 使用 bone rest pivot、parent inverse
和固定尾长补偿。旋转映射 XZY → BB，几何来自当前网格与对象变换。
统一骨架缩放烘焙进几何，整体位置/旋转由合成父组表示。

保留导入 UV/材质元数据；mcblend 严格 cube 会反向导出当前 Blender UV，
无法可靠识别的 UV 安全保留 Blockbench 原值。
动画按相对 rest 的局部变换导出，必要时按场景帧率采样。
具体约定与实测边界见 docs/specs/2026-09-12-confirm-sync-audit.md。
"""
import hashlib
import math
import re
import uuid
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from . import anim_bake, cube_render
from .coord import animation_length, effective_fps, frame_to_time, rotation_delta_near
from .jsonimport import BONE_TAIL_LENGTH
from .serializer import _cube_visible  # 可见性判据，与 watcher 轮询共用

BB_ROOT = "bb_root"


def _stable_id(name: str, prefix: str) -> str:
    """按对象名稳定 id：同一场景重复序列化 id 不变（BB 端复用/对账）。"""
    return prefix + hashlib.sha1(name.encode("utf-8")).hexdigest()[:12]


def _scene_id(scene: Any) -> str:
    name = getattr(scene, "name", "untitled")
    bid = getattr(scene, "blockblend_id", "") or ""
    if bid:
        return bid
    from .serializer import _scene_id as stable_scene_id
    return stable_scene_id(scene, name)


def _as_dict(v: Any) -> Any:
    """Blender dict 自定义属性（IDPropertyGroup）→ 嵌套 Python dict。

    jsonimport 用 `obj["blockblend_bb"] = {...}` 存 dict，Blender 包装成
    IDPropertyGroup：`isinstance(x, dict)` 为假，序列化要显式转回。
    fake（纯 dict）原样返回。
    """
    if hasattr(v, "to_dict"):
        return v.to_dict()
    if isinstance(v, dict):
        return v
    try:
        return dict(v)
    except Exception:
        return v


def _sync_bone_identity(arm, stored):
    """Persist identity on bones so rename/duplicate/add keeps valid references."""
    if not hasattr(arm, "__setitem__"):
        return stored  # read-only/offline fixtures
    by_id = {v['id']: v for v in stored.values() if isinstance(v, dict) and v.get('id')}
    result, seen = {}, set()
    for b in _bones_of(arm):
        bid = b.get("blockblend_id")
        metadata = dict(by_id.get(bid) or stored.get(b.name) or {})
        bid = bid or metadata.get("id") or "b" + uuid.uuid4().hex
        if bid in seen:
            bid = "b" + uuid.uuid4().hex
        seen.add(bid)
        if b.get("blockblend_id") != bid:
            b["blockblend_id"] = bid
        metadata["id"] = bid
        result[b.name] = metadata
    if result != stored:
        arm["blockblend_bb_bones"] = result
    return result


def _dedupe_cube_identity(objects, arm):
    seen = set()
    for o in objects:
        if getattr(o, "type", None) != 'MESH':
            continue
        parent = getattr(o, "parent", None)
        if parent is not arm and parent is not None:
            continue
        if not hasattr(o, "__setitem__"):
            continue  # read-only/offline fixtures
        metadata = _as_dict(o.get("blockblend_bb"))
        if not metadata or (metadata.get('native') and parent is None):
            continue
        bid = metadata.get("id")
        if not bid or bid in seen:
            metadata = dict(metadata, id="c" + uuid.uuid4().hex)
            o["blockblend_bb"] = metadata
        seen.add(metadata["id"])


def _empty_payload(scene: Any, scale: float) -> Dict[str, Any]:
    return {
        "protocol": "blockblend", "version": 3, "source": "blender",
        "scene_id": _scene_id(scene), "scale": float(scale),
        "bones": [{"id": BB_ROOT, "name": BB_ROOT, "parent": None,
                   "pivot": [0.0, 0.0, 0.0], "rotation": [0.0, 0.0, 0.0]}],
        "cubes": [], "animations": [],
    }


# ── 反推纯函数（jsonimport 构建的逆，离线可测）────────────────────


def _pivot_from_bl(loc: Any, centered_grid: bool = True) -> List[float]:
    """BONE 空间位置（BL 坐标，相对 bone head）→ BB 内部 pivot（相对 bone）。

    导入时 obj.location = _mc_vec(pivot_geo)，pivot_geo = 内部 pivot 翻 X；
    故内部 pivot = (−loc.x·16, loc.z·16, loc.y·16)。

    **注意**：cube 的 loc 含 jsonimport 校正残留（bone-local Y −0.3），调用
    方（cube 反推）必须先补回 BONE_TAIL_LENGTH；bone 用 head_local 无残留。

    centered_grid=False（F2.6，2026-08-23）：源工程是角点原点（Java，
    0..16），导入时 loader 已对 X/Z −8 居中——反推对称 +8 回 BB 内部
    （Y 是垂直轴不动，与 loader._center_offset 互逆）。
    """
    p = [-float(loc[0]) * 16.0, float(loc[2]) * 16.0, float(loc[1]) * 16.0]
    if not centered_grid:
        p[0] += 8.0
        p[2] += 8.0
    return p


def _rotation_from_euler_xzy(e: Any) -> List[float]:
    """Euler('XZY') 分量（弧度）→ BB 内部 rotation（度）。

    jsonimport _mc_rotation(r) = (rad(r.x), rad(r.z), −rad(r.y))（XZY 序），
    geometry rotation = 内部 rotation 翻 X/Y；反推得内部 = (−deg(E.x),
    deg(E.z), deg(E.y))。
    """
    return [-math.degrees(float(e[0])), math.degrees(float(e[2])),
            math.degrees(float(e[1]))]


def _mat_inv(m: Any) -> Any:
    """4x4 矩阵求逆：mathutils.Matrix（真实 bpy）或 numpy（离线 fake）。"""
    if hasattr(m, "inverted"):
        try:
            return m.inverted()
        except Exception:
            return None
    try:
        return np.linalg.inv(np.asarray(m, dtype=float))
    except Exception:
        return None


def _mat_to_euler_xzy(m: Any) -> Optional[Tuple[float, float, float]]:
    """4x4 矩阵 → Euler('XZY') 分量（弧度）。

    真实 bpy 的 mathutils.Matrix 有 .to_euler；离线 fake（numpy/list）走
    解析公式：M = Rx(ax) @ Rz(az) @ Ry(ay)（Blender intrinsic 序）。
    万向锁（cz≈0）时不可靠，返回 None 让调用方回退存值。
    """
    if hasattr(m, "to_euler"):
        e = m.to_euler("XZY")
        return (float(e[0]), float(e[1]), float(e[2]))
    try:
        M = np.asarray(m, dtype=float)
        cz = math.sqrt(M[0][0] ** 2 + M[0][2] ** 2)
        if cz < 1e-9:
            return None
        az = math.atan2(-M[0][1], cz)
        ay = math.atan2(M[0][2], M[0][0])
        ax = math.atan2(M[2][1], M[1][1])
        return (ax, az, ay)
    except Exception:
        return None


def _size_origin_from_verts(verts: List[Any], scale: Any,
                            pivot_bl: List[float], sign: List[int],
                            inflate: float) -> Tuple[List[float], List[float]]:
    """8 顶点（obj 局部，BL 序）→ (size, origin)（BB 内部，相对 bone）。

    verts 已含导入时的 set_size + translate；obj.scale 缩放烘进尺寸。
    顶点范围含 inflate 对称膨胀（每轴 +2·inflate），反推时扣除。符号沿用
    存值（负 size = 镜像 cube）。origin = pivot + 盒中心(模型坐标) − size/2。
    """
    P = np.asarray(verts, dtype=float) * np.asarray(scale, dtype=float)
    mn, mx = P.min(axis=0), P.max(axis=0)
    rng = mx - mn
    # BB expands the signed half-size. Reverse the absolute extent taken
    # when constructing outward-facing vertices *before* removing inflate.
    size = [float(sign[i] * rng[axis] * 16.0 - 2.0 * inflate)
            for i, axis in enumerate((0, 2, 1))]
    center = (mn + mx) / 2.0
    # 盒中心（模型内部，相对 bone）= 翻 X(mc_vec⁻¹(center))：x 轴翻号
    c_model = [-float(center[0]) * 16.0, float(center[2]) * 16.0,
               float(center[1]) * 16.0]
    origin = [pivot_bl[i] + c_model[i] - size[i] / 2.0 for i in range(3)]
    return size, origin


def bone_tail_offset(arm: Any, bone_name: str) -> float:
    """Actual Blender BONE-parent tail offset for ``bone_name``.

    Blender attaches BONE-parented children at ``T(0, bone.length, 0)`` along
    the bone's local Y axis unless ``bone.use_relative_parent`` is enabled
    (offset 0). Falls back to ``BONE_TAIL_LENGTH`` for offline fakes or
    unknown bones.
    """
    if not bone_name or arm is None:
        return BONE_TAIL_LENGTH
    try:
        bones = _bones_of(arm)
    except Exception:
        return BONE_TAIL_LENGTH
    target = None
    if hasattr(bones, "get"):
        try:
            target = bones.get(bone_name)
        except Exception:
            target = None
    if target is None:
        for b in bones or ():
            if getattr(b, "name", None) == bone_name:
                target = b
                break
    if target is None:
        return BONE_TAIL_LENGTH
    if bool(getattr(target, "use_relative_parent", False)):
        return 0.0
    length = getattr(target, "length", None)
    if length is not None:
        try:
            val = float(length)
            if math.isfinite(val):
                return val
        except (TypeError, ValueError):
            pass
    head = getattr(target, "head_local", None)
    if head is None:
        head = getattr(target, "head", None)
    tail = getattr(target, "tail_local", None)
    if tail is None:
        tail = getattr(target, "tail", None)
    if head is not None and tail is not None:
        try:
            dx = float(tail[0]) - float(head[0])
            dy = float(tail[1]) - float(head[1])
            dz = float(tail[2]) - float(head[2])
            return math.sqrt(dx * dx + dy * dy + dz * dz)
        except Exception:
            pass
    return BONE_TAIL_LENGTH


def get_cube_inflate(obj: Any) -> float:
    """Read cube inflate from active mcblend metadata, falling back to legacy prop."""
    if obj is None:
        return 0.0
    try:
        raw = obj.get("blockblend_bb") if hasattr(obj, "get") else None
    except Exception:
        raw = None
    sv = _as_dict(raw) if raw is not None else None
    if isinstance(sv, dict) and sv.get("inflate") is not None:
        try:
            return float(sv["inflate"])
        except (TypeError, ValueError):
            pass
    try:
        return float(obj["blockblend_inflate"])
    except Exception:
        try:
            return float(obj.get("blockblend_inflate", 0.0))
        except Exception:
            return 0.0


def set_cube_inflate(obj: Any, value: float) -> bool:
    """Update cube inflate metadata and adjust cube vertices so Blender matches BB 1:1."""
    if obj is None:
        return False
    new_val = float(value)
    old_val = get_cube_inflate(obj)
    delta = new_val - old_val
    try:
        raw = obj.get("blockblend_bb") if hasattr(obj, "get") else None
    except Exception:
        raw = None
    sv = _as_dict(raw) if raw is not None else None
    if isinstance(sv, dict):
        updated = dict(sv)
        updated["inflate"] = new_val
        obj["blockblend_bb"] = updated
    obj["blockblend_inflate"] = new_val
    if abs(delta) > 1e-9:
        data = getattr(obj, "data", None)
        verts = getattr(data, "vertices", None)
        if verts is not None and len(verts) == 8:
            coords = [tuple(float(c) for c in v.co) for v in verts]
            mins = [min(p[ax] for p in coords) for ax in range(3)]
            maxs = [max(p[ax] for p in coords) for ax in range(3)]
            center = [(mins[ax] + maxs[ax]) / 2.0 for ax in range(3)]
            shift = delta / 16.0
            bit_masks = (4, 2, 1)
            size = (sv or {}).get("size") or [0.0] * 3
            old_signs = cube_render.signs(size, old_val)
            # Object-mode S keeps Blender's scale. Inflate is specified in
            # model pixels, so compensate for that scale on each local axis.
            scales = [abs(float(s)) or 1 for s in getattr(obj, 'scale', (1, 1, 1))]
            if len(scales) != 3:
                scales = (1, 1, 1)
            if sv and any(abs(s-1) > 1e-6 for s in scales):
                size = [old_signs[i]*(maxs[axis]-mins[axis])*scales[axis]*16-2*old_val
                        for i, axis in enumerate((0, 2, 1))]
                obj['blockblend_bb']['size'] = size
            new_signs = cube_render.signs(size, new_val)
            # At exactly zero thickness both coordinates coincide. Retain the
            # original vertex order so a slider drag through zero is reversible.
            initial = obj.get("blockblend_axis_order", old_signs)
            if old_signs != new_signs:
                obj["blockblend_axis_order"] = list(initial)
            for vi, (v, co) in enumerate(zip(verts, coords)):
                new_co = []
                for ax in range(3):
                    index = (0, 2, 1)[ax]
                    if maxs[ax] - mins[ax] > 1e-9:
                        sign = old_signs[index] * (1.0 if co[ax] >= center[ax] else -1.0)
                    else:
                        sign = initial[index] * (1.0 if (vi & bit_masks[ax]) else -1.0)
                    new_co.append(co[ax] + shift * sign / scales[ax])
                v.co = tuple(new_co)
            if hasattr(data, 'flip_normals') and old_signs != new_signs:
                crossed = sum(a != b for a, b in zip(old_signs, new_signs)) % 2
                cube_render.update_winding(
                    obj, actual_inward=bool(obj.get(cube_render.INWARD)) ^ bool(crossed))
            if hasattr(data, "update"):
                try:
                    data.update()
                except Exception:
                    pass
    clear_size_cache()
    return True


def sync_group_visibility(arm, objects):
    """Apply inherited bone visibility while preserving each mesh's own eye state."""
    bones = {b.name: b for b in _bones_of(arm)}
    hidden_by_name = {}

    def group_hidden(bone):
        if bone is None:
            return False
        if bone.name not in hidden_by_name:
            hidden_by_name[bone.name] = getattr(bone, "hide", False) or group_hidden(bone.parent)
        return hidden_by_name[bone.name]

    for obj in objects:
        if getattr(obj, "parent", None) != arm or getattr(obj, "parent_type", None) != 'BONE':
            continue
        stored = obj.get("blockblend_bb")
        if stored is None:
            continue
        hidden = group_hidden(bones.get(obj.parent_bone))
        was_hidden = obj.get("blockblend_group_hidden", False)
        if hidden and not was_hidden:
            obj["blockblend_group_saved_eye"] = not obj.hide_get()
            obj["blockblend_group_hidden"] = True
            obj.hide_set(True)
        elif was_hidden and not hidden:
            visible = obj.get("blockblend_group_saved_eye", stored.get("visibility", True))
            if "blockblend_group_saved_eye" in obj:
                del obj["blockblend_group_saved_eye"]
            del obj["blockblend_group_hidden"]
            obj.hide_set(not visible)
        elif hidden and not obj.hide_get():
            obj.hide_set(True)


def _bones_of(arm: Any):
    """bone 数据源：Edit Mode 用 edit_bones（未提交编辑），否则 data bones。

    Edit Mode（2026-08-23 用户实测「编辑模式操作无效」）：移动/旋转
    edit_bone 在 edit_bones 层，未提交到 data bones——读 data bones 拿旧值
    → 序列化输出不变 → 指纹不变 → 跳过推送。edit_bone 的 head/matrix 与
    data bone 的 head_local/matrix_local 同构（均 armature 空间）。
    """
    try:
        import bpy  # 延迟 import：离线测试无 bpy
        if bpy.context.mode == 'EDIT_ARMATURE':
            eb = arm.data.edit_bones
            if eb is not None and len(eb) > 0:
                return eb
    except Exception:
        pass
    return arm.data.bones


# ── 懒算缓存（2026-08-23 BL 稳定性）───────────────────────────────
# rest 基准（_collect_bone_rest）是几何序列化与 pose 预览/动画的公共大头：
# 240 bone 场景每次事件全量重算（读 matrix_local + 父逆乘 + 欧拉分解）
# ≈ 数 ms 主线程。改为单槽内容指纹缓存——key 含 bone 集 + matrix/head 值 +
# 存值（id/pivot/rotation）+ centered_grid，任何 rest/结构变化自动 miss。
# 单槽足够：两次序列化之间只有最新 rest 有意义；stop/场景切换清空。
# 注意：缓存的 dict（bone_id_by_name/rest_pivot/rest_rot/rest_pivot_local）
# 与调用方共享，调用方只读不写；bones 列表每次重建（调用方会 append）。
_rest_cache_key: Optional[tuple] = None
_rest_cache_val: Optional[tuple] = None  # (bone_id_by_name, rest_pivot, rest_rot, rest_pivot_local)

# 几何 size/center 缓存：_size_origin_from_verts 每 cube 读 8 verts + numpy
# min/max，937 cube 场景每次事件的主线程大头。size/center 只依赖
# verts（导入后静态）+ obj.scale + sign + inflate——**key 不含 verts 内容**
#（读 verts 会吃掉缓存收益），顶点编辑由 watcher 在 MESH 数据块事件时
# clear_size_cache 兜底（与 UV 缓存同契约）；obj 级变化（改名/缩放/
# sign/inflate）进 key 自动 miss。
_size_cache: Dict[tuple, tuple] = {}
# mcblend cube UV 反推缓存：UV 不随 bone 拖动变化；MESH depsgraph 事件由
# clear_size_cache() 一并失效。缓存 None 也要记录，避免非 cube 每次重复跑
# CubePolygonsSolver。
_mc_uv_cache: Dict[tuple, Any] = {}


def clear_rest_cache() -> None:
    """清 rest 基准缓存（addon stop/场景切换时调用）。"""
    global _rest_cache_key, _rest_cache_val
    _rest_cache_key = None
    _rest_cache_val = None


def clear_size_cache() -> None:
    """清几何 size/center 缓存（MESH 数据块事件/场景切换/stop 时调用）。"""
    _size_cache.clear()
    _mc_uv_cache.clear()


def _rest_cache_key_of(arm: Any, stored_bones: Dict[str, Any],
                       centered_grid: bool) -> tuple:
    """rest 缓存内容指纹（便宜：只读 matrix/head + 存值，不分解）。"""
    def _flat_mat(m: Any) -> Optional[tuple]:
        try:
            return tuple(round(float(v), 6) for row in m for v in row)
        except Exception:
            return None

    def _flat_seq(seq: Any) -> Optional[tuple]:
        try:
            return tuple(round(float(v), 6) for v in seq)
        except Exception:
            return None

    parts: List[tuple] = [("g", id(arm), centered_grid)]
    for b in _bones_of(arm):
        sv = stored_bones.get(getattr(b, "name", ""))
        m = getattr(b, "matrix_local", None)
        if m is None:
            m = getattr(b, "matrix", None)
        h = getattr(b, "head_local", None)
        if h is None:
            h = getattr(b, "head", None)
        blen = getattr(b, "length", None)
        try:
            blen_r = round(float(blen), 6) if blen is not None else None
        except (TypeError, ValueError):
            blen_r = None
        parts.append((
            getattr(b, "name", ""),
            getattr(getattr(b, "parent", None), "name", None),
            sv.get("id") if sv else None,
            tuple(float(x) for x in (sv.get("pivot") or [0.0, 0.0, 0.0]))
            if sv else None,
            tuple(float(x) for x in (sv.get("rotation") or [0.0, 0.0, 0.0]))
            if sv else None,
            _flat_mat(m), _flat_seq(h),
            blen_r, bool(getattr(b, "use_relative_parent", False)),
        ))
    return tuple(parts)


def _size_cache_key(o: Any, data: Any, scl: tuple, size_sign: List[int],
                    inflate: float) -> Optional[tuple]:
    """几何 size 缓存 key（**不含 verts 内容访问**——顶点编辑由 watcher 在
    MESH depsgraph 事件时 clear_size_cache 兜底，与 UV 缓存同契约；改名/
    缩放/sign/inflate 进 key 自动 miss）。key 全量遍历须近零成本（937 cube
    <0.3ms），读 verts 会吃掉缓存收益。"""
    try:
        return (id(data), getattr(o, "name", ""),
                tuple(round(float(x), 6) for x in scl),
                tuple(size_sign), round(float(inflate), 6))
    except Exception:
        return None


def _collect_bone_rest(arm: Any, stored_bones: Dict[str, Any],
                       centered_grid: bool):
    """已同步 bone 的几何反推 + 动画 rest 基准（2026-08-23 提取，共用）。

    返回 (bones, bone_id_by_name, rest_pivot, rest_rot)：
    - bones：含 bb_root 的全部已同步 bone payload（pivot/rotation 反推，
      parent 引用由调用方补充）；
    - bone_id_by_name：bone 名 → 稳定 id（拉取透传/名字哈希）；
    - rest_pivot/rest_rot：动画 keyframe delta 与 pose 预览的静态基准
      （matrix_local/head_local，与几何同源）。

    rotation 反推是**相对父**的局部旋转（BB 端 bone rotation 局部语义）——
    用父矩阵逆左乘自身（M_parent⁻¹ @ M_self）消掉父旋转；直接用世界旋转
    会让父转 θ、子继承 θ 又被写 θ → BB 端叠成 2θ 持续弯曲（用户实测
    「left arm z-18，left fore arm 也被设 z-18」2026-08-21）。

    Edit Mode（2026-08-23）：编辑骨骼结构（移动/旋转 edit_bone）在
    edit_bones 层，**未提交到 data bones**——读 data bones 拿旧值 → 编辑
    无效（用户实测）。Edit Mode 下用 edit_bones 作为数据源（head/matrix
    与 data bone 的 head_local/matrix_local 同构，均 armature 空间）。
    """
    # 懒算缓存：内容指纹一致 → 复用 dict 基准（bones 列表每次重建，调用方
    # 会 append）。key 含 matrix/head 值，Edit Mode 编辑/rest 修改自动 miss。
    global _rest_cache_key, _rest_cache_val
    key = _rest_cache_key_of(arm, stored_bones, centered_grid)
    if key == _rest_cache_key and _rest_cache_val is not None:
        bone_id_by_name, rest_pivot, rest_rot, rest_pivot_local = \
            _rest_cache_val
        bones = [{
            "id": BB_ROOT, "name": BB_ROOT, "parent": None,
            "pivot": [0.0, 0.0, 0.0], "rotation": [0.0, 0.0, 0.0],
        }]
        return bones, bone_id_by_name, rest_pivot, rest_rot, rest_pivot_local
    bones_source = _bones_of(arm)

    def _head(b: Any):
        h = getattr(b, "head_local", None)
        return h if h is not None else getattr(b, "head", None)

    def _matrix(b: Any):
        m = getattr(b, "matrix_local", None)
        return m if m is not None else getattr(b, "matrix", None)

    bones: List[Dict[str, Any]] = [{
        "id": BB_ROOT, "name": BB_ROOT, "parent": None,
        "pivot": [0.0, 0.0, 0.0], "rotation": [0.0, 0.0, 0.0],
    }]
    # bone 稳定 id：jsonimport 存的 payload id 优先（与 BB 端一致，增量
    # 推送 cube.bone 引用才能命中），缺省（旧对象/bbmodel 导入）按名 hash。
    bone_id_by_name: Dict[str, str] = {}
    # 所有 bone 的 rest 矩阵（含用户自建——作为父引用参与局部旋转计算）
    bone_matrices: Dict[str, Any] = {}
    for b in bones_source:
        sv = _as_dict(stored_bones.get(b.name))
        if sv:
            bone_id_by_name[b.name] = (sv.get("id") or _stable_id(b.name, "b"))
        try:
            bone_matrices[b.name] = _matrix(b)
        except Exception:
            bone_matrices[b.name] = None
    rest_pivot: Dict[str, List[float]] = {}
    rest_rot: Dict[str, List[float]] = {}
    # 动画/pose position 的 rest 基准：**父空间** head（matrix_local 平移列）。
    # 绝对 pivot（rest_pivot）只用于几何 payload；动画/pose 的 position delta
    # 是父空间位移（见 _pose_position_delta，2026-08-23 修：绝对差在父旋转时
    # 把父旋转造成的世界位移当子自身移动 → 子 cube 飘移）。
    rest_pivot_local: Dict[str, List[float]] = {}
    ordered = []
    visited = set()
    def visit(b):
        if b.name in visited:
            return
        visited.add(b.name)
        if b.parent is not None:
            visit(b.parent)
        ordered.append(b)
    for b in bones_source:
        visit(b)
    for b in ordered:
        sv = _as_dict(stored_bones.get(b.name))
        if not sv:
            continue
        pivot = [float(x) for x in (sv.get("pivot") or [0.0, 0.0, 0.0])]
        rotation = [float(x) for x in (sv.get("rotation") or [0.0, 0.0, 0.0])]
        # 编辑检测：rest bone 位置/方向（object mode 读 head_local/matrix_local；
        # Edit Mode 读 edit_bone.head/matrix）
        try:
            head = _head(b)
            pivot = _pivot_from_bl(head, centered_grid)
        except Exception:
            pass
        try:
            m_self = bone_matrices.get(b.name)
            if m_self is None:
                raise ValueError("no bone matrix")
            parent = anim_bake.synced_parent(b, bone_id_by_name)
            m_parent = bone_matrices.get(parent.name) if parent is not None else None
            rel = m_self if m_parent is None else (
                _mat_inv(m_parent) @ m_self)
            if rel is None:
                raise ValueError("no parent inverse")
            e = _mat_to_euler_xzy(rel)
            if e is not None:
                rotation = _rotation_from_euler_xzy(e)
            # 父空间 rest head = rel（父逆后）的平移列。matrix_local 是
            # armature 空间（平移列 = head_local 绝对），必须父逆才是父空间。
            local_head = (rel[0][3], rel[1][3], rel[2][3])
            rest_pivot_local[b.name] = _pivot_from_bl(local_head, centered_grid)
            if parent is not None:
                offset = _pivot_from_bl(local_head, True)
                pivot = [rest_pivot[parent.name][i] + offset[i]
                         for i in range(3)]
        except Exception:
            pass
        rest_pivot_local.setdefault(b.name, pivot)
        # 动画 rest（阶段 3）与 pose 预览基准：最终 pivot/rotation
        rest_pivot[b.name] = pivot
        rest_rot[b.name] = rotation
    _rest_cache_key = key
    _rest_cache_val = (bone_id_by_name, rest_pivot, rest_rot,
                       rest_pivot_local)
    return bones, bone_id_by_name, rest_pivot, rest_rot, rest_pivot_local


# ── 动画（阶段 3：pose bone，2026-08-23）────────────────────────────
#
# mcblend 场景的动画挂 armature：action 的 fcurve data_path 是
# `pose.bones["<名>"].rotation_euler / location / scale`，按 bone 名绑通道。
# 与几何反推同构（F3，见 docs/specs/2026-08-23-blockblend-features.md D3）：
#   - rotation：pose 局部旋转 = M_parent⁻¹ @ M_self（pose 矩阵链，父 pose
#     同时作用在 parent/self 上相消 → delta 只含 bone 自身变化），'XZY' 欧拉
#     → BB 内部度 → 相对 rest 的 rotation_delta_near（就近消 ±360° 缠绕）。
#   - position：pose head（pb.matrix 平移）→ pivot，相对 rest pivot 的差。
#   - scale：pb.scale 相对 rest(1)，swap 内部序。
# keyframe 值都是相对 rest 的 delta，与 BB 播放语义（showDefaultPose 复位后
# 累加）一致；rest 直接用静态值（matrix_local/head_local，与几何同源），
# 无需 frame_set 采样。通道独立帧集、插值映射、时间模式、loop/length 与旧
# Empty 体系（serializer.serialize_animations）同构。

_pose_dp_re = re.compile(
    anim_bake.BONE_PATH.pattern +
    r'\.(rotation_euler|rotation_quaternion|rotation_axis_angle|location|scale)$')
_pose_channel_map = {
    "rotation_euler": "rotation",
    "rotation_quaternion": "rotation",
    "rotation_axis_angle": "rotation",
    "location": "position",
    "scale": "scale",
}

# 懒算缓存：几何编辑不重算动画。anim_dirty=False 且绑定结构未变 → 复用
# 上次结果（不遍历 fcurve）。keyframe 变化由 Action depsgraph 事件置
# anim_dirty；无 Action 事件的结构变化（增删挂动画 bone/改播放范围/
# time_mode/scale/切 action）由 _anim_binding 兜底。
_anim_last_binding: Optional[tuple] = None
_anim_last_result: Optional[tuple] = None

# 上次发送的 pose bone id 集（归零检测，2026-08-23）：BL 转骨后 ESC/复位
# → delta 全 0 → 旧逻辑不发送 → BB 保持最后一次非 0 姿势（用户实测
# 「ESC 取消 BB 不恢复」）。现在：delta=0 但上次发过 → 发送归零值，BB 恢复
# rest；上次没发过 → 不碰（操作粒度）。stop/reset 时清空（reset_pose_tracking），
# 避免跨会话把旧 bone 误发归零。
_pose_last_sent: Optional[set] = None


def reset_pose_tracking() -> None:
    """清 pose 归零跟踪（addon stop/reset 时调用）。"""
    global _pose_last_sent
    _pose_last_sent = None


def _anim_id(action: Any) -> str:
    """action 稳定 id（blockblend_id 自定义属性，item 语法写回，随 .blend 持久）。

    与几何 bone/cube id 同语义：改名不删旧建新，BB 端 Animation 按 id 复用。
    """
    try:
        existing = action["blockblend_id"]
        if existing:
            return str(existing)
    except Exception:
        pass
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


def _anim_fcurves(action: Any, arm: Any):
    """Read curves from the action slot used for evaluation."""
    ad = getattr(arm, "animation_data", None)
    slot = getattr(ad, "action_slot", None) if getattr(ad, "action", None) == action else None
    return anim_bake.action_curves(action, _action_sampling_slot(action, slot))


def _action_sampling_slot(action: Any, preferred: Any = None) -> Any:
    """返回 Action 对应的采样 slot，兼容 Blender 4.4+ 多 slot Action。"""
    if preferred is not None:
        try:
            if preferred in (getattr(action, "slots", None) or ()):
                return preferred
        except Exception:
            pass
    try:
        slots = getattr(action, "slots", None)
        return slots[0] if slots and len(slots) else None
    except (AttributeError, IndexError, TypeError):
        return None


def _set_action_for_sampling(animation_data: Any, action: Any) -> Any:
    """切换 Action 并尽力切换其 slot，返回切换前 slot 供恢复。

    Blender 4.4+ 的 Action.fcurves 已迁移到 slot/channelbag；只设置
    ``animation_data.action`` 而不设置 ``action_slot`` 时，求值姿态和
    channelbag 可能仍引用旧 Action 的 slot，导致多 Action 导出读错通道。
    旧 Blender 没有 action_slot 时保持原行为。
    """
    if animation_data is None:
        return None
    old_slot = getattr(animation_data, "action_slot", None)
    try:
        animation_data.action = action
    except Exception:
        return old_slot
    slot = _action_sampling_slot(action, getattr(animation_data, "action_slot", None))
    if slot is not None and hasattr(animation_data, "action_slot"):
        try:
            animation_data.action_slot = slot
        except Exception:
            pass
    return old_slot


def _anim_binding(action: Any, scene: Any, scale: float, fps: float,
                  ignored_mesh: int, bone_channels: tuple) -> tuple:
    """动画绑定结构指纹（便宜，不读 keyframe 值）。

    keyframe 编辑有 Action depsgraph 事件（anim_dirty=True）单独兜底；这里
    覆盖无 Action 事件的结构变化：action 增删/改名/换 id/use_cyclic/
    frame_range、绑定 bone 通道集、播放范围、scale、fps。
    """
    fr = getattr(action, "frame_range", None) if action is not None else None
    return (
        float(scale), float(fps), ignored_mesh,
        float(getattr(scene, "frame_start", 1) or 1),
        float(getattr(scene, "frame_end", 250) or 250),
        bone_channels,
        None if action is None else (
            getattr(action, "name", ""),
            _anim_id(action),
            _anim_loop(action),
            tuple(float(x) for x in fr) if fr else None,
            bool(getattr(action, "use_frame_range", False)),
            getattr(action, "frame_end", None),
        ),
    )


def _pose_rotation_delta(pb: Any, rest_rot: Dict[str, List[float]],
                         bname: str, *, preserve_undefined=False, managed=None) -> Optional[List[float]]:
    """pose bone 当前帧 → BB 内部 rotation delta（相对 rest，度）。"""
    m_self = getattr(pb, "matrix", None)
    if m_self is None:
        return [0.0, 0.0, 0.0]
    undefined = None if preserve_undefined else [0.0, 0.0, 0.0]
    if anim_bake.has_singular_scale(m_self):
        return undefined
    parent = anim_bake.synced_parent(pb, managed) if managed is not None else getattr(pb, "parent", None)
    m_parent = getattr(parent, "matrix", None)
    if m_parent is None:
        rel = m_self
    else:
        inv = _mat_inv(m_parent)
        if inv is None:
            return undefined
        rel = inv @ m_self
    if anim_bake.has_singular_scale(rel):
        return undefined
    e = _mat_to_euler_xzy(rel)
    if e is None:
        return [0.0, 0.0, 0.0]
    deg = _rotation_from_euler_xzy(e)
    return rotation_delta_near(deg, rest_rot.get(bname, [0.0, 0.0, 0.0]))


def _pose_position_delta(pb: Any, rest_pivot_local: Dict[str, List[float]],
                         bname: str, centered_grid: bool, *, managed=None) -> List[float]:
    """pose bone 当前帧 → BB 内部 position delta（**父空间**位移）。

    2026-08-23 修（用户实测「转父骨骼子 cube 跟着飘」）：position 是
    **相对父的局部位移**（BB 动画 position 累加到父空间 mesh.position）。
    用绝对 head 差（世界）会把父旋转造成的世界位移当子自身移动 → 子
    cube 飘移。正确：head 先经 M_parent⁻¹ 转父空间再与 rest（父空间
    matrix_local 平移列）比差——子局部没动则父空间差 = 0。
    """
    m = getattr(pb, "matrix", None)
    if m is None:
        return [0.0, 0.0, 0.0]
    try:
        parent = anim_bake.synced_parent(pb, managed) if managed is not None else getattr(pb, "parent", None)
        if parent is not None:
            m_parent = getattr(parent, "matrix", None)
            inv = _mat_inv(m_parent) if m_parent is not None else None
            if inv is None:
                return [0.0, 0.0, 0.0]
            local = inv @ m
            head = (local[0][3], local[1][3], local[2][3])
        else:
            head = (m[0][3], m[1][3], m[2][3])
    except Exception:
        return [0.0, 0.0, 0.0]
    pivot = _pivot_from_bl(head, centered_grid)
    rp = rest_pivot_local.get(bname, [0.0, 0.0, 0.0])
    return [pivot[i] - rp[i] for i in range(3)]


def _pose_scale_delta(pb: Any, *, managed=None) -> List[float]:
    """pose bone scale → BB 内部 scale keyframe（相对 rest=1，swap 内部序）。"""
    m_self = getattr(pb, "matrix", None)
    if m_self is not None and hasattr(m_self, "to_scale"):
        try:
            parent = anim_bake.synced_parent(pb, managed) if managed is not None else getattr(pb, "parent", None)
            m_parent = getattr(parent, "matrix", None) if parent is not None else None
            if m_parent is None:
                rel = m_self
            else:
                inv = _mat_inv(m_parent)
                rel = (inv @ m_self) if inv is not None else None
            if rel is not None and hasattr(rel, "to_scale"):
                s = tuple(float(x) for x in rel.to_scale())
                return [s[0], s[2], s[1]]
        except Exception:
            pass
    s = tuple(float(x) for x in getattr(pb, "scale", (1.0, 1.0, 1.0)))
    return [s[0], s[2], s[1]]


def _evaluated_pose_bones(arm: Any):
    """frame_set 后的求值 pose。未求值 arm.pose 常是 rest → 全帧 delta 0。

    用户导出 ArmatureAction 每帧 position [0,0,0] / 无 rotation：采样读到 rest。
    """
    pose_bones = getattr(getattr(arm, "pose", None), "bones", None)
    try:
        import bpy
        dg = bpy.context.evaluated_depsgraph_get()
        if dg is None:
            return pose_bones
        eval_arm = dg.id_eval_get(arm) if hasattr(dg, "id_eval_get") else None
        if eval_arm is None and hasattr(arm, "evaluated_get"):
            eval_arm = arm.evaluated_get(dg)
        bones = getattr(getattr(eval_arm, "pose", None), "bones", None)
        if bones:
            return bones
    except Exception:
        pass
    return pose_bones


# pose delta 的「视为零」阈值（2026-08-23 修）：evaluated pose 与 rest 同值
# 也有 float32 矩阵噪声（实测 position 偏差 ~1e-7，随坐标量级增长）——旧
# 1e-9 绝对阈值把噪声当「变化」→ 空场景（无内容）每个 ARMATURE 事件都发
# 一次噪声 pose 预览 + 主同步回声日志刷屏（用户实测）。阈值相对 rest 取
# 1e-6（ulp 1.19e-7 的 ~8 倍余量），真实摆动（≥ 0.01 单位/度）不受影响。
_POSE_DELTA_EPS = 1e-6


def _near_eq(a: Any, b: Any, tol: float = 1e-3) -> bool:
    """逐轴近似相等（S2 post 附带判定：导出值是否仍等于导入的 pre）。"""
    try:
        return all(abs(float(x) - float(y)) <= tol for x, y in zip(a, b))
    except (TypeError, ValueError):
        return False


def _pose_delta_zero(rot: List[float], pos: List[float], scl: List[float],
                     rest_rot: List[float], rest_pivot: List[float]) -> bool:
    """pose delta 是否全部可视为 0（相对 rest 的 float32 噪声阈值）。"""
    for v, r in zip(rot, rest_rot):
        if abs(v) > _POSE_DELTA_EPS * max(1.0, abs(r)):
            return False
    for v, r in zip(pos, rest_pivot):
        if abs(v) > _POSE_DELTA_EPS * max(1.0, abs(r)):
            return False
    for v in scl:
        if abs(v - 1.0) > _POSE_DELTA_EPS:
            return False
    return True


_expanded_bake_frames = anim_bake.expanded_bake_frames


_LOOP_VALUES = ("once", "loop", "hold")


def _is_bb_origin(action) -> bool:
    """该 action 是否**明确**来自 BB 导入（origin=='bb'）。

    空动画只在「明确 origin=bb」时跳过（BB 侧可能有 molang 等 BL 无法数值化
    的内容，发空会清掉）。缺失/未知来源（旧版本创建的动画、面板新建）一律
    按 BL 侧动画带出——否则空且非当前的动画被跳过 → payload 只剩当前一条
    → 增量 diff 把其它动画当删除（2026-09-06 用户实测：三轨里给一条插帧，
    另两条整轨从 BB 消失）。
    """
    try:
        return action["blockblend_origin"] == "bb"
    except Exception:
        try:
            return getattr(action, "blockblend_origin", None) == "bb"
        except Exception:
            return False


def _anim_loop(action) -> str:
    """action 的 loop 形式（once/loop/hold），对齐 Blockbench 枚举。

    优先读 action 自定义属性 `blockblend_loop`（动画管理面板写入）；缺省回退
    `use_cyclic`（True → loop，False → once）。hold = 播一次停在末帧（BB
    loop:hold；Blender 无原生逐动画载体，存属性随同步发给 BB）。
    """
    v = None
    try:
        v = action["blockblend_loop"]  # item 访问兼容真 bpy 与测试假 action
    except Exception:
        try:
            v = getattr(action, "blockblend_loop", None)
        except Exception:
            v = None
    if v in _LOOP_VALUES:
        return v
    return "loop" if bool(getattr(action, "use_cyclic", False)) else "once"


def _serialize_pose_animations(scene: Any, arm: Any, scale: float,
                               anim_dirty: bool,
                               bone_id_by_name: Dict[str, str],
                               rest_rot: Dict[str, List[float]],
                               rest_pivot: Dict[str, List[float]],
                               centered_grid: bool, standalone=False,
                               preview_channels=None, native=False) -> Tuple[list, int]:
    """armature pose 动画整库 → (animations, ignored_mesh)。

    BL→BB 要表示**整条动作库**而不是只有当前 active 那条，否则把当前切成
    另一条/新建空动画时，增量 diff 会把其它动画当「被删」→ BB 全删
    （2026-09-06 用户实测：新建动画把 BB 里导入的动画清空）。

    - 候选 = 当前 active（managed，空也带出，让 BB 见到/保留这条）+ 其它
      managed action 中**含已同步 bone 关键帧**的（逐条临时挂载采样）。
    - 空且有内容的多库、切 active、删动画都靠「整库在 payload」反映：被删
      action 退出候选 → 增量 diff 产 deleted。
    - 空但非当前、内容里只有未同步 bone（如 molang-only 无法数值化）的
      一律不发（避免空转把 BB 侧这些关键帧清掉）。
    - 只输出已同步 bone 通道；通道独立帧集；时间=(frame−1)/fps；
      length=(frame_end−frame_start)/fps，旧动作默认起点为第 1 帧。
    """
    global _anim_last_binding, _anim_last_result
    from .animlib import is_managed
    fps = effective_fps(scene)
    ad = getattr(arm, "animation_data", None)
    active = getattr(ad, "action", None) if ad is not None else None
    managed_active = active is not None and is_managed(active)
    # mesh 挂 action = 无法同步（Bedrock cube 不能动画），计数面板警告
    ignored_mesh = 0
    for o in getattr(scene, "objects", ()) or ():
        if getattr(o, "type", None) != 'MESH':
            continue
        oad = getattr(o, "animation_data", None)
        if oad is not None and getattr(oad, "action", None) is not None:
            ignored_mesh += 1

    # 候选动画（2026-09-06 v2）：
    # - arm 有注册表(blockblend_anims) → 逐 entry 解析内容 action；缺失时
    #   blender/缺失来源轨重建空 action 不丢轨；origin=bb 的空轨跳过(molang
    #   保护)；active 未登记但带已同步内容 → 收养进注册表(编辑即推,同旧语义)。
    # - legacy(无注册表,旧文件迁移前/离线单测) → active + 扫描 managed action。
    # 候选顺序 = 注册表序 = BB 展示序。
    try:
        import bpy as _b  # noqa: F401
    except Exception:
        _b = None
    from . import animlib as _al
    registry_arm = not native and _al.has_registry(arm) and _b is not None
    pairs = []  # [(entry|None, action)]
    meta = {}   # id(action) -> entry
    if native:
        # A plain Blender armature has no BlockBlend action library. Its
        # current Action/slot is authoritative, including in mixed scenes.
        if active is not None:
            pairs.append((None, active))
    elif registry_arm:
        _al.reconcile_native_actions(_b.data, arm, scene)
        managed_active = active is not None and is_managed(active)
        seen = set()
        for e in _al.entries(arm):
            a = _al.entry_action(_b.data, e)
            if a is None:
                if e.get("origin") == "bb":
                    continue
                try:
                    a = _b.data.actions.new(e.get("name") or "Animation")
                except Exception:
                    a = None
                if a is not None:
                    _al.init_managed_action(
                        a, e.get("name") or a.name, e["id"],
                        loop=e.get("loop") or "once",
                        frame_start=e.get("frame_start"),
                        frame_end=e.get("frame_end"),
                        origin=e.get("origin") or "blender")
                    e["action"] = str(getattr(a, "name", ""))
            if a is None:
                continue
            pairs.append((e, a))
            seen.add(id(a))
            meta[id(a)] = e
        if active is not None and id(active) not in seen:
            has_synced = is_managed(active)
            if not has_synced:
                for fc in _anim_fcurves(active, arm):
                    m = _pose_dp_re.match(getattr(fc, "data_path", ""))
                    if m and anim_bake.bone_name(fc) in bone_id_by_name:
                        has_synced = True
                        break
            if has_synced:
                try:
                    aid = active["blockblend_id"]
                except Exception:
                    try:
                        aid = getattr(active, "blockblend_id", None)
                    except Exception:
                        aid = None
                if not aid:
                    aid = _al.new_animation_id()
                e = _al.upsert_entry(
                    _b.data, arm,
                    {"id": str(aid),
                     "name": str(getattr(active, "name", "animation")),
                     "loop": _al._g(active, "blockblend_loop", "once") or "once",
                     "origin": "blender",
                     "action": str(getattr(active, "name", "")),
                     "frame_start": None, "frame_end": None})
                pairs.append((e, active))
                meta[id(active)] = e
    else:
        seen = set()
        if active is not None:
            pairs.append((None, active))
            seen.add(id(active))
        try:
            for a in _b.data.actions:
                if id(a) in seen:
                    continue
                if is_managed(a):
                    pairs.append((None, a))
                    seen.add(id(a))
        except Exception:
            pass
    if preview_channels is not None:
        pairs = [(entry, action) for entry, action in pairs
                 if _anim_id(action) in preview_channels]
    if not pairs:
        result = ([], ignored_mesh)
        _anim_last_binding, _anim_last_result = None, None
        return result

    def _cand_frames(action: Any):
        """该条动画自己的帧范围：注册表 entry 优先,action 镜像次之。
        legacy(meta 空)返回 (None,None) → 长度用场景范围(旧行为不变)。"""
        e = meta.get(id(action))
        if e is None:
            return (None, None)
        if action is active and _al._g(scene, 'blockblend_range_owner') == e['id']:
            return scene.frame_start, scene.frame_end
        fs, fe = e.get("frame_start"), e.get("frame_end")
        if fs is None and fe is None:
            try:
                fs = action["blockblend_frame_start"]
            except Exception:
                fs = getattr(action, "blockblend_frame_start", None)
            try:
                fe = action["blockblend_frame_end"]
            except Exception:
                fe = getattr(action, "blockblend_frame_end", None)
        return (fs, fe)

    def _cand_end(action: Any) -> float:
        if getattr(action, "use_frame_range", False) is True:
            return float(action.frame_end)
        native_action = (_al._g(arm, 'blockblend_native_rig')
                         and _al._g(action, 'blockblend_length') is None)
        if (native or (native_action and not _al._g(action, 'blockblend_timeline'))) and action.frame_range[1] > 1:
            return float(action.frame_range[1])
        _fs, fe = _cand_frames(action)
        return fe if fe is not None else float(getattr(scene, "frame_end", 250) or 250)

    def _cand_loop(action: Any) -> str:
        e = meta.get(id(action))
        if e is not None and e.get("loop") in _LOOP_VALUES:
            return e["loop"]
        return _anim_loop(action)

    # 采样单条 action（调用前已把 arm ad.action 设成它，fcurve/slot 一致）
    def sample_one(cand: Any, allow_empty: bool):
        curves = [fc for fc in _anim_fcurves(cand, arm) if anim_bake.active(fc)]
        chan_fcs = {}
        native_curves = {}
        bone_frames = {}
        modifier_channels = set()
        non_euler_channels = set()
        linear_extrapolation = {}
        for fc in curves:
            m = _pose_dp_re.match(getattr(fc, "data_path", ""))
            if not m:
                continue
            bname = anim_bake.bone_name(fc)
            if bname not in bone_id_by_name:
                continue
            prop_name = m.group(2)
            key = (bname, _pose_channel_map[prop_name])
            native_curves.setdefault(key, []).append(fc)
            points = anim_bake.key_points(fc)
            if points:
                channel_curves = chan_fcs.setdefault(key, [])
                if getattr(fc, "extrapolation", "") == "LINEAR":
                    linear_extrapolation.setdefault(key, set()).add(len(channel_curves))
                channel_curves.append(points)
                bone_frames.setdefault(key, set()).update(f for f, _, _ in points)
            if anim_bake.has_active_modifiers(fc) or getattr(fc, "sampled_points", ()):
                modifier_channels.add(key)
            if prop_name in ("rotation_quaternion", "rotation_axis_angle"):
                non_euler_channels.add(key)

        include_nla = cand is active
        slot = getattr(ad, "action_slot", None)
        extra_bones = anim_bake.discover_dependencies(
            cand, arm, bone_id_by_name, include_nla=include_nla, slot=slot)
        span = anim_bake.collect_active_frame_span(
            cand, arm, scene, include_nla=include_nla,
            slot=slot)
        auto_channels = set()
        affected_channels = {(name, channel) for name in extra_bones
                             for channel in ("rotation", "position", "scale")}
        loop = _cand_loop(cand)
        end = _cand_end(cand)
        start = 1
        if registry_arm:
            first = _cand_frames(cand)[0]
            if first is not None:
                start = first
            if getattr(cand, 'use_frame_range', False):
                start = float(cand.frame_start)
        strips = anim_bake.active_nla_strips(arm) if include_nla else []
        layer_frames, dependency_jumps = anim_bake.nla_sample_markers(strips)
        dependency_jumps.update(anim_bake.constant_boundaries(curves))
        if strips and not getattr(cand, "use_frame_range", False) and _cand_frames(cand)[1] is None:
            end = max(end, max(float(strip.frame_end) for strip in strips))
        # The displayed range is authoritative, including for clips loaded
        # from files that declared a slightly different duration in seconds.
        length = round(animation_length(end, fps, start), 8 if standalone else 4)
        bounded = standalone and registry_arm and (
            _al._g(cand, 'blockblend_timeline') or _al._g(cand, 'blockblend_length') is not None)
        loop_end = end if loop == "loop" else None
        dependency_frames = layer_frames | {
            f for fc in curves for f, _, _ in anim_bake.key_points(fc)
        }
        if span:
            for key in affected_channels | modifier_channels:
                if key not in bone_frames and key not in modifier_channels:
                    auto_channels.add(key)
                bone_frames.setdefault(key, set()).update(span)
                if key in affected_channels:
                    bone_frames[key].update(dependency_jumps)

        # The timeline already evaluates native F-Curves. On play, only
        # sample numeric contributions to channels driven by this preview.
        if preview_channels is not None:
            needed = preview_channels[_anim_id(cand)]
            if needed is not None:
                bone_frames = {pair: frames for pair, frames in bone_frames.items() if pair in needed}

        # S2/S3：keyframe sidecar（post/expr）——BL 无法表达/不求值的 BB 内容
        sc = _al.kf_sidecar(cand)
        side_post = (sc or {}).get("post") or {}
        side_expr = (sc or {}).get("expr") or {}
        expr_bones = set()
        if side_expr:
            expr_bones = {b for b, chans in side_expr.items()
                          if b in bone_id_by_name and chans}
        # S3：动画级 Molang 字段——随注册表 entry 原样回推（非空才发）
        e_meta = meta.get(id(cand))
        extra = {k2: str(e_meta[k2]) for k2 in _al.ANIM_FIELDS
                 if e_meta is not None and e_meta.get(k2)}
        action_id = _stable_id(cand.name, 'a') if native else _anim_id(cand)
        if not bone_frames and not expr_bones:
            return None if not allow_empty else {
                "id": action_id,
                "name": getattr(cand, "name", "animation"),
                "length": length,
                "loop": loop,
                "fps": fps,
                "bones": {},
                **extra,
            }

        pose_bones = getattr(getattr(arm, "pose", None), "bones", {})
        rotation_modes = {name: getattr(pose_bones[name], "rotation_mode", "XZY")
                          for name in bone_id_by_name if name in pose_bones}
        original_frame = getattr(scene, "frame_current", 1)
        original_subframe = getattr(scene, "frame_subframe", 0.0)
        can_subframe = hasattr(scene, "frame_subframe")
        frame_cache = {}
        authored_euler = {
            name for name, channel in bone_frames
            if _b is not None and channel == "rotation"
            and (name, channel) not in affected_channels | non_euler_channels
            and rotation_modes.get(name) == "XZY"
            and all(abs(v) <= 1e-4 for v in rest_rot.get(name, ()))
        }

        def evaluate(frame, key):
            if frame not in frame_cache:
                whole = math.floor(frame)
                if frame == whole:
                    scene.frame_set(whole)
                else:
                    scene.frame_set(whole, subframe=frame - whole)
                if _b is not None:
                    _b.context.view_layer.update()
                values = {}
                evaluated = _evaluated_pose_bones(arm)
                for name, channel in bone_frames:
                    if evaluated is None or name not in evaluated:
                        continue
                    pb = evaluated[name]
                    if channel == "rotation":
                        value = _pose_rotation_delta(pb, rest_rot, name, preserve_undefined=True,
                                                     managed=bone_id_by_name)
                        if value is not None and name in authored_euler:
                            value = _rotation_from_euler_xzy(pb.rotation_euler)
                    elif channel == "position":
                        value = _pose_position_delta(pb, rest_pivot, name, centered_grid,
                                                     managed=bone_id_by_name)
                    else:
                        value = _pose_scale_delta(pb, managed=bone_id_by_name)
                    values[(name, channel)] = value
                frame_cache[frame] = values
            return frame_cache[frame][key]

        per_bone = {}
        preserved = {}
        try:
            for key, frames in bone_frames.items():
                bname, chan = key
                if bname not in pose_bones:
                    continue
                if (key in native_curves and not strips
                        and key not in affected_channels | modifier_channels):
                    from .animation_curves import signature, authored_bezier
                    expressions = side_expr.get(bname, {}).get(chan, {})
                    source = sc.get("source", {}).get(bname, {}).get(chan)
                    curves_for_channel = native_curves[key]
                    exact = None
                    if (source and start == source.get("start", 1)
                            and signature(curves_for_channel, pose_bones[bname], fps, loop, chan,
                                          expressions) == source["signature"]):
                        exact = source["keys"]
                    elif (standalone and key not in non_euler_channels and not expressions
                          and not side_post.get(bname, {}).get(chan)):
                        exact = authored_bezier(curves_for_channel, pose_bones[bname], fps, chan, start=start)
                    if exact and (not bounded or expressions or
                                  all(0 <= k['time'] <= length + 1.e-7 for k in exact)):
                        preserved[key] = exact
                        per_bone[key] = {}
                        continue
                if (bounded or start != 1) and any(f < start for f in frames):
                    # Sample the boundary once instead of collapsing every
                    # earlier keyframe onto game time zero.
                    frames = {f for f in frames if f >= start} | {start}
                if bounded and any(f > end for f in frames):
                    # Blockbench can extend the animation to its last key.
                    # Sample the cut without deleting Blender's source keys.
                    frames = {f for f in frames if f <= end} | {end}
                baked = anim_bake.bake_channel(
                    lambda frame: evaluate(frame, key), chan_fcs.get(key, ()), frames, chan,
                    affected=key in affected_channels, modifiers=key in modifier_channels,
                    rotation_mode=rotation_modes.get(bname, "XZY") if chan == "rotation" else "XZY",
                    rest_rotation=rest_rot.get(bname, ()) if chan == "rotation" else (),
                    non_euler=key in non_euler_channels, subframes=can_subframe,
                    loop_end=loop_end if can_subframe else None,
                    jump_frames=dependency_jumps if key in affected_channels else (),
                    sample_frames=dependency_frames if key in affected_channels else (),
                    linear_extrapolation=linear_extrapolation.get(key, ()),
                    authored_euler=bname in authored_euler, file_export=standalone,
                    file_fps=fps if standalone and not side_post.get(bname, {}).get(chan) else None,
                )
                rest = [1.0] * 3 if chan == "scale" else [0.0] * 3
                if key not in auto_channels or any(
                    not _near_eq(value, rest, tol=1e-4)
                    for incoming, post, _ in baked.values()
                    for value in (incoming, post) if value is not None
                ):
                    per_bone[key] = baked
        finally:
            if original_subframe:
                scene.frame_set(original_frame, subframe=original_subframe)
            else:
                scene.frame_set(original_frame)

        bones_out: Dict[str, Any] = {}
        digits = 7 if standalone else 4
        for bname in sorted({k[0] for k in per_bone} | expr_bones):
            if bname not in bone_id_by_name:
                continue
            chans: Dict[str, List[Any]] = {}
            for chan in ("rotation", "position", "scale"):
                if (bname, chan) in preserved:
                    chans[chan] = preserved[bname, chan]
                    continue
                kfs: List[Any] = []
                for f, (val, post, interp_out) in per_bone.get((bname, chan), {}).items():
                    t = frame_to_time(f, fps, start)
                    kf_out: Dict[str, Any] = {
                        "time": length if bounded and f == end else round(t, digits),
                        "value": [round(v, digits) for v in val],
                        "interpolation": interp_out,
                    }
                    # S2：2dp post 附带——仅当该帧数值仍等于导入的 pre
                    # （用户改过 pre → 解除 post 对）
                    post_rec = (side_post.get(bname, {})
                                .get(chan, {}).get(_al.kf_time_key(t)))
                    source = sc.get("source", {}).get(bname, {}).get(chan)
                    if source and not side_expr.get(bname, {}).get(chan):
                        # Edited numeric tracks have real outgoing subframe keys.
                        post_rec = None
                    if post_rec and _near_eq(post if post is not None else val, post_rec.get("pre")):
                        if post is not None:
                            kf_out["value"] = [round(v, digits) for v in post]
                        kf_out["post"] = [round(v, digits) if isinstance(v, (int, float)) else v
                                          for v in post_rec.get("post") or []]
                    elif post is not None:
                        kf_out["post"] = [round(v, digits) for v in post]
                    kfs.append(kf_out)
                # S3：表达式帧并入（原样字符串，不 round）——同通道按秒排序
                for t_key, rec in (side_expr.get(bname, {})
                                   .get(chan, {}) or {}).items():
                    try:
                        t_expr = float(t_key)
                    except (TypeError, ValueError):
                        continue
                    from .animation_project import KEY_FIELDS
                    kfs.append({
                        "time": round(t_expr, 4),
                        **{field: rec[field] for field in KEY_FIELDS if field in rec},
                        "interpolation": rec.get("interpolation") or "linear",
                        "expr": {"x": rec.get("x"), "y": rec.get("y"),
                                 "z": rec.get("z")},
                        **({"post": rec["post"]} if "post" in rec else {}),
                    })
                kfs.sort(key=lambda kf: kf["time"])
                chans[chan] = kfs
            bones_out[bone_id_by_name[bname]] = chans
        if not bones_out and not allow_empty:
            return None
        return {
            "id": action_id,
            "name": getattr(cand, "name", "animation"),
            "length": length,
            "loop": loop,
            "fps": fps,
            "bones": bones_out,
            **extra,
        }

    pose_state = []
    for pb in getattr(getattr(arm, "pose", None), "bones", ()) or ():
        matrix = getattr(pb, "matrix_basis", None)
        if matrix is not None:
            channels = {name: tuple(getattr(pb, name)) for name in (
                'location', 'rotation_euler', 'rotation_quaternion', 'rotation_axis_angle', 'scale')}
            pose_state.append((pb, matrix.copy(), channels))
    original_slot = getattr(ad, "action_slot", None) if ad is not None else None
    def reset_pose():
        for pb, matrix, _channels in pose_state:
            identity = matrix.copy()
            identity.identity()
            pb.matrix_basis = identity
    def restore_pose():
        if ad is not None and ad.action is not None and hasattr(ad, "action_slot"):
            try:
                ad.action_slot = original_slot
            except Exception:
                pass
        for pb, matrix, channels in pose_state:
            pb.matrix_basis = matrix
            for name, value in channels.items():
                setattr(pb, name, value)
        try:
            import bpy
            bpy.context.view_layer.update()
        except (ImportError, AttributeError):
            pass

    if native:
        try:
            clip = sample_one(active, allow_empty=False)
            return ([clip] if clip else []), ignored_mesh
        finally:
            restore_pose()

    # 单条（只有 active 且带内容）走原懒缓存：指纹不变跳过重采样。
    # 注册表场景没有 active 单条(注册表在 → 至少按 entries 走整库)；
    single_content = (preview_channels is None and not registry_arm and len(pairs) == 1
                      and pairs[0][1] is active)
    if single_content:
        bone_channels = set()
        for fc in _anim_fcurves(active, arm):
            m = _pose_dp_re.match(getattr(fc, "data_path", ""))
            if m:
                bone_channels.add((m.group(1), m.group(2)))
        binding = _anim_binding(active, scene, scale, fps, ignored_mesh,
                                tuple(sorted(bone_channels)))
        if (not anim_dirty) and binding == _anim_last_binding \
                and _anim_last_result is not None:
            return _anim_last_result
        orig = getattr(ad, "action", None)
        try:
            if ad is not None:
                _set_action_for_sampling(ad, active)
            reset_pose()
            e = sample_one(active, allow_empty=(managed_active or not _is_bb_origin(active)))
            anims = [e] if e is not None else []
        finally:
            if ad is not None:
                ad.action = orig
            restore_pose()
        result = (anims, ignored_mesh)
        _anim_last_binding, _anim_last_result = binding, result
        return result

    # 整库：逐条临时挂载采样，恢复原当前。空判定：active 恒带出；注册表轨
    # 只有明确 origin=bb 的空跳过(molang 保护)，缺失来源按 blender 带出；
    # legacy 同旧(_is_bb_origin 读 action 镜像)。
    orig = getattr(ad, "action", None)
    use_nla = getattr(ad, "use_nla", None)
    out: list = []
    try:
        for (cand_e, cand) in pairs:
            if ad is not None:
                _set_action_for_sampling(ad, cand)
                if use_nla is not None:
                    ad.use_nla = use_nla and cand is active
            if cand_e is not None:
                allow_empty = ((managed_active and cand is active)
                               or cand_e.get("origin", "blender") != "bb")
            else:
                allow_empty = ((managed_active and cand is active)
                               or not _is_bb_origin(cand))
            reset_pose()
            e = sample_one(cand, allow_empty)
            if e is not None:
                out.append(e)
    finally:
        if ad is not None:
            ad.action = orig
            if use_nla is not None:
                ad.use_nla = use_nla
        restore_pose()
    _anim_last_binding, _anim_last_result = None, None
    return (out, ignored_mesh)


def _apply_rig_transform(payload, arm, centered_grid):
    """Represent object-mode rig transforms as a parent group and baked uniform scale."""
    matrix = getattr(arm, "matrix_world", None)
    if matrix is None:
        return
    location, rotation, scale = matrix.decompose()
    # A workspace drop positions the editing instance, not the asset itself.
    # Keep subsequent intentional rig transforms relative to that placement.
    placement = arm.get('blockblend_workspace_placement')
    if placement is not None:
        location = tuple(float(v) - placement[i] for i, v in enumerate(location))
    if (max(abs(float(v)) for v in location) < 1e-7
            and abs(float(rotation.angle)) < 1e-7
            and max(abs(float(v)-1) for v in scale) < 1e-7):
        return
    if min(scale) <= 0 or max(scale) - min(scale) > 1e-6:
        raise ValueError("骨架对象的非均匀/负缩放无法无损表示为 Blockbench 骨骼；请先应用缩放")
    factor = float(scale[0])
    translation = _pivot_from_bl(location, True)
    anchor = [0.0, 0.0, 0.0] if centered_grid else [8.0, 0.0, 8.0]
    def point(v):
        return [anchor[i] + (v[i]-anchor[i])*factor + translation[i] for i in range(3)]
    rid = arm.get("blockblend_rig_id")
    if not rid and arm.get("blockblend_bb_bones") is None:
        rid = _stable_id(arm.name, "rig_")
    elif not rid:
        rid = "rig_" + uuid.uuid4().hex
        arm["blockblend_rig_id"] = rid
    for bone in payload["bones"]:
        if bone['id'] == BB_ROOT:
            continue
        bone['pivot'] = point(bone['pivot'])
        for loc in bone.get('locators', ()):
            loc['position'] = point(loc['position'])
        if bone.get('parent') in (None, BB_ROOT):
            bone['parent'] = rid
    for cube in payload['cubes']:
        cube['pivot'] = point(cube['pivot'])
        cube['origin'] = point(cube['origin'])
        cube['size'] = [v*factor for v in cube['size']]
        cube['inflate'] *= factor
        if factor != 1:
            cube.pop('box_uv', None)
        if cube.get('bone') in (None, BB_ROOT):
            cube['bone'] = rid
    for mesh in payload.get('meshes', []):
        mesh['pivot'] = point(mesh['pivot'])
        mesh['vertices'] = {
            key: [v * factor for v in xyz]
            for key, xyz in mesh['vertices'].items()}
        if mesh.get('bone') in (None, BB_ROOT):
            mesh['bone'] = rid
    payload['bones'].insert(1, dict(id=rid, name=arm.name, parent=BB_ROOT,
        pivot=[anchor[i]+translation[i] for i in range(3)],
        rotation=_rotation_from_euler_xzy(rotation.to_euler('XZY'))))
    if factor != 1.0:
        import copy
        payload['animations'] = copy.deepcopy(payload['animations'])
        def scaled(v):
            return f"({v})*{factor}" if isinstance(v, str) else v*factor
        for animation in payload['animations']:
            for channels in animation['bones'].values():
                for key in channels.get('position', []):
                    for side in ('value', 'post', 'bezier_left_value', 'bezier_right_value'):
                        if side in key:
                            key[side] = [scaled(v) for v in key[side]]
                    if 'expr' in key:
                        key['expr'] = {axis: scaled(v) for axis, v in key['expr'].items()}


def _select_armature(scene: Any, objects: Any, armatures: List[Any],
                     managed: List[Any], active: Any = None) -> Any:
    """选择当前同步模型，保证所有同步入口使用同一套 armature。

    优先级：Scene.blockblend_active_armature（显式、可保存）→ 当前活动
    armature → 第一个受管理 armature → 第一个 armature。显式选择失效或
    指向未管理对象时安全回退；离线 dict 场景不依赖 bpy。
    """
    selected = getattr(scene, "blockblend_active_armature", None)
    if selected in managed:
        return selected
    if active is None:
        try:
            import bpy  # 延迟导入，保持离线序列化可测
            active = getattr(bpy.context, "active_object", None)
        except Exception:
            active = None
    if active in managed:
        return active
    if managed:
        return managed[0]
    if active in armatures:
        return active
    return armatures[0]


def texture_image(mesh):
    mats = getattr(mesh, 'materials', None)
    tree = getattr(mats[0], 'node_tree', None) if mats else None
    for node in getattr(tree, 'nodes', ()):
        image = getattr(node, 'image', None)
        if image is not None:
            return image
    return None



def _mc_texture_size(obj: Any, stored: Any = None, stored_tex: Any = None):
    """返回 mcblend cube UV 反推使用的像素/UV 空间尺寸。

    优先保留导入时记录的 UV 空间尺寸（``blockblend_bb.texture_size``，对 HD/flipbook
    贴图至关重要——其 UV 空间 ≠ 图像像素尺寸）。仅当无存值或用户更换了材质时
    才从当前 Image Texture 节点尺寸读取。
    """
    mesh = getattr(obj, "data", None)
    mats = list(getattr(mesh, "materials", None) or ())
    active_mat_name = getattr(mats[0], "name", None) if mats else None
    mat_swapped = bool(stored_tex and active_mat_name and active_mat_name != stored_tex)
    img_sizes = []
    for mat in mats:
        tree = getattr(mat, "node_tree", None)
        for node in getattr(tree, "nodes", None) or ():
            size = getattr(getattr(node, "image", None), "size", None)
            if size is not None:
                img_sizes.append(size)
    candidates = (img_sizes + ([stored] if stored is not None else [])) if mat_swapped else (
        ([stored] if stored is not None else []) + img_sizes
    )
    for size in candidates:
        try:
            w, h = int(size[0]), int(size[1])
            if w > 0 and h > 0:
                return [w, h]
        except (TypeError, ValueError, IndexError):
            continue
    return None


def _solve_mc_face_uv(values: List[tuple], width: float, height: float):
    """逆 ``mcimport._set_uv``：四个 cp.order 角点 → BB UV 矩形。

    ``_set_uv`` 的逻辑顺序是 left-down, right-down, right-up, left-up。
    通过四个旋转候选反解矩形和 face.rotation；支持负向 UV 矩形（box_uv
    up/down 与镜像面），仅拒绝零面积或非轴对齐矩形。
    """
    if len(values) != 4 or width <= 0 or height <= 0:
        return None
    # Blender UV 的 V 轴向上，转换为 Blockbench/Minecraft 左上原点。
    points = [(float(u) * width, (1.0 - float(v)) * height)
              for u, v in values]
    base = ((0, 1), (1, 1), (1, 0), (0, 0))
    from .coord import rot_uv_corner as _rot_uv_corner
    matches = []
    for quarter in range(4):
        edges = [[], [], [], []]  # u0, u1, v0, v1
        for (u, v), (bu, bv) in zip(points, base):
            a, b = _rot_uv_corner((bu, bv), quarter)
            edges[0 if a == 0 else 1].append(u)
            edges[2 if b == 0 else 3].append(v)
        if any(not edge for edge in edges):
            continue
        if any(max(edge) - min(edge) > 1e-4 for edge in edges):
            continue
        rect = [sum(edges[0]) / len(edges[0]),
                sum(edges[2]) / len(edges[2]),
                sum(edges[1]) / len(edges[1]),
                sum(edges[3]) / len(edges[3])]
        if abs(rect[2] - rect[0]) <= 1e-6 or abs(rect[3] - rect[1]) <= 1e-6:
            continue
        matches.append((rect, quarter * 90))
    if not matches:
        return None
    # 与 coord.solve_face_uv 一致：优先未翻转矩形，避免 180° 等价表示
    # 在每轮往返时改变指纹。
    for rect, rotation in matches:
        if rect[0] <= rect[2] and rect[1] <= rect[3]:
            return {"uv": [float(x) for x in rect], "rotation": rotation}
    rect, rotation = matches[0]
    return {"uv": [float(x) for x in rect], "rotation": rotation}


def _bb_cube_uv(obj: Any, tex_size: Any, scl: Tuple[float, float, float] = (1.0, 1.0, 1.0),
                stored_tex: Any = None,
                size_sign: Tuple[int, int, int] = (1, 1, 1)):
    """Extract 6-face Blockbench UVs using exact CubeFace.UVToLocal inverse (coord.solve_face_uv).

    Handles all 6 faces (exact up/down orientation), rotations 0/90/180/270,
    negative/mirrored UV rects, negative-size mirrored cubes (size[i] < 0),
    negative object scale, and per-face materials.
    """
    try:
        from . import coord as _coord
        size = _mc_texture_size(obj, tex_size, stored_tex=stored_tex)
        if size is None:
            return None
        mesh = getattr(obj, "data", None)
        polys = getattr(mesh, "polygons", None)
        verts = getattr(mesh, "vertices", None)
        if not polys or not verts or len(verts) != 8 or len(polys) > 6:
            return None
        materials = getattr(mesh, "materials", None)
        material_key = tuple(getattr(m, "name", "") for m in (materials or ()))
        mat_idx_key = tuple(int(getattr(p, "material_index", 0) or 0) for p in polys)
        scl_signs = tuple(-1 if float(s) < 0.0 else 1 for s in scl)
        sz_signs = tuple(-1 if int(s) < 0 else 1 for s in size_sign)
        winding = -1 if hasattr(obj, 'get') and obj.get(cube_render.INWARD) else 1
        cache_key = ("bb", id(mesh), int(size[0]), int(size[1]), winding,
                     material_key, mat_idx_key, scl_signs, sz_signs)
        if cache_key in _mc_uv_cache:
            return _mc_uv_cache[cache_key]
        layer = getattr(getattr(mesh, "uv_layers", None), "active", None)
        data = getattr(layer, "data", None) if layer is not None else None
        if not data:
            _mc_uv_cache[cache_key] = None
            return None
        sx, sy, sz = (float(x) for x in scl)
        bb_co = [_coord.to_bb_vec((float(v.co[0]) * sx, float(v.co[1]) * sy, float(v.co[2]) * sz))
                 for v in verts]
        mins = [min(c[i] for c in bb_co) for i in range(3)]
        maxs = [max(c[i] for c in bb_co) for i in range(3)]
        flat_bits = None
        if any(mx-mn < 1e-8 for mn, mx in zip(mins, maxs)):
            # Coincident corners on a zero-thickness cube still have distinct
            # UVs. Normals on collapsed quads cannot identify the six sides.
            from .model_uv import corner_bits, SIDES
            flat_bits = corner_bits(obj, scl)
        for poly in polys:
            n = getattr(poly, "normal", None)
            if n is None or len(getattr(poly, "vertices", ())) != 4:
                _mc_uv_cache[cache_key] = None
                return None
            if flat_bits is None and max(abs(float(n[0])), abs(float(n[1])), abs(float(n[2]))) < 1.0 - 1e-4:
                _mc_uv_cache[cache_key] = None
                return None
        w, h = float(size[0]), float(size[1])
        # Combine BL object scale signs with BB size_sign (BL X=BB X, BL Y=BB Z, BL Z=BB Y)
        eff_bl_signs = (
            winding * scl_signs[0] * sz_signs[0],
            winding * scl_signs[1] * sz_signs[2],
            winding * scl_signs[2] * sz_signs[1],
        )
        result: Dict[str, Any] = {}
        for poly in polys:
            n = poly.normal
            n_scaled = (float(n[0]) * eff_bl_signs[0],
                        float(n[1]) * eff_bl_signs[1],
                        float(n[2]) * eff_bl_signs[2])
            side = _coord.face_from_local_normal(n_scaled)
            loops = list(getattr(poly, "loop_indices", ()) or ())
            pverts = list(getattr(poly, "vertices", ()) or ())
            if flat_bits is not None:
                side = SIDES[frozenset(flat_bits[vi] for vi in pverts)]
            if len(loops) != 4 or len(pverts) != 4:
                _mc_uv_cache[cache_key] = None
                return None
            corners = []
            for li, vi in zip(loops, pverts):
                if vi >= len(bb_co) or li >= len(data):
                    _mc_uv_cache[cache_key] = None
                    return None
                c = bb_co[vi]
                g_bits = (
                    1 if (maxs[i] - mins[i]) > 1e-9 and abs(c[i] - maxs[i]) < abs(c[i] - mins[i])
                    else 0
                    for i in range(3)
                )
                bits = flat_bits[vi] if flat_bits is not None else tuple(
                    (1 - gb) if sz_signs[i] < 0 else gb
                    for i, gb in enumerate(g_bits)
                )
                uv_pt = getattr(data[li], "uv", None)
                if uv_pt is None:
                    _mc_uv_cache[cache_key] = None
                    return None
                corners.append((bits, _coord.bl_uv_to_bb(uv_pt[0], uv_pt[1], w, h)))
            rect, rot = _coord.solve_face_uv(side, corners)
            if abs(rect[2] - rect[0]) <= 1e-6 and abs(rect[3] - rect[1]) <= 1e-6:
                continue  # zero-area / disabled face
            face_out: Dict[str, Any] = {
                "uv": [round(float(x), 6) for x in rect],
                "rotation": int(rot),
            }
            if materials is not None and len(materials) > 1:
                try:
                    material = materials[poly.material_index]
                    texture_name = getattr(material, "name", None)
                    if texture_name:
                        face_out["texture"] = str(texture_name)
                except (IndexError, AttributeError, TypeError):
                    pass
            result[side] = face_out
        out = result or None
        _mc_uv_cache[cache_key] = out
        return out
    except Exception:
        return None


def _mc_cube_uv(obj: Any, tex_size: Any, mirror: bool = False, stored_tex: Any = None):
    """从 mcblend 导入的严格 cube 当前 UV 层反推六面 BB UV。

    该路径与 ``jsonimport._do_cube`` 的原版 mcblend 路径配对。
    非严格盒子、缺 UV 层、缺纹理尺寸或任一面无法反解时返回 None。
    """
    try:
        size = _mc_texture_size(obj, tex_size, stored_tex=stored_tex)
        if size is None:
            return None
        mesh = getattr(obj, "data", None)
        materials = getattr(mesh, "materials", None)
        material_key = tuple(getattr(m, "name", "") for m in (materials or ()))
        polys_raw = getattr(mesh, "polygons", None) or ()
        mat_idx_key = tuple(int(getattr(p, "material_index", 0) or 0) for p in polys_raw)
        cache_key = (id(mesh), int(size[0]), int(size[1]), bool(mirror), material_key, mat_idx_key)
        if cache_key in _mc_uv_cache:
            return _mc_uv_cache[cache_key]
        layer = getattr(getattr(getattr(obj, "data", None), "uv_layers", None),
                        "active", None)
        data = getattr(layer, "data", None) if layer is not None else None
        if not data:
            _mc_uv_cache[cache_key] = None
            return None
        from .mcimport import CubePolygons
        polygons = CubePolygons.build(obj, bool(mirror))
        result = {}
        for name, cube_polygon in zip(
                ("east", "north", "west", "south", "up", "down"),
                polygons):
            poly = cube_polygon.side
            loops = list(getattr(poly, "loop_indices", []) or [])
            vertices = list(getattr(poly, "vertices", []) or [])
            order = tuple(cube_polygon.order)
            if len(loops) != 4 or len(vertices) != 4 or len(order) != 4:
                _mc_uv_cache[cache_key] = None
                return None
            values = []
            for logical_index in order:
                loop_index = loops[logical_index]
                if loop_index >= len(data):
                    _mc_uv_cache[cache_key] = None
                    return None
                uv = getattr(data[loop_index], "uv", None)
                if uv is None:
                    _mc_uv_cache[cache_key] = None
                    return None
                values.append((float(uv[0]), float(uv[1])))
            face = _solve_mc_face_uv(values, float(size[0]), float(size[1]))
            if face is None:
                _mc_uv_cache[cache_key] = None
                return None
            materials = getattr(mesh, "materials", None)
            if materials is not None and len(materials) > 1:
                try:
                    material = materials[poly.material_index]
                    texture_name = getattr(material, "name", None)
                    if texture_name:
                        face["texture"] = str(texture_name)
                except (IndexError, AttributeError, TypeError):
                    pass
            result[name] = face
        result = result or None
        _mc_uv_cache[cache_key] = result
        return result
    except Exception:
        return None


def _is_strict_box_mesh(obj: Any) -> bool:
    """True if ``obj.data`` is an axis-aligned 6-quad-face box (8 verts, 6 orthogonal faces)."""
    mesh = getattr(obj, "data", None)
    if mesh is None:
        return False
    verts = getattr(mesh, "vertices", None)
    polys = getattr(mesh, "polygons", None)
    if verts is None or polys is None or len(verts) != 8 or len(polys) != 6:
        return False
    seen_dirs = set()
    for poly in polys:
        if len(getattr(poly, "vertices", ())) != 4:
            return False
        n = getattr(poly, "normal", None)
        if n is None:
            return False
        na = [abs(float(n[0])), abs(float(n[1])), abs(float(n[2]))]
        ax = max(range(3), key=lambda i: na[i])
        if na[ax] < 1.0 - 1e-4:
            return False
        seen_dirs.add((ax, 1 if float(n[ax]) > 0.0 else -1))
    return len(seen_dirs) == 6


def _is_identity_rot3(m: Any, tol: float = 1e-6) -> bool:
    try:
        for i in range(3):
            for j in range(3):
                if abs(float(m[i][j]) - (1.0 if i == j else 0.0)) > tol:
                    return False
        return True
    except Exception:
        return False


def _bone_relative_transform(o: Any, arm: Any, parent_name: str,
                             rest_pivot: Dict[str, List[float]],
                             centered_grid: bool,
                             fallback_rot: List[float]):
    """Compute exact (pivot, rotation, scale) of a BONE-parented object relative to bone head.

    Blender evaluates ``M_world(o) = M_arm @ M_bone @ T_tail @ M_parent_inverse @ M_basis``.
    Using ``M_rel = T_tail @ M_parent_inverse @ M_basis`` and ``decompose()`` handles:
    - arbitrary bone lengths & ``use_relative_parent``
    - arbitrary ``matrix_parent_inverse`` (e.g. ``Ctrl+P -> Bone`` Keep Transform)
    - arbitrary ``rotation_mode`` (XYZ/XZY/QUATERNION/AXIS_ANGLE)
    - negative and non-uniform object scales without reflection rotation corruption.
    """
    tail_len = bone_tail_offset(arm, parent_name)
    m_pi = getattr(o, "matrix_parent_inverse", None)
    m_basis = getattr(o, "matrix_basis", None)
    if m_pi is not None and m_basis is not None and parent_name in rest_pivot:
        if hasattr(m_basis, "decompose") and hasattr(m_pi, "__matmul__"):
            try:
                from mathutils import Matrix
                t_tail = Matrix.Translation((0.0, tail_len, 0.0))
                m_rel = t_tail @ m_pi @ m_basis
                loc_rel, quat_rel, scl_rel = m_rel.decompose()
                offset = _pivot_from_bl(loc_rel, True)
                pivot = [rest_pivot[parent_name][i] + offset[i] for i in range(3)]
                scl = (float(scl_rel[0]), float(scl_rel[1]), float(scl_rel[2]))
                compat = None
                if (getattr(o, "rotation_mode", None) == "XZY"
                        and _is_identity_rot3(m_pi)
                        and all(s > 0.0 for s in scl)):
                    compat = getattr(o, "rotation_euler", None)
                e = quat_rel.to_euler("XZY", compat) if compat is not None else quat_rel.to_euler("XZY")
                rotation = _rotation_from_euler_xzy(e)
                return pivot, rotation, scl
            except Exception:
                pass
        else:
            try:
                t_tail = np.eye(4, dtype=float)
                t_tail[1, 3] = tail_len
                m_rel = t_tail @ np.asarray(m_pi, dtype=float) @ np.asarray(m_basis, dtype=float)
                loc_rel = (float(m_rel[0, 3]), float(m_rel[1, 3]), float(m_rel[2, 3]))
                offset = _pivot_from_bl(loc_rel, True)
                pivot = [rest_pivot[parent_name][i] + offset[i] for i in range(3)]
                R = m_rel[:3, :3].copy()
                col_norms = [float(np.linalg.norm(R[:, i])) for i in range(3)]
                det_sign = -1.0 if float(np.linalg.det(R)) < 0.0 else 1.0
                scl = tuple(c * det_sign for c in col_norms)
                for i in range(3):
                    if abs(scl[i]) > 1e-12:
                        R[:, i] /= scl[i]
                e = _mat_to_euler_xzy(R)
                rotation = _rotation_from_euler_xzy(e) if e is not None else list(fallback_rot)
                return pivot, rotation, scl
            except Exception:
                pass

    # Fallback path (offline fakes without matrix_basis or missing rest_pivot)
    loc = tuple(float(x) for x in o.location)
    pivot = _pivot_from_bl((loc[0], loc[1] + tail_len, loc[2]), centered_grid)
    if m_pi is not None and parent_name in rest_pivot:
        local = (loc[0], loc[1], loc[2], 1.0)
        rel_p = [sum(float(m_pi[i][j]) * local[j] for j in range(4)) for i in range(3)]
        rel_p[1] += tail_len
        offset = _pivot_from_bl(rel_p, True)
        pivot = [rest_pivot[parent_name][i] + offset[i] for i in range(3)]
    scl = tuple(float(x) for x in (getattr(o, "scale", None) or (1.0, 1.0, 1.0)))
    rotation = list(fallback_rot)
    if getattr(o, "rotation_mode", None) == "XZY":
        try:
            rotation = _rotation_from_euler_xzy(o.rotation_euler)
        except Exception:
            pass
    elif m_basis is not None:
        e = _mat_to_euler_xzy(m_basis)
        if e is not None:
            rotation = _rotation_from_euler_xzy(e)
    return pivot, rotation, scl


def _root_relative_transform(o: Any, arm: Any, centered_grid: bool,
                             fallback_rot: List[float]):
    """Compute (pivot, rotation, scale) for a managed mesh parented to root/armature object."""
    m_obj = getattr(o, "matrix_world", None)
    m_arm = getattr(arm, "matrix_world", None)
    if m_obj is not None and hasattr(m_obj, "decompose"):
        try:
            inv_arm = _mat_inv(m_arm) if m_arm is not None else None
            m_rel = (inv_arm @ m_obj) if inv_arm is not None else m_obj
            loc_rel, quat_rel, scl_rel = m_rel.decompose()
            pivot = _pivot_from_bl(loc_rel, centered_grid)
            rotation = _rotation_from_euler_xzy(quat_rel.to_euler("XZY"))
            scl = (float(scl_rel[0]), float(scl_rel[1]), float(scl_rel[2]))
            return pivot, rotation, scl
        except Exception:
            pass
    loc = tuple(float(x) for x in getattr(o, "location", (0.0, 0.0, 0.0)))
    pivot = _pivot_from_bl(loc, centered_grid)
    scl = tuple(float(x) for x in (getattr(o, "scale", None) or (1.0, 1.0, 1.0)))
    rotation = list(fallback_rot)
    if getattr(o, "rotation_mode", None) == "XZY":
        try:
            rotation = _rotation_from_euler_xzy(o.rotation_euler)
        except Exception:
            pass
    return pivot, rotation, scl


def native_texture_size(objects):
    """Use a shared logical UV grid even when not all boxes have a material."""
    from . import model_uv
    sizes = set()
    edge = 16
    for obj in objects:
        meta = obj.get('blockblend_bb', {})
        size = _mc_texture_size(obj, meta.get('texture_size'), meta.get('texture'))
        if size:
            sizes.add(tuple(size))
        elif model_uv.is_cube(obj):
            edge = max(edge, *model_uv.resolution(obj))
    if len(sizes) > 1:
        raise ValueError('所选方块的 UV 画布尺寸不同，请先统一贴图或分别导出')
    return next(iter(sizes), (edge, edge))


def native_cube_metadata(o, texture_size=None):
    """Transient export defaults. Never write IDs to ordinary Blender objects."""
    from . import box_uv, model_uv
    sv = dict(_as_dict(o.get('blockblend_bb')) or {})
    sv.update(id=_stable_id(o.name, 'c'), uv_convention='blockbench', native=True)
    sv.setdefault('size', list(model_uv.dimensions(o)))
    sv.setdefault('texture_size', _mc_texture_size(o) or texture_size or model_uv.resolution(o))
    if o.data.uv_layers.active is None:
        sv['box_uv'] = [0, 0]
        sv['uv'] = box_uv.box_faces(model_uv.dimensions(o), mirror=sv.get('mirror', False))
        sv.pop('uv_faces', None)
    return sv


def cube_snapshot(o, sv, pivot, rotation, scl, bone_ref, *, standalone):
    """Shared signed geometry and UV conversion for bound and ordinary objects."""
    inflate = get_cube_inflate(o)
    size = [float(x) for x in (sv.get("size") or [0.0, 0.0, 0.0])]
    size_sign = cube_render.signs(size, inflate)
    origin = [float(x) for x in (sv.get("origin") or [0.0, 0.0, 0.0])]
    key = None
    try:
        data = o.data
        if data is not None and hasattr(data, "vertices"):
            key = _size_cache_key(o, data, scl, size_sign, inflate)
    except Exception:
        data = None
    cached = _size_cache.get(key) if key is not None else None
    if cached is not None:
        size = list(cached[0])
        c_model = cached[1]
        origin = [pivot[i] + c_model[i] - size[i] / 2.0
                  for i in range(3)]
    else:
        verts = None
        try:
            if data is not None and hasattr(data, "vertices"):
                verts = [v.co for v in data.vertices]
        except Exception:
            verts = None
        if verts is not None and len(verts) >= 8:
            try:
                size, origin = _size_origin_from_verts(verts, scl, pivot,
                                                       size_sign, inflate)
                if key is not None:
                    c_model = tuple(origin[i] - pivot[i] + size[i] / 2.0
                                    for i in range(3))
                    _size_cache[key] = (size, c_model)
            except Exception:
                pass
    uv: Optional[Dict[str, Any]] = None
    raw_uv = sv.get("uv")
    raw_faces = sv.get("uv_faces")
    # 优先从当前 Blender UV 层反推（BB 约定走 _bb_cube_uv，原版 mcblend 走 _mc_cube_uv）。
    # 无法严格识别时回退导入存值，避免 UV 编辑异常把 Blockbench 面数据清空。
    if sv.get("uv_convention") == "blockbench":
        current_uv = _bb_cube_uv(
            o, sv.get("texture_size"), scl=scl, stored_tex=sv.get("texture"),
            size_sign=tuple(size_sign))
    else:
        current_uv = _mc_cube_uv(
            o, sv.get("texture_size"), bool(sv.get("mirror", False)),
            stored_tex=sv.get("texture"))
    if standalone and sv.get('native') and current_uv is None and o.data.uv_layers.active:
        raise ValueError(f'{o.name} 的 UV 无法表示为矩形，请整理 UV 或生成箱型 UV')
    if current_uv is not None:
        if isinstance(raw_faces, dict):
            uv = {}
            for side, orig_face in raw_faces.items():
                if isinstance(orig_face, dict) and orig_face.get("enabled") is False:
                    # Preserve explicit disabled metadata if caller provided it.
                    uv[side] = dict(orig_face)
                    continue
                face = current_uv.get(side)
                if face is None:
                    continue
                merged = dict(face)
                if isinstance(orig_face, dict) and "enabled" in orig_face:
                    merged["enabled"] = bool(orig_face["enabled"])
                uv[side] = merged
        else:
            uv = current_uv
    elif isinstance(raw_faces, dict):
        uv = raw_faces
    elif isinstance(raw_uv, dict) and raw_uv:
        uv = {}
        for side, rect in raw_uv.items():
            uv[side] = {"uv": [float(x) for x in rect], "rotation": 0}
    cube_tex = sv.get("texture")
    try:
        mats = getattr(data, "materials", None) if data is not None else None
        if mats and len(mats) > 0:
            mname = getattr(mats[0], "name", None)
            if mname:
                cube_tex = str(mname)
    except Exception:
        pass
    if standalone:
        image = texture_image(data)
        if image is not None:
            cube_tex = image.name
    cube = {
        "id": sv.get("id") or _stable_id(o.name, "c"),
        "name": o.name,
        "bone": bone_ref,
        "origin": origin,
        "size": size,
        "pivot": pivot,
        "rotation": rotation,
        "inflate": inflate,
        **({"mirror": bool(sv["mirror"])} if "mirror" in sv else {}),
        "uv": uv,
        "texture": cube_tex,
        "texture_size": _mc_texture_size(o, sv.get("texture_size"), stored_tex=sv.get("texture")) or sv.get("texture_size"),
        "visibility": _cube_visible(o),
    }
    if standalone and sv.get('box_uv') is not None:
        from .bedrock_uv import grid_value, moved_box
        box = moved_box(uv, size, sv.get('mirror'))
        if box is not None:
            cube['box_uv'] = box
            # Keep the model center and the floored box layout consistent
            # when Blender's rotation decomposition loses a fraction of a pixel.
            stable = [grid_value(v) for v in size]
            if stable != size:
                cube['size'] = stable
            cube['origin'] = [x+(before-after)*.5
                              for x, before, after in zip(origin, size, stable)]
    return cube


def serialize_mc_scene(scene: Any, scale: float = 16.0,
                       anim_dirty: bool = True,
                       return_ignored: bool = False,
                       time_mode: Any = None, *, arm: Any = None,
                       include_animations: bool = True, standalone: bool = False,
                       preview_channels=None) -> Any:
    """mcblend 场景 → SyncPayload（从 Blender 当前状态反推 BB 值）。

    scene 兼容 dict 形式（{"objects": [...], "name": ...}，离线测试用）。
    anim_dirty：动画懒算（watcher 传 _anim_dirty）。
    return_ignored=True 时返回 (payload, ignored_mesh)。
    time_mode 已废弃（一律秒）；保留关键字以免 Blender 热重载仍跑旧 watcher。
    """
    if isinstance(scene, dict):
        objects = scene["objects"]
    else:
        objects = getattr(scene, "objects", [])
    armatures = [o for o in objects if getattr(o, "type", None) == 'ARMATURE']
    if not armatures:
        empty = _empty_payload(scene, scale)
        return (empty, 0) if return_ignored else empty
    managed = [o for o in armatures if o.get("blockblend_bb_bones") is not None]
    if arm is None:
        arm = _select_armature(scene, objects, armatures, managed)
    native = standalone and arm.get("blockblend_bb_bones") is None
    plain_boxes = native or (standalone and arm.get('blockblend_native_rig'))
    stored_bones = _as_dict(arm.get("blockblend_bb_bones")) or {}
    if plain_boxes:
        texture_size = native_texture_size(o for o in objects
                                           if o.type == 'MESH' and o.parent is arm)
    if native:
        stored_bones = {b.name: {'id': _stable_id(b.name, 'b')} for b in _bones_of(arm)}
    elif managed or standalone:
        stored_bones = _sync_bone_identity(arm, stored_bones)
        _dedupe_cube_identity(objects, arm)
    # F2.6（2026-08-23）：角点原点工程（Java）标记——jsonimport 建 armature
    # 时写入（centered_grid=false，坐标已 X/Z −8 居中）。缺失 = 居中工程
    #（Bedrock 等），不偏移（旧行为）。
    centered_grid = bool(arm.get("blockblend_centered_grid", True))

    bones, bone_id_by_name, rest_pivot, rest_rot, rest_pivot_local = \
        _collect_bone_rest(arm, stored_bones, centered_grid)
    # 几何 bone 反推（_collect_bone_rest 已算 pivot/rotation 与动画 rest）
    # 补充 parent 引用：parent 必须是 bone **id**（BB 端 resolveBone 按 id
    # 解析）——用名字会让所有父引用 miss → 全挂到 outliner 根（用户实测
    # 2026-08-21「所有 bone 到最顶层」）。与 cube.bone 同规则。
    for b in _bones_of(arm):
        sv = _as_dict(stored_bones.get(b.name))
        if not sv or bone_id_by_name[b.name] == BB_ROOT:
            continue  # 用户自建骨骼（无存值）不参与同步
        parent = anim_bake.synced_parent(b, bone_id_by_name)
        bones.append({
            "id": bone_id_by_name[b.name],
            "name": b.name,
            # parent 必须是 bone **id**（BB 端 resolveBone 按 id 解析）——
            # 用名字会让所有父引用 miss → 全挂到 outliner 根（用户实测
            # 2026-08-21「所有 bone 到最顶层」）。与 cube.bone 同规则。
            "parent": bone_id_by_name[parent.name] if parent else BB_ROOT,
            "pivot": list(rest_pivot[b.name]),
            "rotation": list(rest_rot[b.name]),
            "visibility": not getattr(b, "hide", False),
        })
        if standalone and sv.get('mirror'):
            bones[-1]['mirror'] = True
        if sv.get('has_locators'):
            bones[-1]['locators'] = []

    cubes: List[Dict[str, Any]] = []
    meshes: List[Dict[str, Any]] = []
    by_name = {b['name']: b for b in bones}
    loc_ids = set()
    for o in objects:
        if (getattr(o, 'type', None) == 'EMPTY' and getattr(o, 'parent', None) == arm
                and o.get('blockblend_type') == 'locator' and o.parent_bone in by_name):
            bone = by_name[o.parent_bone]
            if 'locators' not in bone and not native:
                arm['blockblend_bb_bones'][o.parent_bone]['has_locators'] = True
            bone.setdefault('locators', [])
            uid = o.get('blockblend_id')
            if native:
                uid = _stable_id(o.name, 'locator_')
            elif not uid or uid in loc_ids:
                uid = str(uuid.uuid4())
                o['blockblend_id'] = uid
            loc_ids.add(uid)
            pos, rotation, _ = _bone_relative_transform(
                o, arm, o.parent_bone, rest_pivot, centered_grid, [0, 0, 0])
            name = (o['blockblend_locator_name'] if o.get('blockblend_import_name') == o.name
                    else o.name)
            bone['locators'].append(dict(id=uid, name=name, position=pos, rotation=rotation,
                ignore_inherited_scale=bool(o.get('ignore_inherited_scale'))))
            continue
        if getattr(o, "type", None) != 'MESH':
            continue
        parent_obj = getattr(o, "parent", arm)
        parent_type = getattr(o, "parent_type", None)
        sv = _as_dict(o.get("blockblend_bb"))
        is_bone_child = (parent_type == 'BONE' and parent_obj is arm)
        if plain_boxes and parent_obj is not arm:
            continue
        if sv and sv.get('native') and parent_obj is None:
            # A standalone UV edit must never attach an unrelated box to a rig.
            continue
        # Managed cube/mesh unparented (Alt+P) or parented to arm as OBJECT -> move cleanly to bb_root.
        is_root_managed = (
            bool(sv) and (
                parent_obj is None
                or (parent_obj is arm and parent_type != 'BONE')
            )
        )
        if not is_bone_child and not is_root_managed and not (plain_boxes and parent_obj is arm):
            continue
        if plain_boxes:
            from . import model_uv
            if not model_uv.is_cube(o):
                raise ValueError(f'{o.name} 不是规则立方体。原生骨架导出需要刚性绑定的方块')
            sv = native_cube_metadata(o, texture_size)
        elif not sv:
            # 绑定到已管理 armature 骨骼的新 Blender 网格：严格轴对齐 6 面盒子识别为
            # cube（基岩版无需 MesHY 即可同步），其余自由拓扑识别为 poly mesh。
            if not managed:
                continue
            if _is_strict_box_mesh(o):
                sv = {
                    "id": "c" + uuid.uuid4().hex,
                    "origin": [0.0, 0.0, 0.0],
                    "size": [1.0, 1.0, 1.0],
                    "pivot": [0.0, 0.0, 0.0],
                    "rotation": [0.0, 0.0, 0.0],
                    "inflate": 0.0,
                    "uv_convention": "blockbench",
                }
            else:
                sv = {"type": "mesh", "id": "m" + uuid.uuid4().hex,
                      "texture_size": [16, 16]}
            o["blockblend_bb"] = sv
        if getattr(o, "mode", None) == 'EDIT':
            # The edit BMesh is not written to Mesh.vertices until explicitly flushed.
            o.update_from_editmode()
            clear_size_cache()
        parent_name = getattr(o, "parent_bone", "") if is_bone_child else ""
        bone_ref = bone_id_by_name.get(parent_name, BB_ROOT) if is_bone_child else BB_ROOT
        fallback_rot = [float(x) for x in (sv.get("rotation") or [0.0, 0.0, 0.0])]
        if is_bone_child:
            pivot, rotation, scl = _bone_relative_transform(
                o, arm, parent_name, rest_pivot, centered_grid, fallback_rot)
        else:
            pivot, rotation, scl = _root_relative_transform(
                o, arm, centered_grid, fallback_rot)
        if sv.get("type") == "mesh":
            from .polymesh import blender_to_element
            element = blender_to_element(
                o, sv, pivot, rotation, bone_ref, scale_override=scl)
            element["id"] = sv.get("id") or _stable_id(o.name, "m")
            element["visibility"] = _cube_visible(o)
            meshes.append(element)
            continue
        cubes.append(cube_snapshot(o, sv, pivot, rotation, scl, bone_ref, standalone=standalone))

    # 动画（阶段 3）：pose bone 通道 → keyframe delta（F3，2026-08-23）
    from . import molang_preview
    animations, ignored_mesh = [], 0
    if include_animations:
        with molang_preview.pause(), molang_preview.authored_pose(scene, arm):
            animations, ignored_mesh = _serialize_pose_animations(
                scene, arm, scale, anim_dirty,
                bone_id_by_name, rest_rot, rest_pivot_local, centered_grid, standalone=standalone,
                preview_channels=preview_channels, native=native)

    payload = {
        "protocol": "blockblend", "version": 3, "source": "blender",
        "scene_id": scene.name if native else _scene_id(scene), "scale": float(scale),
        "bones": bones, "cubes": cubes, "meshes": meshes,
        "animations": animations,
    }
    _apply_rig_transform(payload, arm, centered_grid)
    if meshes:
        payload["version"] = 4
    if return_ignored:
        return payload, ignored_mesh
    return payload


def serialize_pose_preview(scene: Any, scale: float = 16.0, *, scoped=False) -> Optional[Dict[str, Any]]:
    """当前帧 pose delta（BL Pose Mode 操作同步，2026-08-23）。

    所有已同步 bone 的当前 pose 相对 rest 的 delta（rotation/position/scale），
    **不依赖 action/keyframe**——不插帧的摆动也能同步（BB 端纯预览不落
    数据，见设计文档 D3 pose 预览）。返回 {frame, time, bones: {id: {...}}}；
    无 armature / 无已同步 bone 时返回 None。

    scoped 模式为当前动画帧采集全量参考值（含零值和骨骼自身 basis）。
    watcher 只把偏离参考值的骨骼变换送到协议层。

    time 按 mcblend frame_to_t（BL 当前帧驱动）：
    time = max(frame − 1, 0)/fps，BB 端把播放头设到此时间。
    """
    if isinstance(scene, dict):
        objects = scene["objects"]
        active = None
    else:
        objects = getattr(scene, "objects", [])
        try:
            import bpy  # 延迟 import：离线测试无 bpy
            active = getattr(bpy.context, "active_object", None)
        except Exception:
            active = None
    armatures = [o for o in objects if getattr(o, "type", None) == 'ARMATURE']
    if not armatures:
        return None
    # 与完整序列化共用活动模型选择：显式场景选择优先，其次当前活动
    # armature，最后才回退首个模型。多模型场景不能因为列表顺序变化而
    # 把另一套模型的 pose 发到 Blockbench。
    arm = _select_armature(scene, objects, armatures,
                           [o for o in armatures
                            if o.get("blockblend_bb_bones") is not None],
                           active=active)
    stored_bones = _as_dict(arm.get("blockblend_bb_bones")) or {}
    centered_grid = bool(arm.get("blockblend_centered_grid", True))
    _, bone_id_by_name, _rest_pivot_abs, rest_rot, rest_pivot_local = \
        _collect_bone_rest(arm, stored_bones, centered_grid)
    # pose_bone.matrix 是 depsgraph **求值结果**，不是存储值——直接读
    # arm.pose.bones 拿到的可能是未求值的旧 pose（rest）→ 用户操作全 0
    #（2026-08-23 实测：转 arm 但 delta 全 0，仅 3 个 bone 有 1e-7 浮点噪声）。
    # 必须从 evaluated depsgraph 读取（求值后反映当前 pose 编辑）。
    pose_bones = arm.pose.bones
    try:
        import bpy  # 延迟 import：离线测试无 bpy
        dg = bpy.context.evaluated_depsgraph_get()
        # Depsgraph.id_eval_get(id) 返回数据块的求值版本（标准 API）。
        # dg.objects.get(name) 在 Depsgraph 上不可靠（可能返回 None）→
        # 回退未求值 pose → 操作全 0（2026-08-23 实测）。
        eval_arm = dg.id_eval_get(arm) if dg is not None else None
        if eval_arm is not None and hasattr(eval_arm, "pose") \
                and getattr(eval_arm.pose, "bones", None):
            pose_bones = eval_arm.pose.bones
        elif dg is not None:
            # depsgraph 在但求值失败：禁止回退 rest。回退会发归零包，
            # 与下一拍 live pose 交替 = BB 闪回 rest（2026-08-26）。
            return None
    except Exception:
        pass
    global _pose_last_sent
    bones_out: Dict[str, Any] = {}
    zero_out: Dict[str, Any] = {}
    basis_out = {}
    for bname, bid in bone_id_by_name.items():
        try:
            pb = pose_bones[bname]
        except (KeyError, AttributeError):
            continue
        if scoped:
            basis = getattr(pb, "matrix_basis", None)
            if basis is not None:
                basis_out[bid] = tuple(float(axis) for row in basis for axis in row)
        rot = _pose_rotation_delta(pb, rest_rot, bname, managed=bone_id_by_name)
        pos = _pose_position_delta(pb, rest_pivot_local, bname, centered_grid,
                                   managed=bone_id_by_name)
        scl = _pose_scale_delta(pb, managed=bone_id_by_name)
        # **只发 delta 非 0 的 bone**（操作粒度，2026-08-23 用户决策）：
        # 只移动 arm 时子 bone delta=0 不进 payload → BB 端完全不碰子节点
        #（此前全量发送，BB 对 delta=0 的子也 set(fix+0)，覆盖子原有显示/动画
        # 值 = 「子被连带移动」）。scale 的 rest 基准是 1（比值），非 0 判断
        # 用 |v−1|。零判定用相对 rest 的 float32 噪声阈值（_pose_delta_zero）：
        # 静止 armature 的 evaluated pose 也有 ~1e-7 噪声，1e-9 会把噪声当
        # 「变化」→ 空场景每 50ms 发一次噪声 pose 预览 + 回声日志刷屏。
        if not scoped and _pose_delta_zero(rot, pos, scl,
                            rest_rot.get(bname, [0.0, 0.0, 0.0]),
                            rest_pivot_local.get(bname, [0.0, 0.0, 0.0])):
            # delta 全 0：上次发过该 bone → 发送归零（ESC/复位，2026-08-23
            # 用户实测「ESC 取消 BB 不恢复」）；上次没发过 → 不碰（操作粒度）。
            if _pose_last_sent is not None and bid in _pose_last_sent:
                zero_out[bid] = {
                    "rotation": [0.0, 0.0, 0.0],
                    "position": [0.0, 0.0, 0.0],
                    "scale": [1.0, 1.0, 1.0],
                }
            continue
        bones_out[bid] = {
            "rotation": rot,
            "position": pos,
            "scale": scl,
        }
    if not scoped:
        if not bones_out and not zero_out:
            return None
        nonzero = set(bones_out)
        bones_out.update(zero_out)
        _pose_last_sent = nonzero or None
    from . import animlib
    frame = float(getattr(scene, "frame_current_final",
                          getattr(scene, "frame_current", 1)))
    fps = effective_fps(scene)
    return {
        "frame": frame,
        "time": round(frame_to_time(frame, fps, animlib.time_origin(scene, arm)), 4),
        "armature": getattr(arm, "name", "?"),
        "bones": bones_out,
        **({"basis": basis_out} if scoped else {}),
    }
