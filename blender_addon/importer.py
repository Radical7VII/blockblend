"""Blockbench 快照 → Blender 场景（反向同步，Blockbench 为权威源）。

模块顶层不 import bpy（离线 pytest 约束），bpy 依赖懒加载：
- apply_snapshot 的 data 参数默认在调用时 `import bpy; return bpy.data`；
- 测试通过注入 fake data（沿用 tests/test_serializer.py 的 fake 对象模式）。

合并语义（全量快照 + 按 id diff，与正向序列化对称）：
- bones → Empty（bb_root 不建对象；父先于子拓扑序）
- cubes → Mesh（blockblend_id = payload id；类型不符删除重建）
- 删除场景中 blockblend_id 非空且不在新 payload bones∪cubes 的对象
  （子先于父，防 RuntimeError）；无 blockblend_id 的对象一律不动
- animations → bpy.data.actions（action.blockblend_id = payload id 作身份，
  action.name = payload name；旧 action 删除；Empty 已有用户 action 时
  跳过该 bone 并记 warning）
"""
import math
from typing import Any, Dict, List, Tuple
from . import coord
from . import debuglog
from .serializer import (BB_ROOT, _apply_rot_inv, _model_position,
                         _find_empty_ancestor as _ser_find_empty_ancestor)

# Blockbench 插值 → Blender fcurve 插值
_BB_INTERP = {
    "linear": "LINEAR",
    "step": "CONSTANT",
    "catmullrom": "BEZIER",
    "bezier": "BEZIER",
}

# mcblend 面名（SyncPayload uv 键与 Bedrock 一致）
_MC_SIDES = ('north', 'south', 'east', 'west', 'up', 'down')

# ── cube 网格拓扑与 UV 角表：唯一事实源在 coord（正向 serializer 要用它的
# 逆来提取 UV，两份表各自维护迟早会漂）。此处保留模块级别名，改动只需改
# coord 一处。from_pydata faces 顺序：north(z0), south(z1), down(y0),
# up(y1), west(x0), east(x1)。
_FACE_SIDES = coord.FACE_SIDES_MESH
_FACE_UV_CORNERS = coord.FACE_UV_CORNERS
_rot_uv_corner = coord.rot_uv_corner


def _refresh_matrices():
    """真实 bpy 需要 depsgraph 更新后 matrix_world 才反映新变换；离线无 bpy 跳过。

    隐藏对象（hide_viewport=True，BB visibility=False 导入）**不在 depsgraph**：
    view_layer.update() 不刷新其 matrix_world（2026-08-19 真实 Blender 5.2 实测：
    先 hide 再 update 的 cube matrix_world 恒为 (0,0,0)）。后果：序列化读
    matrix_world 把隐藏 cube 的 pivot/origin 推成 0 → BL→BB 回推后 BB 端该 cube
    位置错乱（用户实测「双向同步回去了一些位置导致模型错误」）。
    修复：临时显示全部隐藏对象 → update（此时矩阵正确求值）→ 恢复隐藏。
    Blender 缓存可见期求值结果，恢复隐藏后 matrix_world 仍保留正确值（实测）。
    """
    try:
        import bpy
        hidden = []
        scene = bpy.context.scene
        if scene is not None:
            for o in scene.objects:
                try:
                    if o.hide_viewport:
                        hidden.append(o)
                        o.hide_viewport = False
                except Exception:
                    pass
        bpy.context.view_layer.update()
        for o in hidden:
            try:
                o.hide_viewport = True
            except Exception:
                pass
    except Exception:
        pass


def _find_by_id(scene: Any, obj_id: str) -> Any:
    """场景中 blockblend_id == obj_id 的第一个对象；无则 None。"""
    for obj in getattr(scene, "objects", []):
        if getattr(obj, "blockblend_id", None) == obj_id:
            return obj
    return None


