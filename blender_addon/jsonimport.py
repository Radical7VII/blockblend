"""JSON 离线导入：与 mcblend 原版（Nusiq/mcblend build_with_empties +
build_with_armature）逐项一致。

坐标系统与插件同步路径（coord.to_bl_vec 翻 X）**解耦**——mcblend 用
`[x, z, y]` swap 不翻 X、旋转 `(rx, rz, -ry)`（Euler 'XZY'）。2026-08-19
用户实测 JSON 导入效果与 mcblend 有偏差（X 镜像），要求完全一致，故本模块
不复用 apply_snapshot（翻 X 系统），全部按 mcblend 原版数学实现。只服务
`blockblend.import_json` 与 `blockblend.pull`（拉取统一走 mcblend 式导入），
不参与同步（对象不写 blockblend_id）。

UV/面拓扑复用 mcimport.py 的 mcblend 移植（CubePolygons/_set_uv/
default_uv_for，与坐标系统无关）。

顶层不 import bpy（离线 pytest 只测纯函数；构建函数内惰性 import）。

增量执行（2026-08-21）：`GeometryImport` 把构建拆成小块（bone/cube/
parent/rotation/edit_bone/keep_transform 单个工作项），modal 算子用
`step(n)` 分块驱动——导入不再一次性占死主进程，UI 可在块间重绘、ESC 可
取消。`import_geometry()` 保留为同步包装（一步跑完，测试/旧调用方）。
块粒度不影响结果：阶段顺序与单块实现一致，`view_layer.update()` 从每对象
一次降为阶段级 3 次（keep-transform 下 parenting 不改父矩阵，单次 flush
与逐对象 flush 读到相同值；headless 真机新旧实现逐对象矩阵对比验证）。
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple, Collection
import numpy as np

MINECRAFT_SCALE_FACTOR = 16.0

# armature 骨骼长度（edit_bone.head/tail 间隔）。**同步契约**：BONE parent 的
# cube 经 keep-transform + 校正（_P_CORRECT 直接改 BONE 空间 location 减 0.3，
# 2026-08-23 起；旧实现世界平移 head−tail 在带 X/Z 旋转父下有 R 依赖误差）
# 后，obj.location 会残留 −tail（bone-local Y，恒 −0.3，与骨旋转轴无关）
# ——serialize_mc 反推 pivot 时必须补回同一长度，否则推回 BB 的 pivot/origin
# 整体偏移 −0.3×16 = −4.8px（2026-08-22/08-23 真实 Blender 实测）。
# 改此值必须同步 serialize_mc。
BONE_TAIL_LENGTH = 0.3


# ── 纯函数（mcblend 原版数学，离线可测）────────────────────────────


def _mc_vec(v: Collection[float]) -> Tuple[float, float, float]:
    """MC → BL 位置向量（mcblend 原版，**不翻 X**）：`[x, z, y] / 16`。"""
    return (float(v[0]) / MINECRAFT_SCALE_FACTOR,
            float(v[2]) / MINECRAFT_SCALE_FACTOR,
            float(v[1]) / MINECRAFT_SCALE_FACTOR)


def _mc_rotation(r: Collection[float]) -> Tuple[float, float, float]:
    """MC 旋转（度）→ Euler('XZY') 分量（弧度）：`(rx, rz, -ry)`。mcblend
    _mc_rotate 原版：swap [[0,2,1]] 后 * [1,1,-1]（Y 翻号）。"""
    return (math.radians(float(r[0])),
            math.radians(float(r[2])),
            -math.radians(float(r[1])))


def _mc_set_size_positions(size: Collection[float],
                           inflate: float = 0.0) -> List[Tuple[float, float, float]]:
    """1×1×1 primitive cube 8 顶点 → 目标尺寸（mcblend _mc_set_size 原版）。

    返回 8 个顶点坐标（BL 分量）：`±(size[[0,2,1]]/2 + inflate) / 16`。
    顶点顺序与 mcblend（primitive_cube_add）一致。
    """
    pos_delta = (np.array(size, dtype=float)[[0, 2, 1]] / 2
                 + float(inflate)) / MINECRAFT_SCALE_FACTOR
    signs = ((-1, -1, -1), (-1, -1, 1), (-1, 1, -1), (-1, 1, 1),
             (1, -1, -1), (1, -1, 1), (1, 1, -1), (1, 1, 1))
    return [tuple(float(x) for x in (pos_delta * np.array(s))) for s in signs]


def _mc_set_size_positions_outward(size: Collection[float],
                                   inflate: float = 0.0) -> List[Tuple[float, float, float]]:
    """Like _mc_set_size_positions, keeping positive half-extents so negative-size
    mirrored cubes never invert polygon winding / normals in Blender."""
    half = np.array(size, dtype=float)[[0, 2, 1]] / 2.0
    pos_delta = np.abs(half + float(inflate)) / MINECRAFT_SCALE_FACTOR
    signs = ((-1, -1, -1), (-1, -1, 1), (-1, 1, -1), (-1, 1, 1),
             (1, -1, -1), (1, -1, 1), (1, 1, -1), (1, 1, 1))
    return [tuple(float(x) for x in (pos_delta * np.array(s))) for s in signs]


def _bb_default_uv_for(size: Collection[float], mirror: bool = False,
                       *, fractional: bool = False) -> Dict[str, Any]:
    """Blockbench exact box_uv layout (04-uv.md §6.1) in CubeFace.UVToLocal convention."""
    # Cube.size(axis, true) floors each signed extent. In particular a
    # negative fractional extent is rounded away from zero, not truncated.
    s0, s1, s2 = (float(n) if fractional else math.floor(float(n)+1e-7) for n in size)
    faces = {
        "east":  {"uv": [0.0, float(s2)],               "uv_size": [float(s2), float(s1)]},
        "north": {"uv": [float(s2), float(s2)],         "uv_size": [float(s0), float(s1)]},
        "west":  {"uv": [float(s2 + s0), float(s2)],    "uv_size": [float(s2), float(s1)]},
        "south": {"uv": [float(2 * s2 + s0), float(s2)], "uv_size": [float(s0), float(s1)]},
        "up":    {"uv": [float(s2 + s0), float(s2)],    "uv_size": [float(-s0), float(-s2)]},
        "down":  {"uv": [float(s2 + 2 * s0), 0.0],      "uv_size": [float(-s0), float(s2)]},
    }
    if mirror:
        for f in faces.values():
            f["uv"][0] += f["uv_size"][0]
            f["uv_size"][0] = -f["uv_size"][0]
        faces["east"], faces["west"] = faces["west"], faces["east"]
    return faces


def _apply_bb_cube_uv(mesh: Any, uv: Dict[str, Any], layer: Any,
                      tex_w: float, tex_h: float,
                      size_sign: Tuple[int, int, int] = (1, 1, 1)) -> None:
    """Write exact Blockbench CubeFace.UVToLocal UVs (incl. rotation, negative rect,
    and negative-size mirrored cubes) onto a canonical ±0.5 cube mesh.

    When ``size[i] < 0`` in Blockbench, ``BoxGeometry.setShape(from, to)`` places
    ``from[i]`` at the max coordinate and ``to[i]`` at the min coordinate, swapping
    opposing faces along axis ``i`` and flipping logical corner bit ``i``.
    """
    from . import coord
    if tex_w <= 0.0 or tex_h <= 0.0:
        return
    sx, sy, sz = (int(size_sign[0]), int(size_sign[1]), int(size_sign[2]))
    table = coord.face_corner_uv_map()
    uv_data = layer.data
    verts = mesh.vertices
    for poly in mesh.polygons:
        n = poly.normal
        # Map BB axis signs (sx, sy, sz) to BL local axes (BL X=BB X, BL Y=BB Z, BL Z=BB Y)
        n_adj = (float(n[0]) * sx, float(n[1]) * sz, float(n[2]) * sy)
        side = coord.face_from_local_normal(n_adj)
        face_data = uv.get(side)
        if not isinstance(face_data, dict):
            for li in poly.loop_indices:
                uv_data[li].uv = (0.0, 1.0)
            continue
        f_uv = face_data.get("uv") or [0.0, 0.0]
        f_sz = face_data.get("uv_size") or [0.0, 0.0]
        u0, v0 = float(f_uv[0]), float(f_uv[1])
        u1, v1 = u0 + float(f_sz[0]), v0 + float(f_sz[1])
        rot = int(face_data.get("rotation") or 0) // 90
        side_table = table[side]
        for vi, li in zip(poly.vertices, poly.loop_indices):
            co = verts[vi].co
            # BL -> BB: (-x, z, y); flip logical bit where size[i] < 0 (from > to)
            v_bb = (-float(co[0]), float(co[2]), float(co[1]))
            bits = (1 if v_bb[0] * sx > 0.0 else 0,
                    1 if v_bb[1] * sy > 0.0 else 0,
                    1 if v_bb[2] * sz > 0.0 else 0)
            u_idx, v_idx = coord.rot_uv_corner(side_table[bits], rot)
            u = u0 if u_idx == 0 else u1
            v = v0 if v_idx == 0 else v1
            uv_data[li].uv = (u / tex_w, 1.0 - v / tex_h)


def _mc_translate_delta(origin: Collection[float], size: Collection[float],
                        pivot: Collection[float]) -> Tuple[float, float, float]:
    """box 顶点整体平移量（mcblend _mc_translate 原版，**不翻 X**）：

    `(translation − pivot + size/2)`，各分量 swap [[0,2,1]] / 16。
    """
    pivot_offset = np.array(pivot, dtype=float)[[0, 2, 1]] / MINECRAFT_SCALE_FACTOR
    size_offset = (np.array(size, dtype=float)[[0, 2, 1]] / 2) / MINECRAFT_SCALE_FACTOR
    translation = np.array(origin, dtype=float)[[0, 2, 1]] / MINECRAFT_SCALE_FACTOR
    delta = translation - pivot_offset + size_offset
    return (float(delta[0]), float(delta[1]), float(delta[2]))


# ── 导入计划（纯数据，无 bpy，可离线单测）────────────────────────────


def _parse_cubes(bones: List[Dict[str, Any]]) -> List[Tuple[str, Dict[str, Any]]]:
    """bones → [(bone_name, cube_dict)]，mcblend 默认值语义。

    `_load_bone` 默认 mirror=False / inflate=0.0，cube 省略字段时继承
    （`_load_cube` default_mirror/default_inflate）；pivot 默认 (0,0,0)
    （不是 origin！）。
    """
    out: List[Tuple[str, Dict[str, Any]]] = []
    for b in bones:
        bname = str(b.get("name") or "bone")
        bone_mirror = bool(b.get("mirror") or False)
        bone_inflate = float(b.get("inflate") or 0.0)
        for i, c in enumerate(b.get("cubes") or []):
            if c.get("_blockblend_mesh") is not None:
                out.append((bname, c))
                continue
            cname = str(c.get("name") or f"{bname}.{i + 1}")
            out.append((bname, {
                "name": cname,
                "id": c.get("id"),
                "origin": [float(x) for x in (c.get("origin") or [0.0, 0.0, 0.0])],
                "size": [float(x) for x in (c.get("size") or [0.0, 0.0, 0.0])],
                "pivot": [float(x) for x in (c.get("pivot") or [0.0, 0.0, 0.0])],
                "rotation": [float(x) for x in (c.get("rotation") or [0.0, 0.0, 0.0])],
                "inflate": float(c.get("inflate", bone_inflate)),
                "mirror": bool(c.get("mirror", bone_mirror)),
                "uv": c.get("uv"),
                "texture": c.get("texture"),
                "_blockblend_faces": c.get("_blockblend_faces"),
                "_blockblend_texture_size": c.get("_blockblend_texture_size"),
                "_blockblend_visibility": c.get("_blockblend_visibility", True),
            }))
    return out


def _plan_import(geometry: Dict[str, Any], with_armature: bool = True,
                 textures: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """解析 geometry → 导入计划（纯数据，无 bpy，可离线单测）。

    返回各阶段工作项列表与纹理尺寸；阶段顺序 = mcblend 构建序列：
    textures → bones(Empty) → cubes(Mesh) → parenting → rotations →
    edit_bones → edit_bone_parents → keep_transform(重挂 armature) →
    校正。`GeometryImport` 按此列表分块执行；块数不影响结果。

    - bone_parents: [(bone_name, parent_name)]（Empty 层级）
    - cube_parents: [(cube_index, bone_name)]（cube → bone Empty）
    - bone_rotations / cube_rotations: 仅非零旋转（|rot| > 1e-9）
    - edit_bones / edit_parents: with_armature 时的骨骼名/层级
    - keep_transform: with_armature 时重挂 armature 的 cube 下标
    - centered_grid: 源工程坐标系是否居中（F2.6，2026-08-23）。loader 的
      私有标记 `_blockblend_centered_grid`（false = 角点原点工程，坐标已
      X/Z −8 居中）；缺失 = 居中（Bedrock/旧路径，不偏移）。
    """
    geo = _geometry(geometry)
    centered_grid = bool(geo.get("_blockblend_centered_grid", True))
    uv_space = geo.get("_blockblend_uv_space")
    desc = geo.get("description") or {}
    try:
        tex_w = int(desc.get("texture_width") or 16)
        tex_h = int(desc.get("texture_height") or 16)
    except (TypeError, ValueError):
        tex_w, tex_h = 16, 16
    bones = geo.get("bones") or []
    parsed_bones: List[Dict[str, Any]] = []
    for b in bones:
        parsed_bones.append({
            "name": str(b.get("name") or "bone"),
            "id": b.get("id"),
            "mirror": bool(b.get("mirror")),
            "pivot": [float(x) for x in (b.get("pivot") or [0.0, 0.0, 0.0])],
            "rotation": [float(x) for x in (b.get("rotation") or [0.0, 0.0, 0.0])],
            "parent": b.get("parent"),
            "visibility": b.get("_blockblend_visibility", True),
        })
    cubes = _parse_cubes(bones)
    from .polymesh import bedrock_to_element
    for b in bones:
        poly = b.get("poly_mesh")
        if not isinstance(poly, dict):
            continue
        element = bedrock_to_element(poly, tex_w, tex_h,
                                     f"{b.get('name') or 'bone'}.mesh")
        element["_blockblend_visibility"] = True
        cubes.append((str(b.get("name") or "bone"), {
            "name": element["name"], "id": None,
            "pivot": [0.0, 0.0, 0.0], "rotation": [0.0, 0.0, 0.0],
            "_blockblend_mesh": element,
        }))
    bone_names = {b["name"] for b in parsed_bones}
    return {
        "tex_w": tex_w,
        "tex_h": tex_h,
        "textures": list(textures or geo.get("_blockblend_textures") or []),
        "locators": [(b["name"], b.get("pivot", [0, 0, 0]), name, item)
                     for b in bones for name, item in b.get("locators", {}).items()
                     if with_armature],
        "bones": parsed_bones,
        "cubes": cubes,
        "bone_parents": [(b["name"], b["parent"]) for b in parsed_bones
                         if b["parent"] and b["parent"] in bone_names
                         and b["parent"] != b["name"]],
        "cube_parents": [(i, bname) for i, (bname, _c) in enumerate(cubes)
                         if bname in bone_names],
        "bone_rotations": [b["name"] for b in parsed_bones
                           if any(abs(x) > 1e-9 for x in b["rotation"])],
        "cube_rotations": [i for i, (_bname, c) in enumerate(cubes)
                           if any(abs(x) > 1e-9 for x in c["rotation"])],
        "edit_bones": [b["name"] for b in parsed_bones] if with_armature else [],
        "edit_parents": [(b["name"], b["parent"]) for b in parsed_bones
                         if with_armature and b["parent"]
                         and b["parent"] in bone_names],
        "keep_transform": list(range(len(cubes))) if with_armature else [],
        "centered_grid": centered_grid,
        "uv_space": uv_space,
        "stats": {"bones": len(parsed_bones),
                  "cubes": sum(c.get("_blockblend_mesh") is None for _, c in cubes),
                  **({"meshes": sum(c.get("_blockblend_mesh") is not None
                                     for _, c in cubes)}
                     if any(c.get("_blockblend_mesh") is not None
                            for _, c in cubes) else {})},
    }


def _geometry(geometry: Dict[str, Any]) -> Dict[str, Any]:
    """取 minecraft:geometry[0]（兼容 .bbmodel 转换的无包装结构）。"""
    geo_list = geometry.get("minecraft:geometry")
    if geo_list is not None:
        return geo_list[0] if isinstance(geo_list, list) and geo_list else geo_list
    return geometry


# ── 动画导入（BB→BL，2026-08-24：F3.1 反向，jsonimport 建 action/fcurve）──
#
# mcblend 场景动画挂 armature：fcurve data_path =
# `pose.bones["<名>"].rotation_euler / location / scale`（与 serialize_mc
# 正读 _pose_dp_re 一致）。pose bone 的 location/rotation_euler/scale 是
# **相对 rest 的 basis 增量**（rest 隐式 0/0/1）——与旧 Empty 体系
# （importer._write_bone_channels 的 rest+delta）不同，**不需要加 rest**：
# pose matrix = rest × basis，serialize_mc 正读时父逆相消 rest，round-trip
# 一致（拉取 → 编辑 → 推回数值原样）。
#
# 逆映射（serialize_mc 正读的严格逆，见 serialize_mc._pivot_from_bl /
# _rotation_from_euler_xzy / _pose_scale_delta）：
#   rotation:  rotation_euler = (-rad(d0), rad(d2), rad(d1))  （XZY 序，
#   Euler 槽位按字面轴；2026-09-06 修 y/z 反——见 _anim_rotation_to_bl）
#   position:  location       = (-d0/16, d2/16, d1/16)        （父空间位移，米）
#   scale:     scale          = (d0, d2, d1)                   （swap y/z）
# 不翻 X：动画 value 是 BB 内部坐标（snapshot.extractChannel 原样输出），
# 与几何路径（loader 翻 X + _mc_vec 组合）**不同**，直接套 _rotation_from_euler_xzy
# /_pivot_from_bl 的逆。**绝不可用 _mc_rotation/_mc_vec**（那是翻过 X 的
# bedrock 约定几何），否则动画方向与静止姿态镜像。

_ANIM_INTERP = {"linear": "LINEAR", "step": "CONSTANT",
                "catmullrom": "BEZIER", "bezier": "BEZIER"}


def _anim_rotation_to_bl(v: Collection[float]) -> Tuple[float, float, float]:
    """BB 内部 rotation delta（度）→ pose bone rotation_euler（弧度，XZY 序）。

    Euler('XZY') 槽位按字面轴 = (绕 X, 绕 Y, 绕 Z)；serialize_mc 正读
    _rotation_from_euler_xzy(e) = (-deg(e.x), deg(e.z), deg(e.y))（BB 内部
    y-up ↔ BL Z 轴旋转）。严格逆：写 euler = (-rad(d0), rad(d2), rad(d1))
    ——round-trip 导入 → 采样回读值逐轴原样（2026-09-06 headless 实测
    [0,10,0] 曾错落到 [0,0,10]：旧公式 (-r0,r1,r2) 把 y/z 槽位写反）。
    """
    return (-math.radians(float(v[0])), math.radians(float(v[2])),
            math.radians(float(v[1])))


def _anim_position_to_bl(v: Collection[float]) -> Tuple[float, float, float]:
    """BB 内部 position delta（像素）→ Blender 父空间位移（米）。

    serialize_mc._pivot_from_bl(loc) = (-lx·16, lz·16, ly·16)；逆：写
    (x,y,z) = (-d0/16, d2/16, d1/16) → 正读回 (d0, d1, d2)。
    """
    return (-float(v[0]) / MINECRAFT_SCALE_FACTOR,
            float(v[2]) / MINECRAFT_SCALE_FACTOR,
            float(v[1]) / MINECRAFT_SCALE_FACTOR)


def _anim_scale_to_bl(v: Collection[float]) -> Tuple[float, float, float]:
    """BB scale delta → Blender scale（serialize_mc._pose_scale_delta 的逆）。"""
    return (float(v[0]), float(v[2]), float(v[1]))


def _anim_frame_of(scene: Any, time: float, fps: float) -> float:
    """payload 时间（秒）→ Blender 帧号。mcblend：0s → 帧 1。"""
    from .coord import time_to_frame
    return time_to_frame(time, fps)


def _anim_fcurves_for(action: Any, arm: Any):
    """action 中 armature 的 fcurve 容器（兼容 4.4+ action slots）。

    4.3 及更早：action.fcurves 直接返回（共享）；4.4+：经 arm 的
    animation_data.action_slot 取 channelbag（importer._fcurves_for 同构，
    obj → armature）。arm 尚无 slot（新挂 action）时返回 None——调用方
    跳过清除/插值设置，keyframe_insert 会自动建 slot。
    """
    fcurves = getattr(action, "fcurves", None)
    if fcurves is not None:
        return fcurves
    try:
        from bpy_extras import anim_utils
    except ImportError:
        return None
    ad = getattr(arm, "animation_data", None)
    slot = getattr(ad, "action_slot", None) if ad is not None else None
    if slot is None:
        return None
    cb = anim_utils.action_get_channelbag_for_slot(action, slot)
    if cb is None:
        return None
    return getattr(cb, "fcurves", None)


def _anim_clear_bone_fcurves(action: Any, arm: Any, bone_name: str) -> None:
    """清空该 bone 在此 action 的旧 fcurves（更新场景复用 action）。

    只清 `pose.bones["<bone_name>"].*` 前缀的通道（同一 action 多 bone，
    互不影响）。新 action / 4.4+ 新 slot 尚无 channelbag 时跳过
    （keyframe_insert 会自动建 slot）。
    """
    fcs = _anim_fcurves_for(action, arm)
    if fcs is None:
        return
    prefix = f'pose.bones["{bone_name}"].'
    for fc in [f for f in list(fcs)
               if str(getattr(f, "data_path", "")).startswith(prefix)]:
        try:
            fcs.remove(fc)
        except (TypeError, ValueError):
            pass


def _anim_write_bone(scene: Any, arm: Any, action: Any, bone_name: str,
                     channels: Dict[str, Any], fps: float,
                     warnings: List[str],
                     sidecar: Optional[dict] = None) -> bool:
    """一个 payload animation 的单个 bone 三通道 → armature action fcurve。

    fcurve 值 = BB delta 直接映射（pose bone basis，rest 隐式 0/0/1，不加
    rest）。返回 True 表示写了任一数值通道。bone 不存在时跳过并记 warning。

    数值曲线的双值关键帧使用相邻子帧表示跳变，源轨道保存在 sidecar。
    Molang 表达式留在 sidecar 供本地预览求值，导出时按轨道合并。
    """
    try:
        pb = arm.pose.bones[bone_name]
    except (KeyError, AttributeError, TypeError):
        warnings.append(f"动画: bone {bone_name} 不存在，跳过")
        return False
    ad = getattr(arm, "animation_data", None)
    if ad is None:
        ad = arm.animation_data_create()
    ad.action = action
    # 更新场景：清空该 bone 旧 fcurve，避免 keyframe 堆积（新 action 无操作）
    _anim_clear_bone_fcurves(action, arm, bone_name)

    from . import animlib as _al, animation_curves, animation_project
    rest = getattr(getattr(pb, "bone", None), "matrix_local", None)
    rotated = False
    if rest is not None:
        parent = pb.bone.parent
        local_rest = parent.matrix_local.inverted() @ rest if parent else rest
        rest_rotation = local_rest.to_3x3().normalized()
        rotated = any(abs(rest_rotation[i][j] - int(i == j)) > 1e-6
                      for i in range(3) for j in range(3))
    loop = _al._g(action, 'blockblend_loop', 'once')
    wrote = False
    for channel, path in (("rotation", "rotation_euler"),
                          ("position", "location"),
                          ("scale", "scale")):
        keys = (channels.get(channel) or []) if isinstance(channels, dict) else []
        if not keys:
            continue
        native_basis = None
        previous_basis = None
        if channel == "rotation":
            # A native rig may already have quaternion or XYZ Actions. Changing
            # its rotation mode here would break them when switching back.
            if rest is not None and arm.get('blockblend_native_rig'):
                if pb.rotation_mode != 'XZY':
                    native_basis = pb.rotation_mode
                    path = {'QUATERNION': 'rotation_quaternion',
                            'AXIS_ANGLE': 'rotation_axis_angle'}.get(native_basis, path)
            else:
                pb.rotation_mode = 'XZY'
        data_path = (pb.path_from_id(path) if hasattr(pb, 'path_from_id')
                     else f'pose.bones["{bone_name}"].{path}')
        source = keys
        if rest is not None:
            keys = animation_curves.native_keys(source, channel, loop, rotated or bool(native_basis))
        interp_by_frame: Dict[float, str] = {}
        prev_rot_euler = None
        for k in keys:
            expr = k.get("expr")
            if expr is not None:
                # S3：表达式帧（BL 不求值）→ sidecar 原样载体，不建 fcurve
                if sidecar is not None:
                    ex_map = (sidecar.setdefault("expr", {})
                              .setdefault(bone_name, {})
                              .setdefault(channel, {}))
                    ex_map[_al.kf_time_key(k.get("time"))] = {
                        "x": expr.get("x"), "y": expr.get("y"),
                        "z": expr.get("z"),
                        "interpolation": k.get("interpolation") or "linear",
                        **({"post": k["post"]} if "post" in k else {}),
                        **{field: k[field] for field in animation_project.KEY_FIELDS if field in k},
                    }
                continue
            v = k.get("value")
            if not isinstance(v, (list, tuple)):
                warnings.append(
                    f"动画: bone {bone_name} {channel} keyframe 无 value，跳过")
                continue
            try:
                if channel == "rotation":
                    val = _anim_rotation_to_bl(v)
                elif channel == "position":
                    val = _anim_position_to_bl(v)
                else:
                    val = _anim_scale_to_bl(v)
            except (TypeError, ValueError):
                # 数值轴混入 Molang 表达式（旧 BL/外部载荷）→ 跳过记 warning
                warnings.append(
                    f"动画: bone {bone_name} {channel} keyframe 值非数值，跳过")
                continue
            frame = _anim_frame_of(scene, float(k["time"]), fps)
            # BB adds Euler deltas in parent space; Blender applies basis
            # after the bone rest transform. Remove that rest rotation first.
            if rest is not None and channel in ("rotation", "position"):
                from mathutils import Euler, Vector
                if channel == "rotation":
                    if not rotated:
                        # Zero-rest bone: preserve exact multi-turn Euler angles directly.
                        prev_rot_euler = Euler(val, 'XZY')
                    else:
                        rest_euler = rest_rotation.to_euler('XZY')
                        target = Euler(tuple(rest_euler[i] + val[i] for i in range(3)), 'XZY')
                        compat = prev_rot_euler if prev_rot_euler is not None else Euler(val, 'XZY')
                        val = (rest_rotation.inverted() @ target.to_matrix()).to_euler('XZY', compat)
                        prev_rot_euler = val.copy()
                elif rotated:
                    val = rest_rotation.inverted() @ Vector(val)
            if native_basis:
                q = prev_rot_euler.to_quaternion()
                if native_basis in {'QUATERNION', 'AXIS_ANGLE'}:
                    if previous_basis is not None and q.dot(previous_basis) < 0:
                        q.negate()
                    previous_basis = q
                    if native_basis == 'QUATERNION':
                        pb.rotation_quaternion = q
                    else:
                        axis, angle = q.to_axis_angle()
                        pb.rotation_axis_angle = (angle, *axis)
                else:
                    previous_basis = (q.to_euler(native_basis, previous_basis)
                                      if previous_basis is not None else q.to_euler(native_basis))
                    pb.rotation_euler = previous_basis
            elif channel == "rotation":
                pb.rotation_euler = val
            elif channel == "position":
                pb.location = val
            else:
                pb.scale = val
            arm.keyframe_insert(data_path=data_path, frame=frame)
            interp_by_frame[float(np.float32(frame))] = _ANIM_INTERP.get(
                k.get("interpolation"), "LINEAR")
            wrote = True
            # 兼容旧文件和含表达式的混合轨道。
            post = k.get("post")
            if (post is not None and sidecar is not None
                    and list(post) != list(v)):
                po_map = (sidecar.setdefault("post", {})
                          .setdefault(bone_name, {})
                          .setdefault(channel, {}))
                po_map[_al.kf_time_key(k.get("time"))] = {
                    "pre": [float(x) for x in v],
                    "post": [float(x) for x in post],
                }
        # 设插值：该通道全部 fcurve 按帧匹配（data_path 前缀同 serialize_mc）
        fcs = _anim_fcurves_for(action, arm)
        if fcs is not None:
            selected = [fc for fc in fcs if fc.data_path == data_path]
            for fc in selected:
                for kp in getattr(fc, "keyframe_points", []):
                    interp = interp_by_frame.get(kp.co[0])
                    if interp is not None:
                        kp.interpolation = interp
                if rest is None:
                    continue
                axis = fc.array_index
                convert = {"rotation": _anim_rotation_to_bl, "position": _anim_position_to_bl,
                           "scale": _anim_scale_to_bl}[channel]
                for i, k in enumerate(keys):
                    if "_handles" not in k or i+1 >= len(fc.keyframe_points):
                        continue
                    left, right = fc.keyframe_points[i], fc.keyframe_points[i+1]
                    for point, side, (times, values) in zip(
                            (left, right), ("right", "left"), k["_handles"]):
                        vector = convert(values)
                        if channel == "position" and rotated:
                            vector = rest_rotation.inverted() @ Vector(vector)
                        frame = _anim_frame_of(scene, times[(0, 2, 1)[axis]], fps)
                        setattr(point, f"handle_{side}_type", 'FREE')
                        setattr(point, f"handle_{side}", (frame, vector[axis]))
                fc.update()
            if rest is not None and sidecar is not None and (rotated or native_basis or any(
                    'post' in k or k.get('interpolation') in ('bezier', 'catmullrom')
                    for k in source)):
                expressions = sidecar.get("expr", {}).get(bone_name, {}).get(channel, {})
                sidecar.setdefault("source", {}).setdefault(bone_name, {})[channel] = {
                    "keys": source,
                    "signature": animation_curves.signature(selected, pb, fps, loop, channel, expressions),
                }
    return wrote


def _anim_cleanup(scene: Any, data: Any,
                  animations: List[Dict[str, Any]],
                  arm: Any = None) -> None:
    """动画全量对齐收尾：删除差集 + frame_end 只扩不缩。

    拉取/导入是**全量快照**语义（与几何对齐）：blockblend_id 不在新 payload
    的插件 action 删除（先解绑再 remove，真实 bpy users>0 会抛）。用户自建
    action（无 blockblend_id）不碰。frame_end 只扩不缩（reverse-sync spec
    §5.2）：保证动画可完整播放；用户已有更长的播放范围不被压缩。

    arm 传入时同步注册表：origin=bb 且不在 payload 的 entry 一并移除
    （2026-09-06 v2,注册表=库身份;action 删除后 entry 不留幽灵轨）。
    """
    from .importer import _get_action_id, _unassign_action
    new_ids = {a.get("id") for a in animations}
    for action in list(getattr(data, "actions", [])):
        aid = _get_action_id(action)
        if aid and aid not in new_ids:
            # 跳过 BL 新建(origin=blender)的动画：BB 这次 payload 里还没有它
            #（用户先建好、BB 尚未同步），全量导入不应把 BL 端创建删掉——
            # 保留后由下次 BL→BB 整库推送建进 BB（2026-09-06 用户实测：导入
            # 把 BL 建的轨道 1-4 全删）。只删 origin=bb 且 BB 已没有的
            #（= BB 侧删了动画）。
            try:
                if action["blockblend_origin"] == "blender":
                    continue
            except Exception:
                try:
                    if getattr(action, "blockblend_origin", None) == "blender":
                        continue
                except Exception:
                    pass
            _unassign_action(scene, action)
            try:
                data.actions.remove(action)
            except (TypeError, RuntimeError):
                pass

    # 注册表对齐(仅 arm 场景)：bb 且 payload 没有 → 摘 entry
    if arm is not None:
        try:
            from . import animlib
            if animlib.has_registry(arm):
                keep = [e for e in animlib.entries(arm)
                        if e.get("origin") != "bb"
                        or e.get("id") in new_ids]
                animlib.store(arm, keep)
        except Exception:
            pass

    max_len = max((float(a.get("length") or 0) for a in animations),
                  default=0.0)
    if max_len > 0:
        from .coord import effective_fps
        fps = effective_fps(scene)
        # length = (frame_end − 1) / fps → frame_end = length×fps + 1
        new_end = math.ceil(max_len * fps + 1.0)
        cur_end = float(getattr(scene, "frame_end", 0) or 0)
        if new_end > cur_end:
            scene.frame_end = new_end


# ── 增量执行器（真实 bpy；mcblend build_with_empties + build_with_armature）──

_CUBE_VERTS = [(-0.5, -0.5, -0.5), (-0.5, -0.5, 0.5), (-0.5, 0.5, -0.5),
               (-0.5, 0.5, 0.5), (0.5, -0.5, -0.5), (0.5, -0.5, 0.5),
               (0.5, 0.5, -0.5), (0.5, 0.5, 0.5)]
_CUBE_FACES = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1),
               (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]


def _visible_cube_faces(faces, signs):
    """Keep all eight corners for signed size edits, omit explicitly hidden quads."""
    hidden = {key for key, item in (faces or {}).items()
              if isinstance(item, dict) and item.get('enabled') is False}
    if not hidden:
        return _CUBE_FACES
    from .coord import BL_AXIS_TO_FACE
    bl_sign = (signs[0], signs[2], signs[1])
    return [face for i, face in enumerate(_CUBE_FACES)
            if BL_AXIS_TO_FACE[(i//2, (1 if i%2 else -1)*bl_sign[i//2])] not in hidden]


def create_locator(scene, arm, bone, name, relative=(0, 0, 0), rotation=(0, 0, 0), uid=None, *, obj=None):
    import bpy
    import uuid
    from .serialize_mc import bone_tail_offset
    if obj is None:
        obj = bpy.data.objects.new(name, None)
        scene.collection.objects.link(obj)
    else:
        obj.name = name
    obj["blockblend_locator_name"] = name
    obj["blockblend_import_name"] = obj.name
    obj["blockblend_type"] = "locator"
    obj["blockblend_id"] = uid or str(uuid.uuid4())
    obj.empty_display_type = 'ARROWS'
    obj.empty_display_size = 0.15
    obj.parent = arm
    obj.parent_type = 'BONE'
    obj.parent_bone = bone
    obj.matrix_parent_inverse.identity()
    x, y, z = _mc_vec(relative)
    obj.location = (x, y - bone_tail_offset(arm, bone), z)
    obj.rotation_mode = 'XZY'
    obj.rotation_euler = _mc_rotation(rotation)
    return obj


def import_locator(scene, arm, bone, pivot, name, raw, obj=None):
    spec = raw if isinstance(raw, dict) else {"offset": raw}
    relative = [a-b for a, b in zip(spec["offset"], pivot)]
    obj = create_locator(scene, arm, bone, name, relative, spec.get("rotation", [0]*3),
                         spec.get("id"), obj=obj)
    obj["ignore_inherited_scale"] = bool(spec.get("ignore_inherited_scale"))
    return obj


class GeometryImport:
    """mcblend 式导入的增量执行器：modal 算子分块驱动，防卡死主进程。

    `step(max_items)` 每块处理至多 max_items 个工作项（bone/cube/parent/
    rotation/edit_bone/keep_transform 单个对象或关系），返回累计处理数；
    `done` 后 `armature`/`stats` 可用。`cancel()` 清理已创建对象并恢复
    视图上下文（活动对象/模式）。

    分块不改变结果：阶段顺序与单块实现一致，仅把 `view_layer.update()` 从
    每对象一次降为阶段级 3 次（2026-08-21 headless 真机新旧实现逐对象
    矩阵对比验证）。纹理位图（payload.textures，BB→BL）也在此分块创建。
    """

    # 阶段序号（顺序即 mcblend 构建序列）
    _P_TEXTURES = 0
    _P_BONES = 1
    _P_CUBES = 2
    _P_PARENT = 3
    _P_ROT = 4
    _P_EDIT_BONES = 5
    _P_EDIT_PARENTS = 6
    _P_EXIT_EDIT = 7
    _P_KEEP_TRANSFORM = 8
    _P_CORRECT = 9
    _P_LOCATORS = 10
    _P_ANIMATIONS = 11
    _P_FINISH = 12

    def __init__(self, scene: Any, geometry: Dict[str, Any],
                 with_armature: bool = True,
                 textures: Optional[List[Dict[str, Any]]] = None,
                 animations: Optional[List[Dict[str, Any]]] = None,
                 active_animation_id=None, playing_animation_ids=None,
                 timeline_time=None, molang_variables=None):
        import bpy
        self._bpy = bpy
        plan = _plan_import(geometry, with_armature=with_armature,
                            textures=textures)
        self.plan = plan
        self.with_armature = with_armature
        self.centered_grid = plan["centered_grid"]
        self.uv_space = plan.get("uv_space")
        self.scene = scene
        self.stats = dict(plan["stats"])
        self.tex_w, self.tex_h = plan["tex_w"], plan["tex_h"]
        # 动画（BB→BL，2026-08-24：F3.1 反向）。拉取/导入的 SyncPayload
        # animations → armature action（_P_ANIMATIONS 阶段，_P_FINISH 前）。
        self.animations = list(animations or [])
        model = _geometry(geometry)
        self._clips = model.get("_blockblend_clips", []) if animations is None else []
        self._controllers = model.get("_blockblend_controllers")
        self._project_variables = model.get("_blockblend_variables")
        self._buttons = model.get('_blockblend_buttons', [])
        self._effect_files = model.get('_blockblend_effect_files', [])
        self._offline_job = None
        self._created_trees = []
        self.active_animation_id = active_animation_id
        self.playing_animation_ids = list(dict.fromkeys(playing_animation_ids or []))
        self.timeline_time = timeline_time
        self.molang_variables = molang_variables
        self.stats["animations"] = len(self.animations) + len(self._clips)
        # 运行状态
        self._phase = self._P_TEXTURES
        self._idx = 0
        self._items: List[Any] = list(plan["textures"])
        self.done = False
        self.units_done = 0
        self.total_units = sum(len(plan[k]) for k in (
            "textures", "bones", "cubes", "bone_parents", "cube_parents",
            "bone_rotations", "cube_rotations", "edit_bones",
            "edit_parents", "keep_transform", "locators"))
        self.total_units += sum(max(1, len(a.get("bones") or {}))
                                for a in self.animations)
        self.total_units += sum(1 + len(a["bones"]) for a in self._clips)
        # 构建产物
        self.bone_objs: Dict[str, Any] = {}
        self.bb_bones: Dict[str, Dict[str, Any]] = {}
        self.cube_objs: List[Tuple[Any, str, List[float]]] = []
        self.armature: Any = None
        self._arm_data: Any = None
        self._created: List[Any] = []
        self._uv_converter: Any = None
        self._apply_texture: Any = None
        self._flip_rotation: Any = None
        self._flip_origin: Any = None
        self._flip_pivot: Any = None
        # 动画阶段状态（_P_ANIMATIONS）
        self._anim_id_to_name: Dict[str, str] = {}
        self._anim_actions: Dict[str, Any] = {}
        self._anim_warnings: List[str] = []
        # S2/S3：per-anim keyframe sidecar 收集（_P_ANIMATIONS 分块灌，
        # _P_FINISH 整体写回 action）——aid → {post/expr 结构}
        self._anim_sidecars: Dict[str, dict] = {}
        # 视图上下文（cancel 恢复；导入结束保持现状 = 活动对象为 armature）
        self._saved_active = bpy.context.view_layer.objects.active
        self._saved_mode = bpy.context.mode
        if bpy.context.mode != 'OBJECT':
            try:
                bpy.ops.object.mode_set(mode='OBJECT')
            except Exception:
                pass

    # ── 公共 API ─────────────────────────────────────────────

    def step(self, max_items: int) -> int:
        """处理至多 max_items 个工作项；返回已处理总数（units_done）。"""
        budget = max_items
        while budget > 0 and not self.done:
            n = self._step_phase(budget)
            if n <= 0:
                self._advance()
                continue
            budget -= n
            self.units_done += n
        return self.units_done

    def cancel(self) -> None:
        """取消导入：清理已创建对象、恢复视图上下文。"""
        bpy = self._bpy
        try:
            if bpy.context.mode != 'OBJECT':
                bpy.ops.object.mode_set(mode='OBJECT')
        except Exception:
            pass
        for tree in self._created_trees:
            bpy.data.node_groups.remove(tree)
        if self._offline_job:
            self._offline_job.cancel()
        for obj in reversed(self._created):
            try:
                bpy.data.objects.remove(obj, do_unlink=True)
            except Exception:
                pass
        try:
            bpy.context.view_layer.objects.active = self._saved_active
        except Exception:
            pass
        try:
            if self._saved_active is not None and self._saved_mode not in ('OBJECT',):
                target = ('EDIT' if self._saved_mode.startswith('EDIT')
                          else self._saved_mode)
                if target not in ('OBJECT',):
                    bpy.ops.object.mode_set(mode=target)
        except Exception:
            pass

    # ── 阶段机 ───────────────────────────────────────────────

    def _step_phase(self, budget: int) -> int:
        """处理当前阶段至多 budget 个工作项；返回处理数（0 = 已耗尽）。"""
        items = self._items
        i = self._idx
        if i >= len(items):
            return 0
        n = min(budget, len(items) - i)
        for j in range(i, i + n):
            self._do_item(items[j])
        self._idx = i + n
        return n

    def _advance(self) -> None:
        """推进到下一阶段并做阶段入口动作（不消耗预算）。"""
        self._phase += 1
        self._idx = 0
        self._items = []  # An empty phase must not replay the preceding work list.
        p = self._phase
        bpy = self._bpy
        plan = self.plan
        if p == self._P_BONES:
            self._items = list(plan["bones"])
        elif p == self._P_CUBES:
            self._items = list(plan["cubes"])
        elif p == self._P_PARENT:
            # 入口：一次性 flush，让所有新建对象的 matrix_world 刷新
            #（否则缓存 identity，parentinv 不抵消，2026-08-19 mcblend 对照）。
            # 单次 flush 即可：keep-transform 下 parenting 不改父矩阵，
            # 逐对象 flush 与单次 flush 读到相同值（2026-08-21 重构）。
            bpy.context.view_layer.update()
            items: List[Any] = [
                (self.bone_objs[bname], self.bone_objs[pname])
                for bname, pname in plan["bone_parents"]]
            items += [
                (self.cube_objs[i][0], self.bone_objs[bname])
                for i, bname in plan["cube_parents"]]
            self._items = items
        elif p == self._P_ROT:
            rot_of = {b["name"]: b["rotation"] for b in plan["bones"]}
            items = [(self.bone_objs[bname], rot_of[bname])
                     for bname in plan["bone_rotations"]]
            items += [(self.cube_objs[i][0], self.cube_objs[i][2])
                      for i in plan["cube_rotations"]]
            self._items = items
        elif p == self._P_EDIT_BONES:
            if not self.with_armature:
                return  # 空阶段：_step_phase 返回 0，继续推进
            bpy.context.view_layer.update()  # 旋转后的世界矩阵刷新
            arm_data = bpy.data.armatures.new("BlockBlendArmature")
            arm_obj = bpy.data.objects.new("Armature", arm_data)
            self.scene.collection.objects.link(arm_obj)
            self._created.append(arm_obj)
            self._arm_data = arm_data
            self.armature = arm_obj
            arm_obj["blockblend_bb_bones"] = dict(self.bb_bones)
            arm_obj["blockblend_texture_size"] = [self.tex_w, self.tex_h]
            # F2.6（2026-08-23）：角点原点工程（centered_grid=false）坐标已
            # X/Z −8 居中，记录到 armature——serialize_mc 反推时对称 +8 回
            # BB 内部，否则拉取后推回整体偏移 8px 持续往返。缺失 = 居中
            # 工程（Bedrock 等），反推不偏移（旧行为）。
            if not self.centered_grid:
                arm_obj["blockblend_centered_grid"] = False
            bpy.context.view_layer.objects.active = arm_obj
            bpy.ops.object.mode_set(mode='EDIT')
            self._items = [(b["name"], self.bone_objs[b["name"]])
                           for b in plan["bones"]]
        elif p == self._P_EDIT_PARENTS:
            if not self.with_armature:
                return
            self._items = [(b["name"], b["parent"]) for b in plan["bones"]
                           if b["parent"] and b["parent"] in self.bone_objs]
        elif p == self._P_EXIT_EDIT:
            if not self.with_armature:
                return
            bpy.ops.object.mode_set(mode='OBJECT')
        elif p == self._P_KEEP_TRANSFORM:
            if not self.with_armature:
                return
            self._items = [(self.cube_objs[i][0], bname)
                           for i, bname in plan["cube_parents"]]
        elif p == self._P_CORRECT:
            if not self.with_armature:
                return
            # 重挂 armature 后批量一次 flush，再读世界矩阵做校正
            bpy.context.view_layer.update()
            self._items = [(self.cube_objs[i][0], bname)
                           for i, bname in plan["cube_parents"]]
        elif p == self._P_LOCATORS:
            self._items = plan["locators"]
        elif p == self._P_ANIMATIONS:
            if self.with_armature and self._project_variables is not None:
                self.armature['blockblend_project_variables'] = str(self._project_variables)
                if self._buttons:
                    import json
                    self.armature['blockblend_placeholder_buttons'] = json.dumps(self._buttons)
                if self._effect_files:
                    from . import preview_assets
                    preview_assets.install(self.armature, self._effect_files)
            if self.with_armature and self._clips:
                from .exporter_anim import AnimationImport
                self._offline_job = AnimationImport(self.scene, self.armature, self._clips)
                self._items = range(self._offline_job.total_units)
                return
            if not self.with_armature or not self.animations:
                return  # 空阶段：_step_phase 返回 0，继续推进
            # bone id → 名反查（bb_bones 在 _P_BONES 已填满）
            self._anim_id_to_name = {
                b.get("id"): name for name, b in self.bb_bones.items()
                if b.get("id")}
            self._items = [(a, bid) for a in self.animations
                           for bid in ((a.get("bones") or {}).keys() or [None])]
        elif p == self._P_FINISH:
            from . import molang_preview
            if self.armature is not None:
                for name, bone in self.bb_bones.items():
                    self._arm_data.bones[name].hide = not bone["visibility"]
            if self._offline_job:
                self._offline_job.step(1)
                self._anim_warnings.extend(self._offline_job.warnings)
            else:
                self._finish_animations()
            if self.armature and self._controllers:
                from .controller_nodes import import_document
                document, refs = self._controllers
                actions = {clip.get('project_id'): action for clip, action in
                           zip(self._clips, self._offline_job.created if self._offline_job else [])}
                targets = {key: uid if uid in document['animation_controllers'] else actions.get(uid)
                           for key, uid in refs.items()}
                self._created_trees = import_document(self.armature, document, targets)
            # Flush _P_CORRECT location adjustments so matrix_world is fresh immediately.
            if self.with_armature:
                bpy.context.view_layer.update()
            for obj, _bname, _rotation in self.cube_objs:
                if not obj.get("blockblend_bb", {}).get("visibility", True):
                    obj.hide_set(True)
            if self.armature is not None:
                from .serialize_mc import sync_group_visibility
                sync_group_visibility(self.armature, (obj for obj, _, _ in self.cube_objs))
                molang_preview.sync_for_arm(self.scene, self.armature)
            if self.with_armature:
                for empty in list(self.bone_objs.values()):
                    try:
                        bpy.data.objects.remove(empty, do_unlink=True)
                    except Exception:
                        pass
            self.done = True

    def _do_item(self, item: Any) -> None:
        p = self._phase
        if p == self._P_TEXTURES:
            self._do_texture(item)
        elif p == self._P_BONES:
            self._do_bone(item)
        elif p == self._P_CUBES:
            self._do_cube(item)
        elif p == self._P_PARENT:
            child, parent = item
            child.parent = parent
            child.matrix_parent_inverse = parent.matrix_world.inverted()
        elif p == self._P_ROT:
            obj, rot = item
            # These are new objects. Keep the signed Euler branch (+180 vs -180).
            obj.rotation_mode = 'XZY'
            obj.rotation_euler = _mc_rotation(rot)
        elif p == self._P_EDIT_BONES:
            name, empty = item
            nb = self._arm_data.edit_bones.new(name)
            nb.head = (0.0, 0.0, 0.0)
            nb.tail = (0.0, BONE_TAIL_LENGTH, 0.0)
            nb.matrix = empty.matrix_world
            bid = (self.bb_bones.get(name) or {}).get("id")
            if bid:
                nb["blockblend_id"] = bid
        elif p == self._P_EDIT_PARENTS:
            bname, pname = item
            try:
                self._arm_data.edit_bones[bname].parent = \
                    self._arm_data.edit_bones[pname]
            except KeyError:
                pass
        elif p == self._P_KEEP_TRANSFORM:
            obj, bname = item
            parent_inverse = obj.matrix_parent_inverse.copy()
            obj.parent = self.armature
            obj.parent_bone = bname
            obj.parent_type = 'BONE'
            obj.matrix_parent_inverse = parent_inverse
        elif p == self._P_LOCATORS:
            bone, pivot, name, raw = item
            obj = import_locator(self.scene, self.armature, bone, pivot, name, raw)
            self._created.append(obj)
        elif p == self._P_ANIMATIONS:
            if self._offline_job:
                self._offline_job.step(1)
                return
            anim, bone_id = item
            if bone_id is None:
                self._anim_action_for(anim)
            else:
                self._do_animation_bone(anim, bone_id)
        elif p == self._P_CORRECT:
            obj, bname = item
            # keep-transform 尾残留直接校正 **location**（BONE 空间，相对
            # bone 局部）而非 world 平移（T(head−tail)）。world 平移经
            # BONE parent 的 R⁻¹ 映射回 local 时引入 R 依赖误差——带 X/Z
            # 旋转的父 bone 反推 pivot 偏（2026-08-23 用户「肩膀偏移」实测：
            # X30 反推 (0,−2.4,16.64) vs 期望 (0,0,16)）。location 是相对
            # bone 的局部坐标，直接减 BONE_TAIL_LENGTH 精确（任意旋转；
            # Y 旋转下与旧 world 校正等价，2026-08-23 真机 6 组验证）。
            loc = obj.location
            obj.location = (loc[0], loc[1] - BONE_TAIL_LENGTH, loc[2])

    # ── 动画工作项（BB→BL，2026-08-24：F3.1 反向）─────────────────

    def _anim_action_for(self, anim: Dict[str, Any]):
        """按动画 id 找/建 action（缓存，跨 bone 共享同一 action）。"""
        from .importer import _find_or_create_action
        aid = anim.get("id")
        if aid is None:
            return None
        action = self._anim_actions.get(aid)
        if action is not None:
            return action
        action = _find_or_create_action(self._bpy.data, anim)
        # animlib 登记（loop/帧长，幂等）：_find_or_create_action 只设
        # id/use_cyclic，面板要读 blockblend_loop/帧范围（选中恢复帧长）
        try:
            from . import animlib
            fe = None
            if anim.get("length") is not None:
                try:
                    from .coord import effective_fps
                    fe = int(round(float(anim["length"])
                                   * effective_fps(self.scene))) + 1
                except (TypeError, ValueError):
                    fe = None
            # order = payload 里的序号（BB 展示顺序）；缺省 None（排末尾）
            order = None
            try:
                for _i, _a in enumerate(self.animations):
                    if _a.get("id") == aid:
                        order = _i
                        break
            except Exception:
                order = None
            animlib.init_managed_action(
                action, str(anim.get("name") or action.name), str(aid),
                loop=str(anim.get("loop") or "once"), frame_end=fe,
                origin="bb", order=order)
        except Exception:
            pass
        self._anim_actions[aid] = action
        return action

    def _do_animation_bone(self, anim: Dict[str, Any], bone_id: str) -> None:
        """一个 payload animation 的单个 bone 通道 → armature fcurve。

        单个 (animation, bone) 是一个工作项（分块粒度）：动画通常 bone
        数×通道数不大，但避免一次性写入几百 keyframe 卡主进程。bone id
        → 名反查（bb_bones），未知 bone 跳过记 warning，不中断导入。
        """
        bname = self._anim_id_to_name.get(bone_id)
        if bname is None:
            self._anim_warnings.append(
                f"动画 {anim.get('name')}: bone {bone_id} 不存在，跳过")
            return
        action = self._anim_action_for(anim)
        if action is None:
            return
        from .coord import effective_fps
        fps = effective_fps(self.scene)
        aid = anim.get("id")
        sc = self._anim_sidecars.setdefault(str(aid), {}) if aid else None
        try:
            _anim_write_bone(self.scene, self.armature, action, bname,
                             (anim.get("bones") or {}).get(bone_id) or {},
                             fps, self._anim_warnings, sidecar=sc)
        except Exception as e:  # noqa: BLE001
            self._anim_warnings.append(
                f"动画 {anim.get('name')}: bone {bname} 写入失败: {e}")

    def _finish_animations(self) -> None:
        """动画全量对齐收尾：删除差集 + frame_end 扩展 + 注册表登记。

        _anim_cleanup(带 arm)先把 BB 已删/缺失的 bb 轨清掉;再把建出的
        action 按 payload 序登记进 arm 注册表,顺序=BB 展示序,BL 已有轨
        (blender origin,全量导入不清)排在其后。
        """
        if self.molang_variables is not None:
            from . import molang_preview
            molang_preview.set_variables(self.scene, self.molang_variables)
        if not self.animations:
            arm = getattr(self, "armature", None)
            if arm is not None:
                from . import animlib
                if not animlib.has_registry(arm):
                    animlib.store(arm, [])
        if self.animations:
            arm = getattr(self, "armature", None)
            _anim_cleanup(self.scene, self._bpy.data, self.animations,
                          arm=arm)
            try:
                from . import animlib
                if arm is not None:
                    # 首次:把建出的 action(origin=bb)迁成注册表
                    animlib.ensure_entries(arm, self._bpy.data.actions)
                    if animlib.has_registry(arm):
                        payload_ids = [str(a.get("id")) for a in
                                       self.animations if a.get("id")]
                        es = animlib.entries(arm)
                        ordered = []
                        rest = []
                        for e in es:
                            (ordered if e["id"] in payload_ids
                             else rest).append(e)
                        ordered.sort(key=lambda e: payload_ids.index(e["id"]))
                        animlib.store(arm, ordered + rest)
                        # S2/S3：sidecar 整体写回 + 动画级 Molang 字段并入
                        # entry（非空存、空则摘——payload 权威）
                        for a in self.animations:
                            aid2 = a.get("id")
                            if not aid2:
                                continue
                            action2 = self._anim_actions.get(aid2)
                            if action2 is not None:
                                animlib.kf_sidecar_store(
                                    action2,
                                    self._anim_sidecars.get(str(aid2)) or None)
                        by_id = {str(a.get("id")): a
                                 for a in self.animations if a.get("id")}
                        changed = False
                        for e in es:
                            a = by_id.get(e["id"])
                            if a is None:
                                continue
                            for k2 in animlib.ANIM_FIELDS:
                                v = a.get(k2)
                                if v and e.get(k2) != str(v):
                                    e[k2] = str(v)
                                    changed = True
                                elif not v and e.get(k2) is not None:
                                    e.pop(k2, None)
                                    changed = True
                        if changed:
                            animlib.store(arm, ordered + rest)
            except Exception:
                pass

        arm = self.armature
        if arm is None:
            return
        from . import animlib, molang_preview
        from .coord import effective_fps
        from .props import auto_pose_position
        has_animation_state = self.animations or self.timeline_time is not None
        if has_animation_state and self._bpy.context.mode == 'OBJECT' and auto_pose_position():
            arm.data.pose_position = 'REST'
        action_ids = [a["id"] for a in self.animations if a.get("id")]
        if action_ids:
            arm.animation_data_create()
            if not self.active_animation_id or not animlib.activate(
                    self.scene, arm, self.active_animation_id, apply_scene_state=False):
                animlib.activate(self.scene, arm, action_ids[0], apply_scene_state=False)
        active_id = animlib.active_id(arm)
        molang_preview.sync_preview_overlay_tracks(arm, {
            aid: self._anim_actions[aid] for aid in self.playing_animation_ids
            if aid != active_id and aid in self._anim_actions
        })
        time = self.timeline_time
        if isinstance(time, (float, int)) and math.isfinite(time):
            frame = _anim_frame_of(self.scene, time, effective_fps(self.scene))
            whole = math.floor(frame)
            self.scene.frame_set(whole, subframe=frame - whole)

    # ── 各工作项实现（mcblend 构建序列逐项复刻）──────────────────

    def _do_texture(self, tex: Dict[str, Any]) -> None:
        """单个纹理 → Blender image（_apply_textures 循环体的分块复用）。"""
        try:
            if self._apply_texture is None:
                from .importer import _apply_texture
                self._apply_texture = _apply_texture
            self._apply_texture(self._bpy.data, tex)
        except Exception:
            pass

    def _do_bone(self, b: Dict[str, Any]) -> None:
        """bone → SPHERE Empty（location = 绝对 pivot，mcblend _mc_pivot）。"""
        bpy = self._bpy
        name = b["name"]
        empty = bpy.data.objects.new(name, None)
        empty.empty_display_type = 'SPHERE'
        empty.empty_display_size = 0.2
        self.scene.collection.objects.link(empty)
        empty.location = _mc_vec(b["pivot"])
        self.bone_objs[name] = empty
        self._created.append(empty)
        # 存内部 rotation（geometry 是 bedrock 约定，翻回内部给序列化）
        if self._flip_rotation is None:
            from .loader import _flip_rotation
            self._flip_rotation = _flip_rotation
        self.bb_bones[name] = {
            "id": b.get("id"),
            "visibility": b["visibility"],
            "mirror": b["mirror"],
            "pivot": list(b["pivot"]),
            "rotation": self._flip_rotation(b["rotation"]),
        }

    def _do_cube(self, item: Tuple[str, Dict[str, Any]], obj=None) -> None:
        """cube → Mesh（mcblend 构建序列：UV 变换前 → set_size → pivot → translate）。"""
        if item[1].get("_blockblend_mesh") is not None:
            self._do_poly_mesh(item, obj)
            return
        bpy = self._bpy
        bname, c = item
        cname = c["name"]
        origin, size = c["origin"], c["size"]
        pivot, rotation = c["pivot"], c["rotation"]
        inflate, mirror = c["inflate"], c["mirror"]
        uv, tex = c["uv"], c["texture"]

        existing = obj is not None
        from . import cube_render
        # Apply inflate before deciding which end is the logical "from" corner.
        size_sign = cube_render.signs(size, inflate)
        faces = _visible_cube_faces(c.get('_blockblend_faces'), size_sign)
        obj = self._mesh_object(cname, _CUBE_VERTS, faces, obj)
        mesh = obj.data
        mesh.update()
        # rotation_mode='XZY'（与 _mc_rotation 的欧拉序一致）：后续
        # obj.rotation_euler 分量按 XZY 解释，serialize_mc 反推 rotation
        # 直接读分量（2026-08-21 编辑检测）。必须在 rotate 前设置，
        # 否则 rotate 按默认 'XYZ' 存分量、反推错轴。
        obj.rotation_mode = 'XZY'

        # UV（变换前，bound_box / 法线需要原始 ±0.5 cube）
        layer = mesh.uv_layers.active or mesh.uv_layers.new()
        cube_ts = c.get("_blockblend_texture_size")
        cube_tw, cube_th = float(self.tex_w), float(self.tex_h)
        if isinstance(cube_ts, (list, tuple)) and len(cube_ts) >= 2:
            try:
                tw, th = float(cube_ts[0]), float(cube_ts[1])
                if tw > 0 and th > 0:
                    cube_tw, cube_th = tw, th
            except (TypeError, ValueError):
                pass
        box_uv = list(uv) if isinstance(uv, (list, tuple)) else None
        use_bb_uv = self.uv_space == "blockbench" or uv is not None
        if box_uv is not None or (self.uv_space != "blockbench" and uv):
            from .bedrock_uv import face_data
            uv = face_data(uv, size, mirror)
        cp = None
        if existing and c.get("_blockblend_faces") is None:
            pass
        elif use_bb_uv:
            if isinstance(uv, dict) and uv:
                _apply_bb_cube_uv(mesh, uv, layer, cube_tw, cube_th, size_sign=size_sign)
            else:
                _apply_bb_cube_uv(mesh, _bb_default_uv_for(size, mirror),
                                  layer, cube_tw, cube_th, size_sign=size_sign)
        else:
            from .mcimport import CubePolygons, _set_uv, default_uv_for
            cp = CubePolygons.build(obj, mirror)
            uv_size = (int(abs(size[0])), int(abs(size[1])), int(abs(size[2])))
            conv = self._uv_converter_for(cube_tw, cube_th)
            if isinstance(uv, dict) and uv:
                full = dict(default_uv_for(uv_size, mirror))
                full.update(uv)
                _set_uv(conv, cp, full, layer)
            else:
                _set_uv(conv, cp, default_uv_for(uv_size, mirror), layer)

        # 几何：set_size → pivot(location) → translate(verts)
        positions = _mc_set_size_positions_outward(size, inflate)
        for vi, p in enumerate(positions):
            mesh.vertices[vi].co = p
        obj.location = _mc_vec(pivot)
        delta = _mc_translate_delta(origin, size, pivot)
        for v in mesh.vertices:
            v.co = tuple(float(x) + delta[j] for j, x in enumerate(v.co))
        # 存原始 BB 值（BL→BB 序列化读值；armature correction 使矩阵反推
        # 不精确，mcblend 同：存 mcpivot）。geometry 是 bedrock 约定
        #（origin/pivot/rotation 全翻），存回**内部**约定（反翻转）。
        bb_uv: Optional[Dict[str, Any]] = None
        if isinstance(uv, dict) and uv:
            bb_uv = {}
            for side, f in uv.items():
                u0, v0 = (float(x) for x in (f.get("uv") or [0.0, 0.0]))
                du, dv = (float(x) for x in
                          (f.get("uv_size") or [0.0, 0.0]))
                # blockblend_bb.uv 保持旧版的矩形数组契约；面级纹理保留在
                # blockblend_bb.uv_faces 中，避免旧回退路径读到 dict 破坏。
                bb_uv[side] = [u0, v0, u0 + du, v0 + dv]
        if self._flip_origin is None:
            from .loader import _flip_origin, _flip_pivot, _flip_rotation
            self._flip_origin, self._flip_pivot, self._flip_rotation = \
                _flip_origin, _flip_pivot, _flip_rotation
        bb_meta: Dict[str, Any] = {
            "id": c.get("id"),
            "origin": self._flip_origin(origin, size),
            "size": list(size),
            "pivot": self._flip_pivot(pivot),
            "rotation": self._flip_rotation(rotation),
            "inflate": inflate,
            # 保留 Minecraft mirror 语义，正向 UV 反推时需要与导入时使用
            # 同一套循环序；不把它烘焙丢失。
            "mirror": mirror,
            "box_uv": box_uv,
            "uv": bb_uv,
            "texture_size": c.get("_blockblend_texture_size") or ([self.tex_w, self.tex_h] if bb_uv else None),
            "uv_faces": c.get("_blockblend_faces"),
            "visibility": c.get("_blockblend_visibility", True),
            "texture": tex,
        }
        if use_bb_uv:
            bb_meta["uv_convention"] = "blockbench"
        obj["blockblend_bb"] = bb_meta
        # 材质：有纹理名的 cube 建标准节点树（Image Texture 空节点 +
        # Closest，连 Principled Base Color）。用户拖入图像后保持 Closest
        # ——不需要面板「材质采样 Closest」按钮补设（2026-08-21 决策）。
        face_tex_names = (
            [str(f.get("texture")) for f in uv.values() if f.get("texture")]
            if isinstance(uv, dict) else []
        )
        if tex or face_tex_names:
            try:
                from .importer import _ensure_material_nodes
                mats = bpy.data.materials
                names = ([tex] if tex else []) + face_tex_names
                for name in dict.fromkeys(names):
                    mat = mats.get(name) or mats.new(name)
                    if obj.data.materials.get(name) is None:
                        obj.data.materials.append(mat)
                    _ensure_material_nodes(mat, name)
                # 面级纹理只有在 Blender 有多个材质槽时才写入 polygon；
                # 单材质 cube 仍保留 Blockbench 原有 per-face 纹理，避免
                # 一次普通 Blender 几何编辑抹掉 BB 专属面贴图。
                if len(obj.data.materials) > 1 and isinstance(uv, dict):
                    mat_list = list(obj.data.materials)
                    if cp is not None:
                        side_polys = zip(
                            ("east", "north", "west", "south", "up", "down"),
                            (cpoly.side for cpoly in cp))
                    else:
                        from . import coord as _coord
                        sx_s, sy_s, sz_s = size_sign
                        side_polys = (
                            (_coord.face_from_local_normal((
                                float(poly.normal[0]) * sx_s,
                                float(poly.normal[1]) * sz_s,
                                float(poly.normal[2]) * sy_s,
                            )), poly)
                            for poly in mesh.polygons)
                    for side, poly in side_polys:
                        face_data = uv.get(side) or {}
                        face_name = face_data.get("texture")
                        if not face_name:
                            continue
                        mat = obj.data.materials.get(str(face_name))
                        if mat is not None:
                            poly.material_index = mat_list.index(mat)
            except Exception:
                pass  # 离线/异常环境（fake bpy）不崩，纹理名已在存值
        if existing and 'blockblend_axis_order' in obj:
            del obj['blockblend_axis_order']
        cube_render.update_winding(obj, actual_inward=False)
        self.cube_objs.append((obj, bname, rotation))
        if existing:
            mesh.update()

    def _mesh_object(self, name, vertices, faces, obj):
        if obj is None:
            mesh = self._bpy.data.meshes.new(name)
            mesh.from_pydata(list(vertices), [], list(faces))
            obj = self._bpy.data.objects.new(name, mesh)
            self.scene.collection.objects.link(obj)
            self._created.append(obj)
            return obj
        if obj.data.users > 1:
            obj.data = obj.data.copy()
        mesh = obj.data
        if (len(mesh.vertices) == len(vertices)
                and [tuple(p.vertices) for p in mesh.polygons] == list(faces)):
            for vertex, co in zip(mesh.vertices, vertices):
                vertex.co = co
        else:
            mesh.clear_geometry()
            mesh.from_pydata(list(vertices), [], list(faces))
        mesh.materials.clear()
        obj.name = name
        obj.scale = (1, 1, 1)
        return obj

    def _do_poly_mesh(self, item: Tuple[str, Dict[str, Any]], obj=None) -> None:
        """Blockbench Mesh → Blender 多边形对象；UV 保持 Blender 每 loop 独立。"""
        bpy = self._bpy
        bname, c = item
        source = c["_blockblend_mesh"]
        verts = source.get("vertices") or {}
        keys = list(verts)
        indices = {key: i for i, key in enumerate(keys)}
        faces = source.get("faces") or {}
        face_keys, polygons = [], []
        for key, face in faces.items():
            corners = face.get("vertices") or []
            if 3 <= len(corners) <= 4 and len(set(corners)) == len(corners) \
                    and all(v in indices for v in corners):
                face_keys.append(key)
                polygons.append(tuple(indices[v] for v in corners))
        # Mesh 的顶点是相对 pivot 的本地坐标。BB 内部 X 反号与 cube
        # loader._flip_pivot 相同；Y/Z 对换，与 jsonimport._mc_vec 一致。
        xyz = [(-float(verts[k][0]) / 16.0,
                float(verts[k][2]) / 16.0,
                float(verts[k][1]) / 16.0) for k in keys]
        obj = self._mesh_object(c["name"], xyz, polygons, obj)
        mesh = obj.data
        obj.rotation_mode = 'XZY'
        obj.location = _mc_vec(c["pivot"])
        mesh_size = c.get("_blockblend_texture_size") or [self.tex_w, self.tex_h]
        tex_w = float(mesh_size[0] or 16)
        tex_h = float(mesh_size[1] or 16)
        if polygons:
            layer = mesh.uv_layers.active or mesh.uv_layers.new()
            for poly, fkey in zip(mesh.polygons, face_keys):
                poly.use_smooth = source.get("shading") == "smooth"
                f = faces[fkey]
                for li, vkey in zip(poly.loop_indices, f["vertices"]):
                    u, v = (f.get("uv") or {}).get(vkey, (0.0, 0.0))
                    layer.data[li].uv = (float(u) / tex_w, 1.0 - float(v) / tex_h)
        obj["blockblend_bb"] = {
            "id": c.get("id"), "type": "mesh",
            "vertex_keys": keys, "face_keys": face_keys,
            "face_textures": [faces[k].get("texture") or "" for k in face_keys],
            "seams": source.get("seams") or {},
            "shading": source.get("shading") or "flat",
            "visibility": c.get("_blockblend_visibility", True),
            "texture_size": [tex_w, tex_h],
        }
        textures = self.plan.get("textures") or []
        face_tex_names = [str(faces[k].get("texture")) for k in face_keys
                          if faces[k].get("texture")]
        mat_names = list(dict.fromkeys(face_tex_names))
        if not mat_names and textures and textures[0].get("name"):
            mat_names = [str(textures[0]["name"])]
        if mat_names:
            try:
                from .importer import _ensure_material_nodes
                for name in mat_names:
                    mat = bpy.data.materials.get(name) or bpy.data.materials.new(name)
                    if mesh.materials.get(name) is None:
                        mesh.materials.append(mat)
                    _ensure_material_nodes(mat, name)
                if len(mesh.materials) > 1:
                    mat_list = list(mesh.materials)
                    for poly, fkey in zip(mesh.polygons, face_keys):
                        ft = faces[fkey].get("texture")
                        if ft:
                            mat = mesh.materials.get(str(ft))
                            if mat is not None:
                                poly.material_index = mat_list.index(mat)
            except Exception:
                pass
        mesh.update()
        self.cube_objs.append((obj, bname, c.get("rotation") or [0, 0, 0]))

    def _uv_converter_for(self, tex_w: Optional[float] = None,
                          tex_h: Optional[float] = None):
        """UV 坐标转换器（懒建：mcimport 惰性 import；支持每 cube 独立尺寸）。"""
        w = float(tex_w if tex_w is not None else self.tex_w)
        h = float(tex_h if tex_h is not None else self.tex_h)
        if w == float(self.tex_w) and h == float(self.tex_h):
            if self._uv_converter is None:
                from .mcimport import CoordinatesConverter
                self._uv_converter = CoordinatesConverter(
                    np.array([[0, w], [0, h]]),
                    np.array([[0, 1], [1, 0]]))
            return self._uv_converter
        from .mcimport import CoordinatesConverter
        return CoordinatesConverter(
            np.array([[0, w], [0, h]]),
            np.array([[0, 1], [1, 0]]))


# ── 同步包装（测试/旧调用方；modal 算子用 GeometryImport 分块）──────


def import_geometry(scene: Any, geometry: Dict[str, Any],
                    with_armature: bool = True,
                    textures: Optional[List[Dict[str, Any]]] = None
                    ) -> Tuple[Any, Dict[str, int]]:
    """按 mcblend 导入 Bedrock geometry dict（一次跑完）。

    等价于把 GeometryImport 分块跑到底：build_with_empties（bone → SPHERE
    Empty、cube → Mesh、keep-transform parenting）+ build_with_armature
    （默认 with_armature=True，Empty 转 armature + edit_bones）。

    对象不写 blockblend_id（纯离线，不参与同步）。返回 (armature 或 None,
    stats)。
    """
    runner = GeometryImport(scene, geometry, with_armature=with_armature,
                            textures=textures)
    while not runner.done:
        runner.step(1 << 30)
    return runner.armature, runner.stats


def import_animations_into(scene: Any, data: Any, arm: Any,
                           animations: List[Dict[str, Any]],
                           id2name: Optional[Dict[str, str]] = None,
                           warnings: Optional[List[str]] = None, *,
                           replace_channels: bool = False) -> int:
    """BB→BL 动画导入（受控按钮，2026-09-06）：把 payload.animations 灌进
    **既有** mcblend armature 的动作库，不重建几何。

    每条 payload 动画 = 一个带 blockblend_id 的 action（见 animlib 模型）：
    find_or_create 按 id 复用/新建，写 loop/长度/帧范围，再逐 bone 用
    _anim_write_bone 落 fcurve（pose bone basis，rest 隐式 0/0/1）。upsert
    语义：不删除本地已有的动作库 action（可能有 BL 新建、BB 还没有的）；
    只按 payload 覆盖同名(id)动画。结束恢复导入前的当前编辑动画。

    返回导入条数；id2name 缺省从 arm.blockblend_bb_bones（name→{id}）反查
    （BB 动画 bone 键是 id）。未知 bone 记 warning 跳过。
    """
    if id2name is None:
        id2name = {}
        # 从 arm 存值（name → {id,pivot,rotation}）反查 bone id → name。存值在
        # 真 bpy 是 IDPropertyGroup（arm.get(...) 或其嵌套值都支持 []/keys），
        # 离线是 dict；逐层健壮取 id，避免依赖某个模块的 _as_dict（jsonimport
        # 未定义，直接 import serialize_mc 会成环）。
        try:
            raw = arm.get("blockblend_bb_bones")
        except Exception:
            raw = None
        items = []
        if raw is not None:
            try:
                items = list(raw.items())
            except Exception:
                try:
                    items = list(raw.keys())
                    items = [(k, raw[k]) for k in items]
                except Exception:
                    items = []
        for name, sv in items:
            iid = None
            try:
                iid = sv["id"]
            except Exception:
                try:
                    iid = sv.get("id")
                except Exception:
                    iid = None
            if iid:
                id2name[str(iid)] = str(name)
    warnings = warnings if warnings is not None else []
    from .coord import effective_fps
    fps = effective_fps(scene)
    from .importer import _find_or_create_action
    from . import animlib
    # 注册表(2026-09-06 v2):先迁移旧动作库到 arm 注册表,导入按 payload 序
    # upsert;已存在的 entry(如 BL 新建并已推给 BB 的同 id)保留其 origin,
    # 新的记 origin=bb。
    try:
        import bpy as _b
        animlib.ensure_entries(arm, _b.data.actions)
    except Exception:
        pass
    # 记录并摘除当前编辑，避免构建过程 ad.action 反复切换污染
    orig_action = None
    try:
        ad = getattr(arm, "animation_data", None)
        orig_action = getattr(ad, "action", None) if ad is not None else None
    except Exception:
        pass
    count = 0
    try:
        for a in animations:
            aid = a.get("id")
            if aid is None:
                continue
            try:
                action = _find_or_create_action(data, a)
            except Exception as e:  # noqa: BLE001
                warnings.append(f"动画 {a.get('name')}: 建 action 失败 {e}")
                continue
            fe = None
            try:
                fe = int(round(float(a.get("length") or 0.0) * fps)) + 1
            except (TypeError, ValueError):
                fe = None
            old = animlib.entry_for_id(arm, str(aid))
            origin = (old.get("origin") if old is not None else None) or "bb"
            animlib.init_managed_action(action, str(a.get("name") or action.name),
                                        str(aid),
                                        loop=str(a.get("loop") or "once"),
                                        frame_end=fe,
                                        origin=origin)
            # S3：动画级 Molang 字段存注册表 entry（非空才存，导出原样回推）
            extra = {k2: str(a.get(k2)) for k2 in animlib.ANIM_FIELDS
                     if a.get(k2)}
            animlib.upsert_entry(data, arm, {
                "id": str(aid),
                "name": str(a.get("name") or action.name),
                "loop": str(a.get("loop") or "once"),
                "origin": origin,
                "action": str(getattr(action, "name", "")),
                "frame_start": None,
                "frame_end": fe,
                **extra,
            }, action=action)
            # S2/S3：sidecar 整体重建（防 stale）——payload 权威，先清再灌
            sc: dict = {}
            animlib.kf_sidecar_clear(action)
            bones = (a.get("bones") or {}) if isinstance(a.get("bones"), dict) else {}
            if replace_channels and arm.animation_data is not None:
                arm.animation_data.action = action
                curves = _anim_fcurves_for(action, arm)
                if curves is not None:
                    for curve in list(curves):
                        path = curve.data_path
                        if path.startswith("pose.bones[") and path.rsplit(".", 1)[-1] in {
                            "location", "rotation_euler", "rotation_quaternion",
                            "rotation_axis_angle", "scale",
                        }:
                            curves.remove(curve)
            for bone_id, channels in bones.items():
                bname = id2name.get(str(bone_id))
                if bname is None:
                    warnings.append(
                        f"动画 {a.get('name')}: bone {bone_id} 不在 armature，跳过")
                    continue
                try:
                    _anim_write_bone(scene, arm, action, bname, channels,
                                     fps, warnings, sidecar=sc)
                except Exception as e:  # noqa: BLE001
                    warnings.append(
                        f"动画 {a.get('name')}: bone {bname} 写入失败 {e}")
            animlib.kf_sidecar_store(action, sc or None)
            # S3：动画级 Molang 字段显式对齐 payload（非空写、空摘——
            # upsert 的「保留既有」语义不适用导入，payload 权威）
            es2 = animlib.entries(arm)
            ee2 = next((x for x in es2 if x["id"] == str(aid)), None)
            if ee2 is not None:
                dirty2 = False
                for k2 in animlib.ANIM_FIELDS:
                    v2 = a.get(k2)
                    cur2 = ee2.get(k2)
                    if v2:
                        if cur2 != str(v2):
                            ee2[k2] = str(v2)
                            dirty2 = True
                    elif cur2 is not None:
                        ee2.pop(k2, None)
                        dirty2 = True
                if dirty2:
                    animlib.store(arm, es2)
            count += 1
    finally:
        try:
            ad = getattr(arm, "animation_data", None)
            if ad is not None:
                ad.action = orig_action
        except Exception:
            pass
    return count
