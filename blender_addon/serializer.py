"""场景 → BlockBlend 协议 payload。

依赖 mathutils（仅用于 Matrix 操作），但所有坐标转换委托给 coord.py。
测试通过 fake 对象注入，无需真实 bpy。
"""
from typing import Any, Dict, List, Sequence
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


def _round3(v: Sequence[float]) -> List[float]:
    """逐分量取整到整数像素（四舍五入）。"""
    return [round(x) for x in v]


def serialize_scene(scene: Any, scale: float = 16.0, round_pixels: bool = False) -> Dict[str, Any]:
    """序列化一个 Blender 场景为 BlockBlend payload。

    scale 为 Blender 米 → Blockbench 像素的换算系数，默认 16（1m=16px=1 格）。
    所有坐标（pivot、size、origin）在序列化时统一乘入 scale，接收端无需再乘。

    round_pixels=True 时 pivot/size 取整到整数像素（便于像素对齐）；origin 由
    取整后的 pivot/size 推导，可能保留半格偏移（Bedrock 正常情况）。rotation
    不取整——角度取整会引入累计漂移，像素对齐只针对位置/尺寸。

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
        t, e, _ = _local_matrix_parts(obj, parent_empty)
        pivot = coord.pivot_from_translation(t, scale)
        rot = coord.rotation_from_xzy_euler(e)
        parent_id = _obj_id(parent_empty) if parent_empty is not None else BB_ROOT
        if round_pixels:
            pivot = _round3(pivot)
        bones.append({
            "id": _obj_id(obj), "name": obj.name,
            "parent": parent_id, "pivot": pivot, "rotation": rot,
        })

    # 第二遍：收集 mesh → cube
    for obj in objects:
        if not _is_mesh(obj):
            continue
        bone_empty = _find_empty_ancestor(obj)
        t, e, d = _local_matrix_parts(obj, bone_empty)
        pivot = coord.pivot_from_translation(t, scale)
        rot = coord.rotation_from_xzy_euler(e)
        size = coord.cube_size_from_dims(d, scale)
        if round_pixels:
            pivot = _round3(pivot)
            size = _round3(size)
        origin = coord.cube_origin_from_pivot_size(pivot, size)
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
