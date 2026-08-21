"""JSON 离线导入：与 mcblend 原版（Nusiq/mcblend build_with_empties +
build_with_armature）逐项一致。

坐标系统与插件同步路径（coord.to_bl_vec 翻 X）**解耦**——mcblend 用
`[x, z, y]` swap 不翻 X、旋转 `(rx, rz, -ry)`（Euler 'XZY'）。2026-08-19
用户实测 JSON 导入效果与 mcblend 有偏差（X 镜像），要求完全一致，故本模块
不复用 apply_snapshot（翻 X 系统），全部按 mcblend 原版数学实现。只服务
`blockblend.import_json`，不参与同步（对象不写 blockblend_id）。

UV/面拓扑复用 mcimport.py 的 mcblend 移植（CubePolygons/_set_uv/
default_uv_for，与坐标系统无关）。

顶层不 import bpy（离线 pytest 只测纯函数；构建函数内惰性 import）。
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple, Collection
import numpy as np

MINECRAFT_SCALE_FACTOR = 16.0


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


# ── 构建（真实 bpy；mcblend build_with_empties + build_with_armature）──

_CUBE_VERTS = [(-0.5, -0.5, -0.5), (-0.5, -0.5, 0.5), (-0.5, 0.5, -0.5),
               (-0.5, 0.5, 0.5), (0.5, -0.5, -0.5), (0.5, -0.5, 0.5),
               (0.5, 0.5, -0.5), (0.5, 0.5, 0.5)]
_CUBE_FACES = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1),
               (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]


def _geometry(geometry: Dict[str, Any]) -> Dict[str, Any]:
    """取 minecraft:geometry[0]（兼容 .bbmodel 转换的无包装结构）。"""
    geo_list = geometry.get("minecraft:geometry")
    if geo_list is not None:
        return geo_list[0] if isinstance(geo_list, list) and geo_list else geo_list
    return geometry


def import_geometry(scene: Any, geometry: Dict[str, Any],
                    with_armature: bool = True) -> Tuple[Any, Dict[str, int]]:
    """按 mcblend 导入 Bedrock geometry dict（loader.load_geometry_dict 输出）。

    build_with_empties：bone → SPHERE Empty（location = 绝对 pivot）、cube →
    Mesh（primitive → set_size → pivot → translate），keep-transform parenting；
    build_with_armature：Empty 转 armature + edit_bones（默认 with_armature=True，
    与 mcblend 默认导入一致）。

    对象不写 blockblend_id（纯离线，不参与同步）。返回 (armature 或 None,
    stats)。
    """
    import bpy
    import mathutils
    from .mcimport import (CoordinatesConverter, CubePolygons, _set_uv,
                           default_uv_for)
    from .loader import _flip_rotation, _flip_origin, _flip_pivot

    geo = _geometry(geometry)
    desc = geo.get("description") or {}
    try:
        tex_w = int(desc.get("texture_width") or 16)
        tex_h = int(desc.get("texture_height") or 16)
    except (TypeError, ValueError):
        tex_w, tex_h = 16, 16
    uv_converter = CoordinatesConverter(
        np.array([[0, tex_w], [0, tex_h]]), np.array([[0, 1], [1, 0]]))
    bones = geo.get("bones") or []
    bone_objs: Dict[str, Any] = {}
    # (obj, bone_name, rotation)
    cube_objs: List[Tuple[Any, str, List[float]]] = []
    # bone name → 原始 BB 值（BL→BB 序列化读值，避免矩阵反推——armature
    # correction + Blender 重解算使反推不精确，mcblend 同：存 mcpivot）
    bb_bones: Dict[str, Dict[str, Any]] = {}

    # 1. bone → SPHERE Empty（location = 绝对 pivot，mcblend _mc_pivot）
    for b in bones:
        name = str(b.get("name") or "bone")
        empty = bpy.data.objects.new(name, None)
        empty.empty_display_type = 'SPHERE'
        empty.empty_display_size = 0.2
        scene.collection.objects.link(empty)
        empty.location = _mc_vec(b.get("pivot") or [0.0, 0.0, 0.0])
        bone_objs[name] = empty
        # 存内部 rotation（geometry 是 bedrock 约定，翻回内部给序列化）
        bb_bones[name] = {
            "id": b.get("id"),
            "pivot": [float(x) for x in (b.get("pivot") or [0.0, 0.0, 0.0])],
            "rotation": _flip_rotation(b.get("rotation")),
        }

    # 2. cube → Mesh（mcblend 构建序列：UV 变换前 → set_size → pivot → translate）
    for b in bones:
        bname = str(b.get("name") or "bone")
        # mcblend _load_bone 默认 mirror=False / inflate=0.0，传给其 cubes
        #（cube 省略字段时继承，_load_cube default_mirror/default_inflate）
        bone_mirror = bool(b.get("mirror") or False)
        bone_inflate = float(b.get("inflate") or 0.0)
        for i, c in enumerate(b.get("cubes") or []):
            cname = str(c.get("name") or f"{bname}.{i + 1}")
            origin = [float(x) for x in (c.get("origin") or [0.0, 0.0, 0.0])]
            size = [float(x) for x in (c.get("size") or [0.0, 0.0, 0.0])]
            # mcblend _load_cube 默认 pivot = (0,0,0)（不是 origin！）
            pivot = [float(x) for x in (c.get("pivot") or [0.0, 0.0, 0.0])]
            rotation = [float(x) for x in (c.get("rotation") or [0.0, 0.0, 0.0])]
            inflate = float(c.get("inflate", bone_inflate))
            mirror = bool(c.get("mirror", bone_mirror))
            uv = c.get("uv")

            mesh = bpy.data.meshes.new(cname)
            mesh.from_pydata(list(_CUBE_VERTS), [], list(_CUBE_FACES))
            obj = bpy.data.objects.new(cname, mesh)
            scene.collection.objects.link(obj)
            # rotation_mode='XZY'（与 _mc_rotation 的欧拉序一致）：后续
            # obj.rotation_euler 分量按 XZY 解释，serialize_mc 反推 rotation
            # 直接读分量（2026-08-21 编辑检测）。必须在 rotate 前设置，
            # 否则 rotate 按默认 'XYZ' 存分量、反推错轴。
            obj.rotation_mode = 'XZY'

            # UV（变换前，bound_box 需要原始 cube）
            layer = mesh.uv_layers.new()
            cp = CubePolygons.build(obj, mirror)
            if isinstance(uv, dict) and uv:
                # mcblend _set_uv 需要完整六面（KeyError 若缺面）；缺失面
                #（Blockbench enabled=false / 未展开）用默认 box UV 补全
                full = dict(default_uv_for(
                    (int(size[0]), int(size[1]), int(size[2])), mirror))
                full.update(uv)
                _set_uv(uv_converter, cp, full, layer)
            else:
                _set_uv(uv_converter, cp,
                        default_uv_for((int(size[0]), int(size[1]), int(size[2])),
                                       mirror),
                        layer)

            # 几何：set_size → pivot(location) → translate(verts)
            positions = _mc_set_size_positions(size, inflate)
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
                    bb_uv[side] = [u0, v0, u0 + du, v0 + dv]
            obj["blockblend_bb"] = {
                "id": c.get("id"),
                "origin": _flip_origin(origin, size),
                "size": list(size),
                "pivot": _flip_pivot(pivot),
                "rotation": _flip_rotation(rotation),
                "inflate": inflate,
                "uv": bb_uv,
                "texture_size": [tex_w, tex_h] if bb_uv else None,
                "texture": c.get("texture"),
            }
            # 材质：有纹理名的 cube 建标准节点树（Image Texture 空节点 +
            # Closest，连 Principled Base Color）。用户拖入图像后保持 Closest
            # ——不需要面板「材质采样 Closest」按钮补设（2026-08-21 决策）。
            tex = c.get("texture")
            if tex:
                try:
                    from .importer import _ensure_material_nodes
                    mats = bpy.data.materials
                    mat = mats.get(tex) or mats.new(tex)
                    if len(obj.data.materials) == 0:
                        obj.data.materials.append(mat)
                    else:
                        obj.data.materials[0] = mat
                    _ensure_material_nodes(mat, tex)
                except Exception:
                    pass  # 离线/异常环境（fake bpy）不崩，纹理名已在存值
            cube_objs.append((obj, bname, rotation))

    # 3. parenting keep-transform（mcblend：matrix_parent_inverse 抵消父世界）
    #    每个 parent 前必须 view_layer.update()：父的 matrix_world 在刚创建/
    #    location 赋值后可能未刷新（缓存 identity），不更新则 inverse 不抵消
    #    → 子世界位置多叠一个父位置（2026-08-19 对照 mcblend 实测）。
    for b in bones:
        bname = str(b.get("name") or "bone")
        p = b.get("parent")
        if p and p in bone_objs and p != bname:
            e = bone_objs[bname]
            e.parent = bone_objs[p]
            bpy.context.view_layer.update()
            e.matrix_parent_inverse = bone_objs[p].matrix_world.inverted()
    for obj, bname, _rot in cube_objs:
        parent = bone_objs.get(bname)
        if parent is not None:
            obj.parent = parent
            bpy.context.view_layer.update()
            obj.matrix_parent_inverse = parent.matrix_world.inverted()

    # 4. 旋转（mcblend 在 parenting 后 rotate，rotate 前也 update）
    for b in bones:
        bname = str(b.get("name") or "bone")
        rot = b.get("rotation") or [0.0, 0.0, 0.0]
        if any(abs(x) > 1e-9 for x in rot):
            bpy.context.view_layer.update()
            bone_objs[bname].rotation_euler.rotate(
                mathutils.Euler(_mc_rotation(rot), 'XZY'))
    for obj, _bname, rot in cube_objs:
        if any(abs(x) > 1e-9 for x in rot):
            bpy.context.view_layer.update()
            obj.rotation_euler.rotate(
                mathutils.Euler(_mc_rotation(rot), 'XZY'))

    stats = {"bones": len(bone_objs), "cubes": len(cube_objs)}
    if not with_armature:
        return None, stats
    return _empties_to_armature(scene, bones, bone_objs, cube_objs,
                                bb_bones), stats


def _empties_to_armature(scene: Any, bones: List[Dict[str, Any]],
                         bone_objs: Dict[str, Any],
                         cube_objs: List[Tuple[Any, str, List[float]]],
                         bb_bones: Optional[Dict[str, Dict[str, Any]]] = None) -> Any:
    """build_with_armature：Empty 层级 → armature + edit_bones（mcblend 原版）。"""
    import bpy
    import mathutils
    if not bone_objs:
        return None
    arm_data = bpy.data.armatures.new("BlockBlendArmature")
    arm_obj = bpy.data.objects.new("Armature", arm_data)
    scene.collection.objects.link(arm_obj)
    # 存 bone 原始 BB 值（BL→BB 序列化读值；Empty 随后删除，值挂 armature）
    if bb_bones:
        arm_obj["blockblend_bb_bones"] = dict(bb_bones)
    bpy.context.view_layer.objects.active = arm_obj
    bpy.ops.object.mode_set(mode='EDIT')
    edit_bones = arm_data.edit_bones
    for b in bones:
        bname = str(b.get("name") or "bone")
        empty = bone_objs.get(bname)
        if empty is None:
            continue
        nb = edit_bones.new(bname)
        nb.head = (0.0, 0.0, 0.0)
        nb.tail = (0.0, 0.3, 0.0)
        nb.matrix = empty.matrix_world
    for b in bones:
        bname = str(b.get("name") or "bone")
        p = b.get("parent")
        if p and p in bone_objs:
            try:
                edit_bones[bname].parent = edit_bones[p]
            except KeyError:
                pass
    bpy.ops.object.mode_set(mode='OBJECT')

    def _keep_transform(obj: Any, bname: str) -> None:
        bpy.context.view_layer.update()
        parent_inverse = obj.matrix_parent_inverse.copy()
        obj.parent = arm_obj
        obj.parent_bone = bname
        obj.parent_type = 'BONE'
        obj.matrix_parent_inverse = parent_inverse
        bpy.context.view_layer.update()
        pb = arm_obj.pose.bones[bname]
        correction = mathutils.Matrix.Translation(pb.head - pb.tail)
        obj.matrix_world = correction @ obj.matrix_world

    for obj, bname, _rot in cube_objs:
        try:
            _keep_transform(obj, bname)
        except Exception:
            pass
    for empty in bone_objs.values():
        bpy.data.objects.remove(empty, do_unlink=True)
    return arm_obj
