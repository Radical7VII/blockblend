"""mcblend 场景 → SyncPayload（BL→BB 推送，阶段 2：几何）。

mcblend 场景：armature 骨骼 + cube 挂 BONE parent（keep-transform + 不翻 X
[x,z,y]/16）。序列化**从 Blender 当前状态反推** BB 值（编辑检测）——不再只读
jsonimport 存的原始 BB 值（blockblend_bb / blockblend_bb_bones），否则用户在
Blender 移动/旋转/缩放后 payload 不变、BB 无反应（2026-08-21 修）。

反推数学（与 jsonimport 构建互逆，见 CLAUDE.md「坐标系」）：
- cube.pivot（相对 bone 的 BB 内部坐标）= (−loc.x·16, loc.z·16, loc.y·16)，
  loc = obj.location（BONE 空间，BL 坐标）。
- cube.rotation（BB 内部，度）= (−deg(E.x), deg(E.z), deg(E.y))，
  E = obj.rotation_euler（'XZY' 序，弧度；jsonimport 建对象已设 rotation_mode）。
- cube.size = 8 顶点范围 × 16 − 2·inflate（swap 回内部序），符号沿用存值
  （负 size = 镜像）；cube.origin = pivot + 盒中心(模型坐标) − size/2。
- bone.pivot（BB 内部绝对）= (−head.x·16, head.z·16, head.y·16)，
  head = bone.head_local（object mode 读 rest）。bone.rotation 从
  matrix_local 的旋转（'XZY' 欧拉）反推。

无存值的用户自建对象不参与同步（同前）；存值兜底：inflate/uv/texture/
texture_size/visibility（阶段 2 不做 UV/可见性编辑检测），rotation_mode 非
'XZY' 或矩阵不可解（万向锁）时 rotation 回退存值。bone/cube id 优先用
jsonimport 存的 payload id（与 BB 端一致，增量引用命中），缺省按对象名
sha1 生成。动画暂空（阶段 3 迁移 pose bone）。
"""
import hashlib
import math
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from .jsonimport import BONE_TAIL_LENGTH

BB_ROOT = "bb_root"


def _stable_id(name: str, prefix: str) -> str:
    """按对象名稳定 id：同一场景重复序列化 id 不变（BB 端复用/对账）。"""
    return prefix + hashlib.sha1(name.encode("utf-8")).hexdigest()[:12]


def _scene_id(scene: Any) -> str:
    name = getattr(scene, "name", "untitled")
    bid = getattr(scene, "blockblend_id", "") or ""
    return bid or name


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
    abs_size = [rng[0] * 16.0 - 2.0 * inflate,
                rng[2] * 16.0 - 2.0 * inflate,
                rng[1] * 16.0 - 2.0 * inflate]
    size = [sign[i] * abs(abs_size[i]) for i in range(3)]
    center = (mn + mx) / 2.0
    # 盒中心（模型内部，相对 bone）= 翻 X(mc_vec⁻¹(center))：x 轴翻号
    c_model = [-float(center[0]) * 16.0, float(center[2]) * 16.0,
               float(center[1]) * 16.0]
    origin = [pivot_bl[i] + c_model[i] - size[i] / 2.0 for i in range(3)]
    return size, origin