def _topo_order(bones: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """bones 拓扑排序：父先于子（排除 bb_root）。缺父/成环时按原序兜底。"""
    remaining = [b for b in bones if b.get("id") != BB_ROOT]
    emitted = {BB_ROOT}
    out: List[Dict[str, Any]] = []
    while remaining:
        progressed = False
        for b in list(remaining):
            parent = b.get("parent")
            if parent is None or parent in emitted:
                out.append(b)
                emitted.add(b["id"])
                remaining.remove(b)
                progressed = True
        if not progressed:
            out.extend(remaining)  # 循环/父缺失：剩余按原序，不崩溃
            break
    return out


def _remove_action(data: Any, act: Any) -> None:
    """从 data.actions 移除 action（fake 兼容：无 actions 集合时忽略）。"""
    actions = getattr(data, "actions", None)
    if actions is not None and hasattr(actions, "remove"):
        try:
            actions.remove(act)
        except (TypeError, RuntimeError):
            pass


def _remove_object(scene: Any, data: Any, obj: Any) -> None:
    """从场景与 data.objects 移除对象；孤立的 mesh 数据一并清理。

    注意：真实 bpy 中对象一旦从 data.objects 移除即被释放，之后不能再访问
    其任何属性（ReferenceError），type/data 必须在移除前捕获。
    """
    otype = getattr(obj, "type", None)
    mesh = getattr(obj, "data", None) if otype == 'MESH' else None
    scene_objs = getattr(scene, "objects", None)
    if scene_objs is not None and hasattr(scene_objs, "remove"):
        try:
            scene_objs.remove(obj)
        except ValueError:
            pass
    objs = getattr(data, "objects", None)
    if objs is not None and hasattr(objs, "remove"):
        try:
            objs.remove(obj, do_unlink=True)
        except TypeError:
            objs.remove(obj)
    # 只清理无其他用户的 mesh 数据，避免破坏用户共享 mesh
    if mesh is not None:
        users = getattr(mesh, "users", 1)
        if users is None or users <= 1:
            try:
                data.meshes.remove(mesh)
            except (TypeError, RuntimeError):
                pass


def _delete_stale_objects(scene: Any, data: Any, keep_ids: set) -> int:
    """删除 blockblend_id 非空且不在 keep_ids 的对象（子先于父）。

    删除前先解除其子对象的父引用，防止级联删除新同步出的对象。
    返回删除数。
    """
    all_objs = list(getattr(scene, "objects", []))
    stale = [o for o in all_objs
             if getattr(o, "blockblend_id", "") and o.blockblend_id not in keep_ids]
    stale_ids = {id(o) for o in stale}

    def _depth(o: Any) -> int:
        """父链中落在 stale 集合内的层数（深度越深越先删）。"""
        d = 0
        seen = set()
        cur = getattr(o, "parent", None)
        while cur is not None and id(cur) not in seen:
            seen.add(id(cur))
            if id(cur) in stale_ids:
                d += 1
            cur = getattr(cur, "parent", None)
        return d

    stale.sort(key=_depth, reverse=True)
    removed = 0
    for o in stale:
        for other in list(getattr(scene, "objects", [])):
            if getattr(other, "parent", None) is o:
                other.parent = None
        _remove_object(scene, data, o)
        removed += 1
    return removed


def _delete_named_objects(scene: Any, data: Any, ids: set) -> int:
    """增量模式：删除 blockblend_id 命中 ids 的对象（子先于父）。

    与 _delete_stale_objects 同构（解父引用 + 深度排序），但只删显式列出的 id。
    """
    all_objs = list(getattr(scene, "objects", []))
    targets = [o for o in all_objs
               if getattr(o, "blockblend_id", "") and o.blockblend_id in ids]
    if not targets:
        return 0
    target_ids = {id(o) for o in targets}

    def _depth(o: Any) -> int:
        d = 0
        seen = set()
        cur = getattr(o, "parent", None)
        while cur is not None and id(cur) not in seen:
            seen.add(id(cur))
            if id(cur) in target_ids:
                d += 1
            cur = getattr(cur, "parent", None)
        return d

    targets.sort(key=_depth, reverse=True)
    removed = 0
    for o in targets:
        for other in list(getattr(scene, "objects", [])):
            if getattr(other, "parent", None) is o:
                other.parent = None
        _remove_object(scene, data, o)
        removed += 1
    return removed


def _delete_named_actions(scene: Any, data: Any, ids: set) -> int:
    """增量模式：删除 blockblend_id 命中 ids 的 action（BB 端删动画）。

    只碰插件管理的 action（有 blockblend_id）；用户自建 action 不受影响。

    必须先解绑再删：真实 bpy 的 `data.actions.remove()` 对仍被
    `animation_data.action` 引用的 action 抛 `RuntimeError: must have zero
    users`，而 `_remove_action` 把该异常静默吞掉 → 动画在 BL 端根本没删，
    下一次 BL→BB 正向推送又把它序列化回 BB，删除被回环复活（stats 还虚
    增计数）。全量路径 `_apply_animations` 早就先 `_unassign_action` 了，
    这里对齐（2026-08-13 修）。
    """
    removed = 0
    for act in list(getattr(data, "actions", [])):
        aid = _get_action_id(act)
        if aid and aid in ids:
            _unassign_action(scene, act)
            _remove_action(data, act)
            removed += 1
    return removed


def _link_object(scene: Any, obj: Any) -> None:
    """把对象链进场景（真实 bpy 经 scene.collection.objects.link）。"""
    collection = getattr(scene, "collection", None)
    if collection is not None:
        collection.objects.link(obj)
        return
    objects = getattr(scene, "objects", None)
    if objects is not None and hasattr(objects, "append"):
        objects.append(obj)


def _upsert_bone(scene: Any, data: Any, bone: Dict[str, Any], scale: float) -> Any:
    """按 payload bone 创建/更新 Empty（mcblend 风格：SPHERE 显示）。

    新建：location = 绝对 pivot 直接映射（随后 parenting 阶段转父局部）；
    rotation = 相对父局部（不变）。

    复用（增量对账，spec 2026-08-04）：已有 Empty 且 rotation rest 与目标一致
    时跳过写入——rest 未变不写 transform 是动画不跳的前提（fcurve 值 =
    rest + delta）。location rest 变化由 parenting 阶段统一处理（标准 parent
    下 location 是父局部，upsert 阶段无刷新后的父矩阵可比）。
    rotation rest 实际变化且该对象有动画引用时，先平移 fcurve
    （_remap_rest_fcurves）再改 rest，保持动画 delta 不变。
    """
    bid = bone["id"]
    existing = _find_by_id(scene, bid)
    if existing is not None and existing.type != 'EMPTY':
        _remove_object(scene, data, existing)
        existing = None
    # rotation_mode 必须 XZY（在 rotation_euler 赋值/比较之前设）：rotation_euler
    # 分量是 XZY 语义（映射 (-rad(rx), rad(rz), rad(ry))）。用户自建 Empty 默认
    # 'XYZ'，赋值后切 mode 虽碰巧生效但脆弱，统一先设 mode（2026-08-06）。
    if existing is None:
        empty = data.objects.new(bone["name"], None)  # None 数据 → EMPTY
        empty.blockblend_id = bid
        _link_object(scene, empty)
        empty.rotation_mode = 'XZY'
        empty.rotation_euler = coord.rotation_to_blender_euler(bone["rotation"])
        empty.location = coord.to_bl_vec(bone["pivot"], scale)
        empty.name = bone["name"]
        # last-applied rest 记录（动画求值驱动 location/rotation_euler，
        # 检测必须用记录值而非被驱动的属性）
        empty["blockblend_rest_loc"] = tuple(empty.location)
        empty["blockblend_rest_rot"] = tuple(empty.rotation_euler)
        debuglog.log(f"[BB→BL] 新建 bone {bone['name']}({bid}) "
                     f"pivot={debuglog.fmt(bone['pivot'])} rot={debuglog.fmt(bone['rotation'])} → "
                     f"loc={debuglog.fmt(empty.location)} euler={debuglog.fmt(empty.rotation_euler)} (XZY)")
    else:
        empty = existing
        empty.rotation_mode = 'XZY'
        new_rot = coord.rotation_to_blender_euler(bone["rotation"])
        old_rot = empty.get("blockblend_rest_rot")
        old_rot = tuple(old_rot) if old_rot is not None else tuple(empty.rotation_euler)
        rest_changed = not _dims_close(old_rot, tuple(new_rot))
        if rest_changed:
            # rest 变化 + 有动画引用 → 先平移 fcurve 保持 delta，再改 rest
            if _has_action(empty):
                _remap_rest_fcurves(
                    empty, None, old_rot, None, new_rot)
            empty.rotation_euler = new_rot
            empty["blockblend_rest_rot"] = tuple(new_rot)
        if empty.name != bone["name"]:
            empty.name = bone["name"]
        debuglog.log(f"[BB→BL] 复用 bone {bone['name']}({bid}) "
                     f"pivot={debuglog.fmt(bone['pivot'])} rot={debuglog.fmt(bone['rotation'])} → "
                     f"loc={debuglog.fmt(empty.location)} euler={debuglog.fmt(empty.rotation_euler)} "
                     f"(XZY, rest_changed={rest_changed})")
    # mcblend 风格：bone 用 SPHERE 空对象显示（球体，可见性直观）
    try:
        empty.empty_display_type = 'SPHERE'
        empty.empty_display_size = 0.2
    except Exception:
        pass
    # 强制 scale=1：BB bone 无 scale 字段（payload 仅 pivot/rotation）。
    # 非 1 scale 会污染子 cube 的世界 dimensions（序列化 size 与 apply 比较都偏），
    # 与 _upsert_cube 的 scale 重置配套，消除 BL 里 S 缩放 bone 的脏状态。
    try:
        empty.scale = (1.0, 1.0, 1.0)
    except Exception:
        pass
    return empty


def _has_action(obj: Any) -> bool:
    """对象是否有 activity action（动画引用）。"""
    ad = getattr(obj, "animation_data", None)
    return ad is not None and getattr(ad, "action", None) is not None


def _remap_rest_fcurves(empty: Any, old_loc: Tuple, old_rot: Tuple,
                        new_loc: Tuple, new_rot: Tuple) -> None:
    """bone rest 变化时平移其 action fcurve，保持动画 delta 不变。

    location/rotation_euler fcurve 整体平移 (新 rest − 旧 rest)（Blender 分量）；
    rotation 平移用欧拉分量差（delta 语义近似）；scale 乘性不动。仅作用于
    引用该 Empty 的 action 当前对象通道（_fcurves_for 按 slot 取）。
    通道为 None 时跳过（rest 只改了一侧：upsert 阶段只处理 rotation，
    parenting 阶段只处理 location）。
    """
    action = None
    ad = getattr(empty, "animation_data", None)
    if ad is not None:
        action = getattr(ad, "action", None)
    if action is None:
        return
    d_loc = (tuple(new_loc[i] - old_loc[i] for i in range(3))
             if old_loc is not None and new_loc is not None else None)
    d_rot = (tuple(new_rot[i] - old_rot[i] for i in range(3))
             if old_rot is not None and new_rot is not None else None)
    fcs = _fcurves_for(action, empty)
    if fcs is None:
        return
    for fc in fcs:
        path = getattr(fc, "data_path", "")
        idx = getattr(fc, "array_index", 0)
        if path == "location" and d_loc is not None and 0 <= idx < 3 and d_loc[idx]:
            _shift_fcurve_points(fc, d_loc[idx])
        elif path == "rotation_euler" and d_rot is not None and 0 <= idx < 3 and d_rot[idx]:
            _shift_fcurve_points(fc, d_rot[idx])


def _shift_fcurve_points(fc: Any, delta: float) -> None:
    """fcurve 全部 keyframe 值平移 delta。

    真实 bpy 的 kp.co 是可变 Vector（co[1] += delta）；离线 fake 用 tuple
    （不可变）→ 重建。
    """
    for kp in getattr(fc, "keyframe_points", []):
        try:
            kp.co[1] += delta
        except TypeError:
            kp.co = (kp.co[0], kp.co[1] + delta)


def _reset_parent_inverse(obj: Any) -> None:
    """强制 matrix_parent_inverse = I。

    `obj.parent = x` 在 Blender 5.x 默认 Keep Transform，会写入非单位
    inverse 把父旋转抵消掉——视觉变成未旋转绑定姿势（胳膊更贴身、
    耳朵更平），回写 BB 再叠一次旋转就会「炸开」。赋值 Identity 在
    5.2 可能被 depsgraph 覆盖，优先原地 .identity()。
    """
    mpi = getattr(obj, "matrix_parent_inverse", None)
    if mpi is None:
        return
    ident = getattr(mpi, "identity", None)
    if callable(ident):
        try:
            ident()
            return
        except Exception:
            pass
    try:
        import mathutils
        obj.matrix_parent_inverse = mathutils.Matrix.Identity(4)
    except Exception:
        pass


def _parent_bone(obj: Any, parent: Any, abs_loc: Tuple,
                 parent_abs_loc: Tuple = (0.0, 0.0, 0.0)) -> None:
    """设置 parent + location rest（标准 Blender 语义：移动/旋转父时子跟随）。

    abs_loc / parent_abs_loc = 模型坐标（BB 语义未旋转绝对，Blender 分量、
    已映射/缩放，来自 payload pivot）。location = abs_loc − parent_abs_loc
    （模型坐标差）：BB 渲染公式（子显示 = 父世界 + R_parent·(oc − oc_parent)）
    与 Blender 标准 parent（world = 父矩阵 × 局部）同构。
    """
    if parent is None:
        _set_rest_location(obj, abs_loc)
        obj.parent = None
        debuglog.log(f"[BB→BL] parent {getattr(obj, 'name', '?')}"
                     f"({getattr(obj, 'type', '?')}, {getattr(obj, 'blockblend_id', '?')}) → 根 "
                     f"abs_loc={debuglog.fmt(abs_loc)}")
        return
    new_loc = tuple(abs_loc[i] - parent_abs_loc[i] for i in range(3))
    # 先挂父再写局部：避免「先写成局部当世界、再 Keep Transform」把
    # inverse 算到错误世界位置上。
    obj.parent = parent
    _reset_parent_inverse(obj)
    _set_rest_location(obj, new_loc)
    _reset_parent_inverse(obj)
    debuglog.log(f"[BB→BL] parent {getattr(obj, 'name', '?')}"
                 f"({getattr(obj, 'type', '?')}, {getattr(obj, 'blockblend_id', '?')}) → "
                 f"{getattr(parent, 'name', '?')} "
                 f"abs_loc={debuglog.fmt(abs_loc)} parent_abs={debuglog.fmt(parent_abs_loc)} "
                 f"loc={debuglog.fmt(new_loc)}")


def _set_rest_location(obj: Any, new_loc: Tuple) -> None:
    """写 location rest；有动画引用且变化（容差）时先平移 fcurve 保持 delta。

    rest 检测/remap 的 old 值用 `blockblend_rest_loc` 自定义属性（上次 apply 的
    rest），**不读 obj.location**：挂 action 的对象被动画求值驱动（location =
    rest + delta，view_layer.update 后覆盖手动赋值），读属性会把动画姿态当
    rest → 每次同步都误判 rest 变化 → fcurve 每帧平移累积漂移。记录值不受
    动画求值影响，手动编辑（用户移动 bone）时记录值保持旧 rest → 检测仍正确。
    """
    old = obj.get("blockblend_rest_loc")
    if old is None:
        # 旧对象/用户自建对象无记录：兜底用当前属性（动画驱动下首次会误判一次，
        # 写入记录后自愈；无动画对象属性即真 rest，行为与旧版一致）
        old = tuple(obj.location)
    else:
        old = tuple(old)
    if _dims_close(old, tuple(new_loc)):
        return
    if _has_action(obj):
        _remap_rest_fcurves(obj, old, None, tuple(new_loc), None)
    obj.location = new_loc
    obj["blockblend_rest_loc"] = tuple(new_loc)


def _rebuild_mesh(mesh: Any, obj: Any, cube: Dict[str, Any], scale: float) -> None:
    """按 payload cube 重建 mesh —— mcblend 技术（与 json 导入同一构建路径）。

    主路径（正尺寸 + 无 face.rotation）：标准 1×1×1 cube 顶点 →
    CubePolygonsSolver 从 bound_box 求解六面 → _set_uv（uv/uv_size 像素 →
    0..1，V 翻转，缺省面 0 面积纹理外）→ _mc_set_size → _mc_translate
    （与 mcimport.build_with_empties 完全同序列）。
    回退路径（负尺寸 BB 镜像 cube，或 face.rotation ≠ 0 的 Blockbench 扩展
    面——mcblend UV 格式无法表达旋转）：查表 _FACE_UV_CORNERS
    （与 mcblend MC_MAPPING_UV_ORDERS 交叉验证一致）。
    """
    uv_data = cube.get("uv") or {}
    tex_size = cube.get("texture_size")
    has_uv = bool(uv_data) and tex_size is not None
    neg = any(s < 0 for s in cube["size"])
    # 0 尺寸轴（含极小值）也必须走 legacy：CubePolygons.build 要求 12 边/6
    # 四边形/8 独立角点，0 厚度薄片（如瞳孔贴片 z=0）顶点重合 → 边 <12 →
    # 抛 "is not a cube" → 整个 apply 500 → BB 无限退避。legacy 按角点直接
    # to_bl_vec 建退化面，Blender 接受（2026-08-18 真实模型验证）。
    degenerate = any(abs(s) < 1e-6 for s in cube["size"])
    rotated = has_uv and any(
        int(f.get("rotation", 0) or 0) != 0 for f in uv_data.values())
    if neg or degenerate or rotated or not has_uv:
        _rebuild_mesh_legacy(mesh, cube, scale)
        return
    _rebuild_mesh_mc(mesh, obj, cube, scale, tex_size)


def _rebuild_mesh_mc(mesh: Any, obj: Any, cube: Dict[str, Any], scale: float,
                     tex_size: Any) -> None:
    """mcblend 构建序列：标准 cube → CubePolygons 求解 UV → 尺寸/平移。

    scale 归一化（s = 16/scale）后走 mcblend 变换函数（内部 /16）；
    scale = 16（默认）时与导入完全一致。
    """
    from .mcimport import (CoordinatesConverter, CubePolygons, _mc_set_size,
                           _mc_translate, _set_uv, default_uv_for)
    import numpy as np

    origin = cube["origin"]
    size = cube["size"]
    pivot = cube["pivot"]
    uv_data = cube.get("uv") or {}

    # 1. 标准 1×1×1 cube（8 顶点 ±0.5，6 面）——与 primitive_cube_add 同构
    mesh.clear_geometry()
    verts = [(-0.5, -0.5, -0.5), (-0.5, -0.5, 0.5), (-0.5, 0.5, -0.5),
             (-0.5, 0.5, 0.5), (0.5, -0.5, -0.5), (0.5, -0.5, 0.5),
             (0.5, 0.5, -0.5), (0.5, 0.5, 0.5)]
    faces = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1),
             (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    mesh.from_pydata(verts, [], faces)
    try:
        mesh.update()  # bound_box 刷新（CubePolygons.build 采样用）
    except Exception:
        pass
    # mesh 刚重建为 ±0.5：obj.bound_box 是 object 级缓存，clear_geometry+
    # from_pydata 不触发 depsgraph reeval，复用路径会残留旧尺寸（非 cube）→
    # CubePolygons.build solver "is not a cube"（2026-08-06）。检测到旧值
    # 才刷新（新建路径首次读即正确，零开销）。
    try:
        import bpy
        bb0 = obj.bound_box[0]
        if (abs(bb0[0] + 0.5) > 1e-6 or abs(bb0[1] + 0.5) > 1e-6
                or abs(bb0[2] + 0.5) > 1e-6):
            bpy.context.view_layer.update()
    except Exception:
        pass

    # 2. UV（变换前采样，mcblend 原版顺序）：缺省面 0 面积（纹理外）
    w, h = float(tex_size[0]), float(tex_size[1])
    if w > 0 and h > 0:
        conv = CoordinatesConverter(
            np.array([[0, w], [0, h]]), np.array([[0, 1], [1, 0]]))
        cp = CubePolygons.build(obj, mirror=False)
        layers = getattr(mesh, "uv_layers", None)
        if layers is not None:
            active = getattr(layers, "active", None)
            if active is None or len(getattr(active, "data", [])) != 24:
                if active is not None:
                    try:
                        layers.remove(active)
                    except Exception:
                        pass
                active = layers.new()
            uv_mc = {side: {"uv": [0.0, -1.0], "uv_size": [0.0, 0.0]}
                     for side in _MC_SIDES}
            for side, f in uv_data.items():
                u0, v0, u1, v1 = (float(x) for x in f["uv"])
                if u1 - u0 == 0.0 and v1 - v0 == 0.0:
                    # autouv 元素：BB 未展开（face.uv 缺失 → [0,0,0,0]），
                    # 用 Bedrock 默认 box 展开生成可见 UV
                    default = default_uv_for(
                        cast_size(size))[side]
                    uv_mc[side] = default
                else:
                    uv_mc[side] = {"uv": [u0, v0],
                                   "uv_size": [u1 - u0, v1 - v0]}
            _set_uv(conv, cp, uv_mc, active)

    # 3. 几何：scale 归一化后走 mcblend 变换
    s = 16.0 / scale
    _mc_set_size(obj, [v * s for v in size],
                 inflate=float(cube.get("inflate") or 0.0) * s)
    _mc_translate(obj, [v * s for v in origin], [v * s for v in size],
                  [v * s for v in pivot])


def cast_size(size: Any) -> Any:
    """size → 默认 UV 展开用的 (int, int, int)（default_uv_for 要求）。"""
    return (int(size[0]), int(size[1]), int(size[2]))


def _rebuild_mesh_legacy(mesh: Any, cube: Dict[str, Any], scale: float) -> None:
    """查表回退：负尺寸镜像 cube / face.rotation ≠ 0 的面。

    顶点(角点−pivot 映射) + 面 + UV 层：
    - 有 UV 数据（带纹理）时只保留 uv 中的面（BB enabled 面），并按
      Blockbench 渲染语义写 UV 层（角查表 _FACE_UV_CORNERS + face.rotation）；
    - 无纹理时保留全部 6 面，不建 UV 层（用户后续自行 unwrap）；
    - size 任一分量为负（BB 镜像 cube）时面翻转（法线反向），UV 角同步反序。
    """
    origin = cube["origin"]
    size = cube["size"]
    pivot = cube["pivot"]
    neg = any(s < 0 for s in size)
    uv_data = cube.get("uv") or {}
    tex_size = cube.get("texture_size")
    has_uv = bool(uv_data) and tex_size is not None
    if has_uv:
        keep = [(i, s) for i, s in enumerate(_FACE_SIDES) if s in uv_data]
    else:
        keep = [(i, s) for i, s in enumerate(_FACE_SIDES)]

    verts = []
    for i in range(8):
        p = [
            origin[0] + (size[0] if i & 1 else 0.0),
            origin[1] + (size[1] if i & 2 else 0.0),
            origin[2] + (size[2] if i & 4 else 0.0),
        ]
        d = [p[j] - pivot[j] for j in range(3)]
        # 顶点相对对象原点（= 枢轴映射处）：[-dx, dz, dy] / scale
        verts.append(coord.to_bl_vec(d, scale))
    all_faces = coord.CUBE_MESH_FACES  # 与正向 face_corner_uv_map 同源
    faces = []
    corners = []  # 与 faces 平行的 UV 角序列
    for idx, side in keep:
        f = all_faces[idx]
        cs = _FACE_UV_CORNERS[side]
        if has_uv and side in uv_data:
            rot = int(uv_data[side].get("rotation", 0) or 0) // 90
            cs = tuple(_rot_uv_corner(c, rot) for c in cs)
        if neg:
            f = (f[0], f[3], f[2], f[1])  # 面翻转（法线反向）
            cs = (cs[0], cs[3], cs[2], cs[1])
        faces.append(f)
        corners.append(cs)

    # from_pydata 是追加语义（不清空旧几何，Blender 5.1 实测），重建前必须清空
    mesh.clear_geometry()
    mesh.from_pydata(verts, [], faces)

    if not has_uv:
        return
    uv_layers = getattr(mesh, "uv_layers", None)
    if uv_layers is None:
        return
    layer = getattr(uv_layers, "active", None)
    if layer is None or len(getattr(layer, "data", [])) != 4 * len(faces):
        # 层缺失或几何重建后数据不同步：重建 UV 层
        try:
            if layer is not None:
                uv_layers.remove(layer)
        except Exception:
            pass
        layer = uv_layers.new()
    w, h = float(tex_size[0]), float(tex_size[1])
    if w <= 0 or h <= 0:
        return
    for fi, (idx, side) in enumerate(keep):
        rect = uv_data[side]["uv"]
        u0, v0, u1, v1 = (float(x) for x in rect)
        for off, (a_idx, b_idx) in enumerate(corners[fi]):
            u = u0 if a_idx == 0 else u1
            v = v0 if b_idx == 0 else v1
            # BB v 向下 → Blender v 向上（翻转）
            layer.data[fi * 4 + off].uv = (u / w, 1.0 - v / h)


def _dims_close(a: Tuple, b: Tuple, tol: float = 1e-4) -> bool:
    """尺寸逐分量近似比较（scale 换算后有浮点误差）。"""
    return all(abs(x - y) <= tol for x, y in zip(a, b))


def _apply_textures(data: Any, textures) -> int:
    """payload.textures → Blender images（PNG base64 → images.load）。

    2026-08-18：BB→BL 位图传输——同步过来的模型材质不再只有名字，直接
    创建 Blender image（内嵌 .blend）赋给 Image Texture 节点。位图缺失
    （source 空 / 旧端不带 textures）→ 跳过，BL 端用户手动指定（既有行为）。

    Blender 5.1 Python 无 PIL（实测），用自带 images.load 解码 PNG：
    base64 写临时文件 → load → 复制像素 → pack() 内嵌 .blend。幂等：
    同名 image 已存在则更新像素（重拉取覆盖）。

    返回创建/更新的 image 数。解码/加载失败 → 跳过该纹理不崩。
    """
    if not textures:
        return 0
    import base64
    import os
    import tempfile
    images = getattr(data, "images", None)
    if images is None:
        return 0
    count = 0
    for tex in textures or []:
        name = tex.get("name")
        source = tex.get("source") or ""
        if not name or not source:
            continue
        try:
            b64 = source.split(",", 1)[-1]
            png = base64.b64decode(b64)
            fd, path = tempfile.mkstemp(suffix=".png")
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(png)
                bl_img = images.get(name)
                if bl_img is None:
                    bl_img = images.load(path)
                    bl_img.name = name
                else:
                    # 重拉取：已有同名 → load 临时图复制像素再删临时
                    tmp = images.load(path)
                    bl_img.pixels = tmp.pixels
                    images.remove(tmp)
                try:
                    bl_img.pack()  # 内嵌 .blend，跨会话保留
                except Exception:
                    pass
                count += 1
            finally:
                try:
                    os.unlink(path)
                except OSError:
                    pass
        except Exception:
            continue  # 单纹理失败不崩，其余照常
    return count


def _set_material_closest(scene: Any) -> int:
    """把场景所有材质里 Image Texture 节点的图像采样设为 Closest。

    返回实际改动的材质数。用户手动指定图像后（interpolation 默认 Linear），
    用面板「材质采样 Closest」补设。幂等：已 Closest 的不计数。
    """
    changed = 0
    for obj in getattr(scene, "objects", []) or []:
        if getattr(obj, "type", None) != 'MESH':
            continue
        mesh = getattr(obj, "data", None)
        for mat in getattr(mesh, "materials", None) or []:
            if mat is None:
                continue
            try:
                nt = getattr(mat, "node_tree", None)
                if nt is None:
                    continue
                for node in getattr(nt, "nodes", None) or []:
                    if getattr(node, "type", "") != "TEX_IMAGE":
                        continue
                    # 采样是节点属性（Blender 5.x Image 无 interpolation）
                    if getattr(node, "interpolation", None) != "Closest":
                        node.interpolation = "Closest"
                        changed += 1
            except (AttributeError, TypeError, ValueError):
                continue
    return changed


def _ensure_material_nodes(mat: Any, texture_name: str) -> None:
    """确保材质有节点树 + Image Texture 节点，已有图像的采样设为 Closest。

    BB 同步来的材质只有名字（位图不过协议，用户后续手动指定图像）。这里
    建标准节点树（Principled BSDF + Image Texture 空节点连 Base Color），
    用户拖入贴图即生效；已有图像时强制 `interpolation = 'Closest'`——
    Minecraft 像素风需要最近邻采样保持像素锐利，Blender 默认 Linear 会把
    像素模糊（2026-08-18）。

    只增强不破坏：材质已有自定义节点树时，不重建，仅确保存在 Image
    Texture 节点（没有则加）并设已有图像采样。离线/异常环境（fake bpy）
    静默跳过，不崩。
    """
    try:
        if not getattr(mat, "use_nodes", False):
            mat.use_nodes = True
        nt = getattr(mat, "node_tree", None)
        if nt is None:
            return
        nodes = list(getattr(nt, "nodes", None) or [])
        tex_node = next(
            (n for n in nodes if getattr(n, "type", "") == "TEX_IMAGE"), None)
        if tex_node is None:
            tex_node = nt.nodes.new("ShaderNodeTexImage")
            tex_node.name = f"{texture_name}_texture"
            # 连到 Principled BSDF 的 Base Color（有 Principled 才连）
            principled = next(
                (n for n in nodes if getattr(n, "type", "") == "BSDF_PRINCIPLED"),
                None)
            if principled is not None:
                nt.links.new(
                    tex_node.outputs["Color"], principled.inputs["Base Color"])
        img = getattr(tex_node, "image", None)
        # 赋位图（BB→BL 传输，2026-08-18）：按纹理名匹配 data.images——
        # _apply_textures 已创建同名 image。位图缺失（旧端/无源）→ 保持现状
        # 用户手动指定。
        try:
            import bpy as _bpy
            bl_img = _bpy.data.images.get(texture_name)
            if bl_img is not None and img is not bl_img:
                tex_node.image = bl_img
                img = bl_img
        except Exception:
            pass
        # 采样是节点属性（ShaderNodeTexImage.interpolation），不是 Image——
        # Blender 5.x 实测 Image 无 interpolation。有图像时设 Closest（像素风）；
        # 图像为空时也设（用户拖入图像后保持 Closest）。
        try:
            tex_node.interpolation = "Closest"
        except (AttributeError, TypeError, ValueError):
            pass
    except Exception:
        # 离线 fake / 异常材质（只读等）：不崩，材质名已在槽里
        pass


def _apply_material(data: Any, mesh: Any, cube: Dict[str, Any]) -> None:
    """主纹理名 → mesh 材质槽 + 节点树（Image Texture 采样 Closest）。

    材质名保留，位图不随协议传输——用户后续在节点里指定图像；指定后采样
    已是 Closest（节点树建立时若无图则留空，用户拖图后 interpolation 由
    新建材质时统一设，或点面板「材质采样 Closest」补设）。
    """
    texture_name = cube.get("texture")
    if not texture_name:
        return
    mats = getattr(mesh, "materials", None)
    data_mats = getattr(data, "materials", None)
    if mats is not None and data_mats is not None:
        mat = None
        if hasattr(data_mats, "get"):
            mat = data_mats.get(texture_name)
        if mat is None:
            mat = data_mats.new(texture_name)
        if mat is None:
            return
        _ensure_material_nodes(mat, texture_name)
        # 槽非空时**替换**而非跳过：BB 改 cube 纹理（skin → steel）会经
        # _cube_geom_sig 触发重建，但 clear_geometry() 不清材质槽——只在
        # 空槽 append 会让 UV 按新纹理重建、材质槽却留着旧纹理名，出现
        # 「UV 是新的、材质是旧的」不一致（2026-08-13 修）。
        if len(mats) == 0:
            mats.append(mat)
        elif mats[0] is not mat:
            mats[0] = mat


def _cube_geom_sig(cube: Dict[str, Any]) -> tuple:
    """payload cube 的网格内容签名：决定 _rebuild_mesh 输出的全部输入。

    覆盖 origin/size/pivot（顶点位置）+ UV 面矩形/旋转 + 纹理（UV 解算与
    材质）。size 进签名而非依赖 mesh.dimensions 比较——dims 读取依赖 depsgraph
    刷新（读取时机不可靠），且 origin/pivot 变化不改变 dims，只比较 dims 会
    漏掉「BB 移动 cube 盒子（from/to += Δ，pivot 不动）」——BB 源码
    moveVector/transform.js 移动 cube 只改 from/to，pivot 只在根节点无旋转父
    时才跟随——origin 变了而 size/pivot/rotation 全不变时，mesh 顶点
    （= 角点 − pivot）必须重建，否则 Blender 里 cube 纹丝不动（2026-08-07
    实测复现）。
    """
    uv = cube.get("uv") or {}
    uv_sig = tuple(sorted(
        (str(k), tuple(float(x) for x in f.get("uv") or ()),
         int(f.get("rotation", 0) or 0))
        for k, f in uv.items()))
    tex_size = cube.get("texture_size")
    return (
        tuple(float(x) for x in cube.get("origin") or ()),
        tuple(float(x) for x in cube.get("size") or ()),
        tuple(float(x) for x in cube.get("pivot") or ()),
        uv_sig,
        cube.get("texture"),
        tuple(float(x) for x in tex_size) if tex_size else None,
    )


def _upsert_cube(scene: Any, data: Any, cube: Dict[str, Any], scale: float) -> Any:
    """按 payload cube 创建/更新 Mesh（mcblend 风格：位置 = 绝对 pivot，
    随后 parenting 阶段转父局部）。网格顶点 = 角点 − pivot
    （与 mcblend 的 ±size/2 + (origin−pivot+size/2) 数学等价）。

    增量对账（spec 2026-08-04）：已有 Mesh 且 name/rotation/几何签名与目标
    一致时跳过重建（模型跟随每 1s 触发，全量重建不可接受）。几何签名
    （_cube_geom_sig）覆盖 origin/size/pivot/UV/纹理——BB 移动 cube 盒子时
    origin 变化而 size/pivot/rotation 不变，只比 dims 会漏重建（2026-08-07
    bug 修复）。旧对象无签名 → 保守重建一次并写入（方向安全）。
    location rest 由 parenting 阶段统一处理（标准 parent 下是父局部）。
    """
    cid = cube["id"]
    existing = _find_by_id(scene, cid)
    if existing is not None and existing.type != 'MESH':
        _remove_object(scene, data, existing)
        existing = None
    if existing is None:
        mesh = data.meshes.new(cube["name"])
        obj = data.objects.new(cube["name"], mesh)
        obj.blockblend_id = cid
        _link_object(scene, obj)
        obj.rotation_mode = 'XZY'
        obj.rotation_euler = coord.rotation_to_blender_euler(cube["rotation"])
        obj.location = coord.to_bl_vec(cube["pivot"], scale)
        obj["blockblend_rest_loc"] = tuple(obj.location)
        _rebuild_mesh(mesh, obj, cube, scale)
        _apply_material(data, mesh, cube)
        obj["blockblend_geom_sig"] = str(_cube_geom_sig(cube))
        _store_roundtrip_props(obj, cube)
        mesh.name = cube["name"]
        debuglog.log(f"[BB→BL] 新建 cube {cube['name']}({cid}) "
                     f"origin={debuglog.fmt(cube['origin'])} size={debuglog.fmt(cube['size'])} "
                     f"pivot={debuglog.fmt(cube['pivot'])} rot={debuglog.fmt(cube['rotation'])} → "
                     f"loc={debuglog.fmt(obj.location)} euler={debuglog.fmt(obj.rotation_euler)} (XZY)")
    else:
        obj = existing
        mesh = obj.data
        # 强制 scale=1：BB cube 无 scale 概念，尺寸全由 mesh 顶点表达。
        # 用户在 BL 用 S 缩放留下非 1 scale → obj.dimensions（世界，含 scale）
        # 与 payload size 不自洽，每次 apply 触发重建并在非 1 scale 上叠加 →
        # 移动后视觉「又缩放一次」（2026-08-05）。
        try:
            obj.scale = (1.0, 1.0, 1.0)
        except Exception:
            pass
        # rotation_mode 必须 XZY：rotation_euler 分量是 XZY 语义（映射
        # (-rad(rx), rad(rz), rad(ry))）。用户自建对象默认 'XYZ'，直接赋值
        # 会被 Blender 按 XYZ 合成 → 角度错乱（2026-08-06 实测：分量对、
        # mode 错）。先设 mode 再赋值/比较，与 _upsert_bone 一致。
        obj.rotation_mode = 'XZY'
        new_rot = coord.rotation_to_blender_euler(cube["rotation"])
        # 几何签名比较（权威）：上次构建该 mesh 的 payload 输入与本次一致才跳过。
        # 覆盖 origin/size/pivot/UV/纹理——origin 变化（BB 移动 cube 盒子）
        # 不改变 dims，旧 dims 比较会漏重建（2026-08-07 bug 修复）。旧对象
        # 无签名 → 不等 → 重建一次并写入（方向安全）。
        geom_same = (obj.name == cube["name"]
                     and tuple(obj.rotation_euler) == tuple(new_rot)
                     and obj.get("blockblend_geom_sig") == str(_cube_geom_sig(cube)))
        if not geom_same:
            obj.name = cube["name"]
            obj.rotation_euler = new_rot
            mesh.name = cube["name"]
            _rebuild_mesh(mesh, obj, cube, scale)
            _apply_material(data, mesh, cube)
            obj["blockblend_geom_sig"] = str(_cube_geom_sig(cube))
        # 无条件写：visibility / inflate / texture_size 都不进 _cube_geom_sig，
        # 放在 geom_same 分支里的话「只在 BB 里切了可见性」会被整个跳过。
        # 幂等且便宜，不必为它扩几何签名（扩了反而会触发无谓的网格重建）。
        _store_roundtrip_props(obj, cube)
        debuglog.log(f"[BB→BL] 复用 cube {cube['name']}({cid}) "
                     f"origin={debuglog.fmt(cube['origin'])} size={debuglog.fmt(cube['size'])} "
                     f"pivot={debuglog.fmt(cube['pivot'])} rot={debuglog.fmt(cube['rotation'])} → "
                     f"loc={debuglog.fmt(obj.location)} euler={debuglog.fmt(obj.rotation_euler)} "
                     f"(XZY, geom_same={geom_same})")
    return obj


def _store_roundtrip_props(obj: Any, cube: Dict[str, Any]) -> None:
    """把只存在于 BB 协议、Blender 里没有原生载体的字段记到对象自定义属性。

    - `blockblend_texture_size`：正向序列化把 Blender 的 0..1 UV 还原成 BB
      像素坐标需要纹理尺寸。BB 只发纹理名不发位图，Blender 侧材质因此没有
      图像可读尺寸——不记下来的话，BB 建的模型经 Blender 转一圈推回去就会
      因为拿不到尺寸而整个 UV 丢失。用户后续在 Blender 里指定了真实贴图时，
      `serializer._texture_size` 优先用图像实际尺寸，这里只作兜底。
    - `blockblend_inflate`：Bedrock 的外扩像素数，Blender 无对应概念。
    """
    tex_size = cube.get("texture_size")
    try:
        if tex_size and len(tex_size) >= 2:
            obj["blockblend_texture_size"] = (int(tex_size[0]), int(tex_size[1]))
    except (TypeError, ValueError):
        pass
    try:
        obj["blockblend_inflate"] = float(cube.get("inflate") or 0.0)
    except (TypeError, ValueError):
        pass
    # 镜像 cube（size 负轴）：Blender dimensions 恒正，重建后 size 负号丢失 →
    # BL→BB 推回 size 正 → BB 端盒子翻转（cat 等 24 cube 渲染错位 2.8-3.8px，
    # 2026-08-18 render_cmp 实测）。记每轴符号，序列化时恢复（用户自建对象无
    # 此属性 → 默认全 +1 不翻转，安全）。
    try:
        obj["blockblend_mirror"] = tuple(
            -1.0 if float(s) < 0 else 1.0 for s in cube.get("size") or (1, 1, 1))
    except (TypeError, ValueError):
        pass
    # visibility → Blender 原生隐藏开关（缺失 = 可见，兼容旧端）。
    # 写 hide_viewport 而非 hide_set()：前者随 .blend 保存且不依赖 view
    # layer；正向 _cube_visible 两个开关都看，round-trip 一致。
    vis = cube.get("visibility")
    if vis is not None:
        try:
            want = not bool(vis)
            # 值未变不写：RNA 可见性写可能 tag 对象触发 depsgraph_update_post
            # → _on_depsgraph_update 置 _dirty → apply 后又多一次序列化轮回
            #（回声会被 ack 吞，但白耗一轮；2026-08-13 审计发现）。
            if getattr(obj, "hide_viewport", None) != want:
                obj.hide_viewport = want
        except (AttributeError, TypeError):
            pass


def _fcurves_for(action: Any, obj: Any):
    """action 中属于 obj 的 fcurve 容器（兼容 4.4+ action slots 与 4.3 直读）。

    4.3 及更早：action.fcurves 直接返回（共享）。4.4+：经 obj 的
    animation_data.action_slot 取 channelbag；obj 尚无 slot（新对象）时返回
    None——调用方跳过清除/插值设置，keyframe_insert 会自动建 slot。
    """
    fcurves = getattr(action, "fcurves", None)
    if fcurves is not None:
        return fcurves
    try:
        from bpy_extras import anim_utils
    except ImportError:
        return None
    ad = getattr(obj, "animation_data", None)
    slot = getattr(ad, "action_slot", None) if ad is not None else None
    if slot is None:
        return None
    cb = anim_utils.action_get_channelbag_for_slot(action, slot)
    if cb is None:
        return None
    return getattr(cb, "fcurves", None)


def _frame_of(scene: Any, time: float, fps: float, time_mode: str) -> float:
    """payload 时间（秒）→ Blender 帧号。

    'frame'（默认）：相对播放范围起点偏移（frame_start + time*fps）；
    'normalized'：time*fps（无偏移）。
    """
    if time_mode == 'normalized':
        return time * fps
    return (getattr(scene, "frame_start", 1) or 1) + time * fps


def _write_bone_channels(scene: Any, empty: Any, action: Any,
                         channels: Dict[str, Any], scale: float,
                         fps: float, time_mode: str) -> None:
    """把一个 payload animation 的 bone 通道写入 Empty 的 action。

    fcurve 值 = rest（Empty 静态变换）+ 映射(delta)：
    - rotation: rest_rot + (-rad(v0), rad(v2), rad(v1))
    - position: rest_loc + [-v0, v2, v1] / scale
    - scale:    rest_scale × (v0, v2, v1)
    """
    ad = getattr(empty, "animation_data", None)
    if ad is None:
        ad = empty.animation_data_create()
    ad.action = action

    # 清空该对象在此 action 中的旧 fcurves（更新场景；新 slot 无 fcurves 则跳过）
    fcs = _fcurves_for(action, empty)
    if fcs is not None:
        for fc in list(fcs):
            fcs.remove(fc)

    rest_rot = tuple(empty.get("blockblend_rest_rot", empty.rotation_euler))
    rest_loc = tuple(empty.get("blockblend_rest_loc", empty.location))
    rest_scl = tuple(empty.scale)

    for channel, path, rest in (
            ("rotation", "rotation_euler", rest_rot),
            ("position", "location", rest_loc),
            ("scale", "scale", rest_scl)):
        keys = (channels.get(channel) or []) if isinstance(channels, dict) else []
        if not keys:
            continue
        interp_by_frame: Dict[float, str] = {}
        for k in keys:
            frame = _frame_of(scene, float(k["time"]), fps, time_mode)
            v = k["value"]
            if channel == "rotation":
                delta = coord.rotation_to_blender_euler(v)
                val = tuple(rest[i] + delta[i] for i in range(3))
                empty.rotation_euler = val
                empty.keyframe_insert(data_path=path, frame=frame)
            elif channel == "position":
                delta = coord.to_bl_vec(v, scale)
                val = tuple(rest[i] + delta[i] for i in range(3))
                empty.location = val
                empty.keyframe_insert(data_path=path, frame=frame)
            else:  # scale：乘性 delta
                val = (rest[0] * v[0], rest[1] * v[2], rest[2] * v[1])
                empty.scale = val
                empty.keyframe_insert(data_path=path, frame=frame)
            interp_by_frame[frame] = _BB_INTERP.get(k.get("interpolation"), "LINEAR")
        # 设置插值：该通道所有 fcurve 按帧匹配
        fcs = _fcurves_for(action, empty)
        if fcs is not None:
            for fc in fcs:
                if getattr(fc, "data_path", "") != path:
                    continue
                for kp in getattr(fc, "keyframe_points", []):
                    interp = interp_by_frame.get(kp.co[0])
                    if interp is not None:
                        kp.interpolation = interp

    # 恢复静止姿态（rest）：keyframe_insert 会把属性停在最后写入的值上，
    # 若不恢复，bone 的原始变换（rest）被最后一个 keyframe 值污染，
    # 影响后续正向推送的 rest 采样与用户对静止姿态的观察。
    empty.rotation_euler = rest_rot
    empty.location = rest_loc
    empty.scale = rest_scl


def _get_action_id(action: Any):
    """读 action 的 blockblend_id 自定义属性。

    真实 bpy 走 item 语法（自定义属性）；无 item 语法（fake）回退属性读取。
    """
    try:
        return action["blockblend_id"]
    except (KeyError, TypeError, AttributeError):
        try:
            return getattr(action, "blockblend_id", None)
        except Exception:
            return None


def _set_action_id(action: Any, value: str) -> None:
    """写 action 的 blockblend_id 自定义属性。

    Blender 5.x 对 RNA 数据块禁止任意属性赋值（AttributeError），必须走 item
    语法创建自定义属性；fake 无 item 语法则回退属性赋值。
    """
    try:
        action["blockblend_id"] = value
    except TypeError:
        action.blockblend_id = value


def _unassign_action(scene: Any, action: Any) -> None:
    """把所有 animation_data.action 指向该 action 的对象解除绑定。"""
    for obj in getattr(scene, "objects", []):
        ad = getattr(obj, "animation_data", None)
        if ad is not None and getattr(ad, "action", None) is action:
            ad.action = None


def _find_or_create_action(data: Any, anim: Dict[str, Any]) -> Any:
    """按 blockblend_id 找 action，无则新建（name = payload name）。"""
    aid = anim["id"]
    for action in getattr(data, "actions", []):
        if _get_action_id(action) == aid:
            action.use_cyclic = (anim.get("loop") == "loop")
            return action
    action = data.actions.new(anim["name"])
    _set_action_id(action, aid)
    action.name = anim["name"]
    action.use_cyclic = (anim.get("loop") == "loop")
    return action


def _apply_animations(scene: Any, data: Any, animations: List[Dict[str, Any]],
                      bone_objs: Dict[str, Any], scale: float,
                      is_incremental: bool = False) -> Tuple[int, List[str]]:
    """应用 animations → actions。返回 (应用数, warnings)。

    is_incremental：增量模式不删除旧 action（删除走 payload.deleted →
    _delete_named_actions）；全量模式才差集删除（BB 增量总是带 animations
    字段，无动画变化时为空数组——若增量也删，一次几何推送就清掉全部动画）。
    """
    fps = float(getattr(getattr(scene, "render", None), "fps", 24) or 24)
    time_mode = getattr(scene, "blockblend_time_mode", "frame")
    warnings: List[str] = []

    if not is_incremental:
        new_ids = {a["id"] for a in animations}
        # 删除旧 action：blockblend_id 不在新 payload
        for action in list(getattr(data, "actions", [])):
            aid = _get_action_id(action)
            if aid and aid not in new_ids:
                _unassign_action(scene, action)
                try:
                    data.actions.remove(action)
                except (TypeError, RuntimeError) as e:
                    warnings.append(f"删除旧动画 {aid} 失败: {e}")

    applied = 0
    for anim in animations:
        aid = anim["id"]
        anim_name = anim.get("name", aid)
        action = None
        for bone_id, channels in (anim.get("bones") or {}).items():
            empty = bone_objs.get(bone_id)
            if empty is None and is_incremental:
                # 增量模式：payload 的 bones 只含变化对象，动画通道可能引用
                # 未变化的 bone（动画是全量序列化的，含全部 bone 通道）——
                # 回退场景查找（blockblend_id），否则该 bone 的动画通道被
                # 跳过、fcurve 停在旧值（2026-08-07 修）。全量模式 bones
                # 覆盖全部对象，不回退（避免命中删除竞态里的旧对象）。
                empty = _find_by_id(scene, bone_id)
            if empty is None or getattr(empty, "type", None) != 'EMPTY':
                warnings.append(f"动画 {anim_name}: bone {bone_id} 不存在，跳过")
                continue
            ad = getattr(empty, "animation_data", None)
            existing_action = getattr(ad, "action", None) if ad is not None else None
            if existing_action is not None and _get_action_id(existing_action) != aid:
                # Blender 单对象一 action：第二个同步动画对同一 bone 的通道被跳过。
                # 区分两种情况，避免「已有用户 action」误导（可能是上一个同步动画的 action）
                if _get_action_id(existing_action):
                    warnings.append(
                        f"动画 {anim_name}: bone {bone_id} 已被另一个同步动画占用"
                        f"（Blender 单对象单 action 限制），跳过通道")
                else:
                    warnings.append(f"动画 {anim_name}: bone {bone_id} 已有用户自建 action，跳过")
                continue
            if action is None:
                action = _find_or_create_action(data, anim)
            try:
                _write_bone_channels(scene, empty, action, channels,
                                     scale, fps, time_mode)
            except Exception as e:
                warnings.append(f"动画 {anim_name}: bone {bone_id} 写入失败: {e}")
                continue
        if action is not None:
            applied += 1
    return applied, warnings


def apply_snapshot(scene: Any, payload: Dict[str, Any], scale: float,
                   data: Any = None) -> Tuple[Dict[str, int], List[str]]:
    """把 Blockbench 全量快照合并进 Blender 场景（Blockbench 为权威源）。

    scale 为 Blender 偏好换算系数（BB 像素 → Blender 米 = 除 scale）。
    data 默认懒加载 bpy.data；测试注入 fake data。

    返回 (stats, warnings)：
    - stats: {"bones": 处理的 bone 数, "cubes": 处理的 cube 数,
              "animations": 应用的动画数, "deleted": 删除的对象数}
    - warnings: str 列表（跳过/失败的细节，面板展示用）
    """
    if data is None:
        import bpy
        data = bpy.data

    # 纹理位图（BB→BL，2026-08-18）：先创建 Blender images，后续 _apply_material
    # 赋给材质节点。位图缺失/旧端不带 → 0，用户手动指定。
    _apply_textures(data, payload.get("textures"))

    # 增量模式（v3）：payload.deleted 存在（含空数组）= 增量快照，只 upsert
    # payload 内的对象 + 显式删除 deleted；缺失 = 全量快照（keep_ids 差集删除）。
    deleted = payload.get("deleted")
    is_incremental = deleted is not None

    bones = list(payload.get("bones") or [])
    cubes = list(payload.get("cubes") or [])
    animations = list(payload.get("animations") or [])

    keep_ids = set()
    for b in bones:
        if b.get("id") != BB_ROOT:
            keep_ids.add(b["id"])
    for c in cubes:
        keep_ids.add(c["id"])

    stats = {"bones": 0, "cubes": 0, "animations": 0, "deleted": 0}
    warnings: List[str] = []
    bone_objs: Dict[str, Any] = {}
    cube_objs: Dict[str, Any] = {}

    # 枢轴表先备好：树遍历里创建完立刻挂父，用 payload 绝对坐标算局部。
    pivots = {BB_ROOT: (0.0, 0.0, 0.0)}
    for b in bones:
        pivots[b["id"]] = coord.to_bl_vec(b["pivot"], scale)
    for c in cubes:
        pivots[c["id"]] = coord.to_bl_vec(c["pivot"], scale)

    def _bone_ctx(bone_id: str):
        """增量：父 bone 不在本轮 payload 时从场景找回。"""
        if bone_id in bone_objs:
            return bone_objs[bone_id]
        existing = _find_by_id(scene, bone_id)
        if existing is not None and existing.type == 'EMPTY':
            anc = _ser_find_empty_ancestor(existing)
            wt = _model_position(existing, anc, scale)
            bone_objs[bone_id] = existing
            pivots[bone_id] = tuple(wt)
            return existing
        return None

    for anim in animations:
        for bone_id in (anim.get("bones") or {}):
            _bone_ctx(bone_id)

    # Godot 式场景树：先父 bone，再挂它的 cube，再递归子 bone。
    # 大纲里立刻是 root → body → leftArm → XiaoBi，而不是先一堆 Empty 再挂。
    by_id = {b["id"]: b for b in bones if b.get("id") != BB_ROOT}
    kids: Dict[str, List[Dict[str, Any]]] = {}
    for b in bones:
        if b.get("id") == BB_ROOT:
            continue
        kids.setdefault(b.get("parent") or BB_ROOT, []).append(b)
    cubes_of: Dict[str, List[Dict[str, Any]]] = {}
    for c in cubes:
        cubes_of.setdefault(c.get("bone") or BB_ROOT, []).append(c)

    visited: set = set()

    def _place_cubes(bone_id: str, parent_obj: Any, parent_abs: Tuple) -> None:
        for c in cubes_of.get(bone_id, []):
            if c["id"] in cube_objs:
                continue
            obj = _upsert_cube(scene, data, c, scale)
            cube_objs[c["id"]] = obj
            stats["cubes"] += 1
            _parent_bone(obj, parent_obj, pivots[c["id"]], parent_abs)

    def _visit_bone(b: Dict[str, Any], parent_obj: Any) -> None:
        bid = b["id"]
        if bid in visited:
            return
        visited.add(bid)
        empty = _upsert_bone(scene, data, b, scale)
        bone_objs[bid] = empty
        stats["bones"] += 1
        pid = b.get("parent") or BB_ROOT
        _parent_bone(empty, parent_obj, pivots[bid],
                     pivots.get(pid, (0.0, 0.0, 0.0)))
        _place_cubes(bid, empty, pivots[bid])
        for ch in kids.get(bid, []):
            _visit_bone(ch, empty)

    for b in bones:
        if b.get("id") == BB_ROOT:
            continue
        pid = b.get("parent") or BB_ROOT
        if pid == BB_ROOT or pid not in by_id:
            parent = (_bone_ctx(pid)
                      if pid and pid != BB_ROOT else None)
            _visit_bone(b, parent)
    for b in _topo_order(bones):
        if b["id"] not in visited:
            pid = b.get("parent") or BB_ROOT
            parent = (_bone_ctx(pid)
                      if pid and pid != BB_ROOT else None)
            _visit_bone(b, parent)

    _place_cubes(BB_ROOT, None, (0.0, 0.0, 0.0))
    for c in cubes:
        if c["id"] in cube_objs:
            continue
        bid = c.get("bone") or BB_ROOT
        parent = (_bone_ctx(bid) if bid != BB_ROOT else None)
        obj = _upsert_cube(scene, data, c, scale)
        cube_objs[c["id"]] = obj
        stats["cubes"] += 1
        _parent_bone(obj, parent, pivots[c["id"]],
                     pivots.get(bid, (0.0, 0.0, 0.0)))

    _refresh_matrices()
    for o in list(bone_objs.values()) + list(cube_objs.values()):
        if o is not None:
            _reset_parent_inverse(o)


    # 导入不得把 cube 枢轴挪到盒心：BB origin 是关节，盒体常沿 +Y 伸出，
    # 归中 = 对象 origin 朝 BL +Z 漂；回写 BB 时 from 相对新枢轴变 -Y。


    # 5. 删除：全量 = blockblend_id 非空且不在新 payload 的对象（子先于父）；
    #    增量 = 只删 deleted 显式列出的 id（不碰 payload 外的对象）
    #    调试限制模式（max_cubes>0）：跳过全量差集删除——对方只发了前 N 个
    #    cube，差集会把未同步的 cube 当 stale 误删。增量显式删除仍执行。
    if is_incremental:
        stats["deleted"] = _delete_named_objects(scene, data, set(deleted or []))
    elif debuglog.max_cubes() is None:
        stats["deleted"] = _delete_stale_objects(scene, data, keep_ids)
    else:
        debuglog.log("[BB→BL] 调试限制：跳过全量差集删除（仅更新 payload 内对象）")
        stats["deleted"] = 0

    # 增量：动画删除（全量对账时由 BB 端不再发送 + BL 端 prune 兜底，此处不处理）
    if is_incremental:
        stats["deleted"] += _delete_named_actions(scene, data, set(deleted or []))

    # 6. animations → actions
    applied, warns = _apply_animations(scene, data, animations, bone_objs,
                                       scale, is_incremental)
    stats["animations"] = applied
    warnings.extend(warns)

    # 7. 播放范围只扩不缩：保证拉取的动画可完整播放（frame 模式首帧=frame_start）
    if animations:
        import math
        fps = float(getattr(getattr(scene, "render", None), "fps", 24) or 24)
        max_len = max((float(a.get("length") or 0.0) for a in animations), default=0.0)
        if max_len > 0:
            lo = float(getattr(scene, "frame_start", 1) or 1)
            need = lo + max_len * fps
            cur = float(getattr(scene, "frame_end", 250) or 250)
            if need > cur:
                scene.frame_end = math.ceil(need)

    # 8. 所有修改后再次刷新矩阵：receiver 在 apply 返回后立即 ack_fingerprint
    #    （序列化读 matrix_world），若矩阵未反映 parenting/删除/动画 rest 的
    #    最终状态，ack 基线 ≠ watcher 后续序列化指纹 → BL 把 apply 结果当
    #    「新编辑」回声推回 BB（用户实测：同步过后 BB 被反向同步一次）。
    _refresh_matrices()

    return stats, warnings
