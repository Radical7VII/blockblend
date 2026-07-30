"""场景 → BlockBlend 协议 payload。

依赖 mathutils（仅用于 Matrix 操作），但所有坐标转换委托给 coord.py。
测试通过 fake 对象注入，无需真实 bpy。
"""
from typing import Any, Dict, List
from . import coord

BB_ROOT = "bb_root"


def _is_empty(obj: Any) -> bool:
    return getattr(obj, "type", None) == 'EMPTY'


def _is_mesh(obj: Any) -> bool:
    return getattr(obj, "type", None) == 'MESH'


def _obj_id(obj: Any) -> str:
    """对象的稳定标识。优先自定义 blockblend_id property，回退 as_pointer()。

    Blender 的 bpy.types.Object 没有 uuid 属性。as_pointer() 在同一 Blender
    进程会话内对同一对象稳定；对象被删除重建后会变（符合预期：那就是新对象）。
    """
    bid = getattr(obj, "blockblend_id", None)
    if bid:
        return str(bid)
    return f"p{obj.as_pointer()}"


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
    """返回 (translation_tuple, euler_xyz_tuple, dimensions_tuple)。"""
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


def serialize_scene(scene: Any, scale: float = 1.0) -> Dict[str, Any]:
    """序列化一个 Blender 场景为 BlockBlend payload。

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
        t, e, _ = _matrix_parts(obj)
        pivot = coord.pivot_from_translation(t)
        rot = coord.rotation_from_xzy_euler(e)
        parent_empty = _find_empty_ancestor(obj)
        parent_id = _obj_id(parent_empty) if parent_empty is not None else BB_ROOT
        bones.append({
            "id": _obj_id(obj), "name": obj.name,
            "parent": parent_id, "pivot": pivot, "rotation": rot,
        })

    # 第二遍：收集 mesh → cube
    for obj in objects:
        if not _is_mesh(obj):
            continue
        t, e, d = _matrix_parts(obj)
        pivot = coord.pivot_from_translation(t)
        rot = coord.rotation_from_xzy_euler(e)
        size = coord.cube_size_from_dims(d, scale)
        origin = coord.cube_origin_from_pivot_size(pivot, size)
        bone_empty = _find_empty_ancestor(obj)
        bone_id = _obj_id(bone_empty) if bone_empty is not None else BB_ROOT
        cubes.append({
            "id": _obj_id(obj), "name": obj.name, "bone": bone_id,
            "origin": origin, "size": size, "pivot": pivot,
            "rotation": rot, "inflate": 0.0,
        })

    return {
        "protocol": "blockblend",
        "version": 1,
        "source": "blender",
        "scene_id": scene_name,
        "scale": float(scale),
        "bones": bones,
        "cubes": cubes,
    }