def serialize_mc_scene(scene: Any, scale: float = 16.0) -> Dict[str, Any]:
    """mcblend 场景 → SyncPayload（从 Blender 当前状态反推 BB 值）。

    scene 兼容 dict 形式（{"objects": [...], "name": ...}，离线测试用）。
    """
    if isinstance(scene, dict):
        objects = scene["objects"]
    else:
        objects = getattr(scene, "objects", [])
    armatures = [o for o in objects if getattr(o, "type", None) == 'ARMATURE']
    if not armatures:
        return _empty_payload(scene, scale)
    arm = armatures[0]
    stored_bones = _as_dict(arm.get("blockblend_bb_bones")) or {}
    # F2.6（2026-08-23）：角点原点工程（Java）标记——jsonimport 建 armature
    # 时写入（centered_grid=false，坐标已 X/Z −8 居中）。缺失 = 居中工程
    #（Bedrock 等），不偏移（旧行为）。
    centered_grid = bool(arm.get("blockblend_centered_grid", True))

    bones: List[Dict[str, Any]] = [{
        "id": BB_ROOT, "name": BB_ROOT, "parent": None,
        "pivot": [0.0, 0.0, 0.0], "rotation": [0.0, 0.0, 0.0],
    }]
    # bone 稳定 id：jsonimport 存的 payload id 优先（与 BB 端一致，增量
    # 推送 cube.bone 引用才能命中），缺省（旧对象/bbmodel 导入）按名 hash。
    bone_id_by_name: Dict[str, str] = {}
    # 所有 bone 的 rest 矩阵（含用户自建——作为父引用参与局部旋转计算）
    bone_matrices: Dict[str, Any] = {}
    for b in arm.data.bones:
        sv = _as_dict(stored_bones.get(b.name))
        if sv:
            bone_id_by_name[b.name] = (sv.get("id") or _stable_id(b.name, "b"))
        try:
            bone_matrices[b.name] = b.matrix_local
        except Exception:
            bone_matrices[b.name] = None
    for b in arm.data.bones:
        sv = _as_dict(stored_bones.get(b.name))
        if not sv:
            continue  # 用户自建骨骼（无存值）不参与同步
        pivot = [float(x) for x in (sv.get("pivot") or [0.0, 0.0, 0.0])]
        rotation = [float(x) for x in (sv.get("rotation") or [0.0, 0.0, 0.0])]
        # 编辑检测：rest bone 位置/方向（object mode 读 head_local/matrix_local）。
        # rotation 是**相对父**的局部旋转（BB 端 bone rotation 局部语义）——
        # 用父矩阵逆左乘自身（M_parent⁻¹ @ M_self）消掉父旋转；直接用世界
        # 旋转会让父转 θ、子继承 θ 又被写 θ → BB 端叠成 2θ 持续弯曲
        # （用户实测「left arm z-18，left fore arm 也被设 z-18」2026-08-21）。
        try:
            head = b.head_local
            pivot = _pivot_from_bl(head, centered_grid)
        except Exception:
            pass
        try:
            m_self = bone_matrices.get(b.name)
            if m_self is None:
                raise ValueError("no bone matrix")
            m_parent = (bone_matrices.get(b.parent.name)
                        if b.parent is not None else None)
            rel = m_self if m_parent is None else (
                _mat_inv(m_parent) @ m_self)
            if rel is None:
                raise ValueError("no parent inverse")
            e = _mat_to_euler_xzy(rel)
            if e is not None:
                rotation = _rotation_from_euler_xzy(e)
        except Exception:
            pass
        bones.append({
            "id": bone_id_by_name[b.name],
            "name": b.name,
            # parent 必须是 bone **id**（BB 端 resolveBone 按 id 解析）——
            # 用名字会让所有父引用 miss → 全挂到 outliner 根（用户实测
            # 2026-08-21「所有 bone 到最顶层」）。与 cube.bone 同规则。
            "parent": (bone_id_by_name.get(b.parent.name, BB_ROOT)
                       if b.parent else BB_ROOT),
            "pivot": pivot,
            "rotation": rotation,
        })

    cubes: List[Dict[str, Any]] = []
    for o in objects:
        if getattr(o, "type", None) != 'MESH':
            continue
        if getattr(o, "parent_type", None) != 'BONE':
            continue  # 只处理 mcblend 导入的 cube
        sv = _as_dict(o.get("blockblend_bb"))
        if not sv:
            continue
        # 编辑检测：pivot 从 obj.location 反推（BONE 空间，相对 bone head）。
        # jsonimport 的 keep-transform + head−tail 校正会在 location 残留
        # −tail（bone-local Y 分量，实测恒 −BONE_TAIL_LENGTH，与骨旋转轴
        # 无关，2026-08-22 真实 Blender 五种旋转实测）。不补回的话推回 BB
        # 的 pivot/origin 整体偏移 −0.3×16 = −4.8px（BB Z），cube 在 BB 里
        # 错位——拉取进 Blender 视觉正常（world 被校正回正确位），只有
        # BL→BB 反推暴露。与 jsonimport.BONE_TAIL_LENGTH 同源。
        loc = tuple(float(x) for x in o.location)
        pivot = _pivot_from_bl(
            (loc[0], loc[1] + BONE_TAIL_LENGTH, loc[2]), centered_grid)
        size_sign = [1 if float(x) >= 0 else -1
                     for x in (sv.get("size") or [0.0, 0.0, 0.0])]
        inflate = float(sv.get("inflate") or 0.0)
        size = [float(x) for x in (sv.get("size") or [0.0, 0.0, 0.0])]
        origin = [float(x) for x in (sv.get("origin") or [0.0, 0.0, 0.0])]
        verts = None
        try:
            data = o.data
            if data is not None and hasattr(data, "vertices"):
                verts = [v.co for v in data.vertices]
        except Exception:
            verts = None
        if verts is not None and len(verts) >= 8:
            try:
                scl = tuple(getattr(o, "scale", None) or (1.0, 1.0, 1.0))
                size, origin = _size_origin_from_verts(verts, scl, pivot,
                                                       size_sign, inflate)
            except Exception:
                pass
        # 编辑检测：rotation 从 obj.rotation_euler（jsonimport 已设 'XZY'）
        rotation = [float(x) for x in (sv.get("rotation") or [0.0, 0.0, 0.0])]
        if getattr(o, "rotation_mode", None) == "XZY":
            try:
                rotation = _rotation_from_euler_xzy(o.rotation_euler)
            except Exception:
                pass
        uv: Optional[Dict[str, Any]] = None
        raw_uv = sv.get("uv")
        if isinstance(raw_uv, dict) and raw_uv:
            uv = {}
            for side, rect in raw_uv.items():
                uv[side] = {"uv": [float(x) for x in rect], "rotation": 0}
        cubes.append({
            "id": sv.get("id") or _stable_id(o.name, "c"),
            "name": o.name,
            "bone": bone_id_by_name.get(o.parent_bone or "", BB_ROOT),
            "origin": origin,
            "size": size,
            "pivot": pivot,
            "rotation": rotation,
            "inflate": inflate,
            "uv": uv,
            "texture": sv.get("texture"),
            "texture_size": sv.get("texture_size"),
            "visibility": True,
        })

    return {
        "protocol": "blockblend", "version": 3, "source": "blender",
        "scene_id": _scene_id(scene), "scale": float(scale),
        "bones": bones, "cubes": cubes, "animations": [],
    }
