"""模型文件 → Bedrock geometry dict（离线 JSON 导入，不依赖 Blockbench 网络）。

纯逻辑模块：顶层不 import bpy（离线 pytest 约束）。历史沿革：2026-08-01
用户要求导入 JSON 模型功能对齐 mcblend 原版，本模块先把用户给的模型文件
归一化成 `minecraft:geometry` 结构；2026-08-05 分域机制清理时删除了
mcimport.ModelLoader 导入链路，2026-08-19 恢复导入能力：loader 输出
geometry dict → `jsonimport.import_geometry`（mcblend 原版构建，不翻 X）——
与同步路径（apply_snapshot，翻 X）完全解耦。

- Bedrock geometry json（.json / .geo.json）：直接透传（已是 mcblend 格式）。
- Blockbench 工程（.bbmodel）：outliner 树 + elements → geometry dict
  （group → bone，element → cube；element 的六面显式 UV [u0,v0,u1,v1]
  转成 mcblend 的 per-face {uv, uv_size} 格式）。

已知取舍（相对 mcblend 原版输入范围）：
- .bbmodel 元素的 face.rotation（UV 旋转 90/180/270）是 Blockbench 扩展，
  Bedrock 格式无此字段，转换时丢弃。
- .bbmodel 自动 UV（autouv）元素不带显式 faces，转换后 uv=None → jsonimport
  用 Bedrock 默认 box UV 展开。
- .bbmodel 的骨骼动画、状态机和内嵌 PNG 由离线导入阶段处理。
"""
import json
import os
from typing import Any, Dict, List, Optional, Tuple

_FACE_DIRS = ('north', 'east', 'south', 'west', 'up', 'down')


def _flip_rotation(rot: Any) -> List[float]:
    """Blockbench 内部旋转 → Bedrock 约定：X、Y 反号，Z 不变。

    Blockbench 导出 bedrock 时 compileCube/compileGroup 翻转 rotation[0] 和
    rotation[1]（axis != 2）。bbmodel 存**内部**约定，jsonimport/mcblend 吃
    **bedrock**约定（_mc_rotate 直接读文件值）——转换时模拟导出翻转。
    两次调用恒等（互逆），仅 bbmodel 路径需要。
    """
    r = [float(x) for x in (rot or [0.0, 0.0, 0.0])]
    return [-r[0], -r[1], r[2]]


def _flip_origin(origin: Any, size: Any) -> List[float]:
    """内部盒角 → bedrock 约定（compileCube：origin[0] = −(from_x + size_x)）。

    Blockbench 导出 bedrock 时把 cube.origin（盒角）的 X 翻转且取 max 角：
    `-(from_x + size_x)`（= −max_x）。jsonimport/mcblend 消费 bedrock 约定。
    两次调用恒等（互逆）：bedrock → 内部也用本函数。
    """
    o = [float(x) for x in (origin or [0.0, 0.0, 0.0])]
    s = [float(x) for x in (size or [0.0, 0.0, 0.0])]
    return [-o[0] - s[0], o[1], o[2]]


def _flip_pivot(pivot: Any) -> List[float]:
    """内部 pivot → bedrock 约定（compileCube/compileGroup：pivot[0] *= −1）。

    只翻 X。两次调用恒等（互逆）：bedrock → 内部也用本函数。
    """
    p = [float(x) for x in (pivot or [0.0, 0.0, 0.0])]
    return [-p[0], p[1], p[2]]


# ── 坐标系居中（F2.6，2026-08-23）───────────────────────────────


# centered_grid=false（Java block/item）的工程坐标是角点原点 0..16，
# Blockbench 预览经 scene.position=(−8,0,−8) 居中显示；Bedrock/generic
# （centered_grid=true）天然 −8..8 对称。导入时把角点原点工程 X/Z −8
# 统一为居中约定（与 Blockbench 预览一致），并打标记让 serialize_mc 反推
# 时对称 +8（见 serialize_mc._pivot_from_bl）。只动 X/Z（Y 是垂直轴，
# 与水平居中无关；02 §7 convertTo 的 centered_grid 切换同式）。
def _center_offset(v: Any) -> List[float]:
    """角点原点（0..16）坐标 → 居中（−8..8）：X/Z −8。内部坐标域。"""
    x, y, z = (float(c) for c in (v or [0.0, 0.0, 0.0]))
    return [x - 8.0, y, z - 8.0]


# bbmodel meta.model_format → 是否居中。Blockbench 格式特征 centered_grid
# （02 §1.1）：Java block/item = false（角点原点）；其余（bedrock/generic/
# free/未知）= true。只列已知非居中格式，未知按居中（不偏移，现状）——
# 宁可保持旧行为也不猜错方向。
_CORNER_ORIGIN_FORMATS = ("java_block", "java_item")


# ── .bbmodel → Bedrock geometry dict ─────────────────────────────


def _element_to_cube(el: Dict[str, Any], centered: bool = True) -> Dict[str, Any]:
    """bbmodel element（from/to/uv/rotation）→ Bedrock cube dict。

    centered=False（Java 角点原点工程，F2.6）：origin/pivot X/Z −8 居中，
    与网络拉取（payload_to_geometry）同一约定——两条路径输出一致。
    """
    fr = [float(x) for x in (el.get("from") or [0.0, 0.0, 0.0])]
    to = [float(x) for x in (el.get("to") or [0.0, 0.0, 0.0])]
    origin = fr
    size = [to[i] - fr[i] for i in range(3)]
    pivot = el.get("origin") or [0.0, 0.0, 0.0]
    if not centered:
        origin = _center_offset(origin)
        pivot = _center_offset(pivot)
    uv = {}
    disabled = set()
    for d in _FACE_DIRS:
        face = (el.get("faces") or {}).get(d)
        if face and (face.get("texture", False) is None or face.get("enabled") is False):
            disabled.add(d)
            continue
        if face and face.get("enabled", True):
            fuv = face.get("uv")
            if isinstance(fuv, (list, tuple)) and len(fuv) >= 4:
                entry: Dict[str, Any] = {
                    "uv": [float(fuv[0]), float(fuv[1])],
                    "uv_size": [float(fuv[2]) - float(fuv[0]),
                                float(fuv[3]) - float(fuv[1])],
                }
                rot = int(face.get("rotation") or 0) % 360
                if rot:
                    entry["rotation"] = rot
                uv[d] = entry
    return {
        "name": str(el.get("name") or ""),
        "id": el.get("uuid"),
        # origin/pivot 转 bedrock 约定（X 翻号，模拟 compileCube 导出）
        "origin": _flip_origin(origin, size),
        "size": size,
        "pivot": _flip_pivot(pivot),
        "rotation": _flip_rotation(el.get("rotation")),
        "inflate": float(el.get("inflate") or 0.0),
        "mirror": bool(el.get("mirror_uv") or False),
        "uv": el.get("uv_offset", [0, 0]) if el.get("box_uv") else uv or None,
        **({"_blockblend_faces": {
            side: dict(uv=face.get('uv', [0]*4), rotation=face.get('rotation', 0),
                       enabled=side not in disabled)
            for side, face in el['faces'].items() if isinstance(face, dict)
        }} if disabled else {}),
        "_blockblend_visibility": el.get("visibility", True),
    }


def _element_to_poly(el: Dict[str, Any], centered: bool = True) -> Dict[str, Any]:
    """.bbmodel Mesh 元素保持 key/逐角 UV；交给 jsonimport 建真实网格。"""
    pivot = el.get("origin") or [0.0, 0.0, 0.0]
    if not centered:
        pivot = _center_offset(pivot)
    return {
        "name": str(el.get("name") or "mesh"), "id": el.get("uuid"),
        "pivot": _flip_pivot(pivot),
        "rotation": _flip_rotation(el.get("rotation")),
        "_blockblend_visibility": el.get("visibility", True),
        "_blockblend_mesh": {
            "vertices": el.get("vertices") or {},
            "faces": el.get("faces") or {},
            "seams": el.get("seams") or {},
            "shading": el.get("shading") or "flat",
        },
    }


def _bbmodel_to_geometry(data: Dict[str, Any]) -> Dict[str, Any]:
    """bbmodel JSON → Bedrock geometry dict（minecraft:geometry[0] 同构）。

    F2.6（2026-08-23）：meta.model_format 决定坐标系——java_block/java_item
    （centered_grid=false，角点原点 0..16）导入时 X/Z −8 居中，与网络拉取
    （payload.centered_grid）一致；其余格式（bedrock/generic/未知）不偏移。
    """
    meta = data.get("meta") or {}
    centered = meta.get("model_format") not in _CORNER_ORIGIN_FORMATS
    elements: Dict[str, Any] = {
        e.get("uuid"): e for e in (data.get("elements") or [])
        if isinstance(e, dict) and e.get("uuid")
    }
    textures: List[Any] = [
        t for t in (data.get("textures") or []) if isinstance(t, dict)]
    tex_w = 16
    tex_h = 16
    if textures:
        try:
            tex_w = int(textures[0].get("width") or 16)
            tex_h = int(textures[0].get("height") or 16)
        except (TypeError, ValueError):
            pass
    resolution = data.get("resolution") or {}
    tex_w = resolution.get("width") or tex_w
    tex_h = resolution.get("height") or tex_h
    groups = {g["uuid"]: g for g in data.get("groups", [])}
    bones = []
    root = None

    def walk(nodes, parent):
        nonlocal root
        for node in nodes or []:
            el = elements.get(node) if isinstance(node, str) else node
            if not isinstance(el, dict):
                continue
            kind = el.get("type", "cube" if isinstance(node, str) else "group")
            if kind != "group":
                el = elements.get(el.get("uuid"), el)
            if kind == "group":
                group = groups.get(el.get("uuid"), el)
                pivot = group.get("origin") or [0, 0, 0]
                bone = {
                    "name": group.get("name") or el.get("uuid") or "group",
                    "id": el.get("uuid"),
                    "parent": parent["name"] if parent else None,
                    "pivot": _flip_pivot(pivot if centered else _center_offset(pivot)),
                    "rotation": _flip_rotation(group.get("rotation")),
                    "_blockblend_visibility": group.get("visibility", True),
                    "mirror": bool(group.get("mirror_uv")), "cubes": [],
                }
                bones.append(bone)
                walk(el.get("children"), bone)
                continue
            if kind not in ("locator", "cube", "mesh"):
                continue
            if parent is None and root is None:
                root = {"name": "root", "pivot": [0]*3, "rotation": [0]*3,
                        "parent": None, "cubes": []}
                bones.append(root)
            owner = parent or root
            if kind == "locator":
                _add_locator(owner, el, centered)
            elif kind == "mesh":
                owner["cubes"].append(_element_to_poly(el, centered))
            else:
                cube = _element_to_cube(el, centered)
                for side, face in (el.get("faces") or {}).items():
                    index = face.get("texture")
                    if type(index) is int and 0 <= index < len(textures):
                        tex = textures[index].get("name")
                        cube.setdefault("texture", tex)
                        if isinstance(cube["uv"], dict) and side in cube["uv"]:
                            cube["uv"][side]["texture"] = tex
                owner["cubes"].append(cube)
            if isinstance(node, dict) and node.get("children"):
                walk(node["children"], owner)

    walk(data.get("outliner"), None)
    from . import animation_project, controllers
    name = data.get("name") or "bbmodel"
    project = {"_blockblend_variables": data.get("animation_variable_placeholders") or
               data.get("variable_placeholders", "")}
    if data.get("variable_placeholder_buttons"):
        project["_blockblend_buttons"] = data["variable_placeholder_buttons"]
    if data.get("animations"):
        project["_blockblend_clips"] = animation_project.parse_animations(data)
    if data.get("animation_controllers"):
        project["_blockblend_controllers"] = controllers.from_project(data["animation_controllers"])
    return {
        **project,
        "description": {
            "identifier": f"geometry.{name}",
            "texture_width": tex_w,
            "texture_height": tex_h,
        },
        # 私有标记：与 payload_to_geometry 同构（jsonimport → armature 记录）
        "_blockblend_centered_grid": centered,
        "_blockblend_textures": [t for t in textures if (t.get("source") or "").startswith("data:image/png")],
        "_blockblend_uv_space": "blockbench",
        "bones": bones,
    }


def _add_locator(bone, locator, centered):
    pos = locator.get("position") or locator.get("from") or [0, 0, 0]
    bone.setdefault("locators", {})[locator["name"]] = {
        "offset": _flip_pivot(pos if centered else _center_offset(pos)),
        "rotation": _flip_rotation(locator.get("rotation")),
        "id": locator.get("id") or locator.get("uuid"),
        "ignore_inherited_scale": bool(locator.get("ignore_inherited_scale")),
    }


# ── 入口 ─────────────────────────────────────────────────────────


# ── SyncPayload → Bedrock geometry dict（网络拉取统一到 mcblend 式导入）──


def payload_to_geometry(payload: Dict[str, Any]) -> Dict[str, Any]:
    """SyncPayload（BB 快照）→ minecraft:geometry dict（jsonimport 消费）。

    「同步到 Blender」拉取统一走 mcblend 式导入（armature 骨骼 + keep-transform
    + 不翻 X）——与离线 JSON 导入同一构建路径。坐标语义与 _bbmodel_to_geometry
    一致：payload 是 BB 内部模型坐标，origin/pivot/rotation 全转 bedrock 约定
    （_flip_origin/_flip_pivot 翻 X、_flip_rotation 翻 X/Y，模拟 compileCube 导出）；
    cube.mirror（BB mirror_uv）保留给 jsonimport 的 UV 镜像。动画/材质不转换
    （几何导入；UV 保留，纹理尺寸取首个 texture_size）。顶层 cube
    （bone=bb_root）兜底挂到合成根 bone。
    """
    bones = payload.get("bones") or []
    cubes = payload.get("cubes") or []
    meshes = payload.get("meshes") or []
    # F2.6（2026-08-23）：BB 工程坐标系是否居中。false = 角点原点
    #（Java block/item，0..16）→ 导入时 X/Z −8 居中统一语义。
    centered = bool(payload.get("centered_grid", True))
    id_to_name: Dict[str, str] = {}
    for b in bones:
        if b.get("id") != "bb_root":
            id_to_name[b["id"]] = str(b.get("name") or b["id"])
    # 顶层 cube 兜底根 bone（mcblend 模型 cube 总在某 bone 下）
    needs_root = any((c.get("bone") or "bb_root") == "bb_root"
                     for c in [*cubes, *meshes])
    root_name = "root"
    while root_name in id_to_name.values():
        root_name += "_"
    if needs_root:
        id_to_name["bb_root"] = root_name

    out_bones: List[Dict[str, Any]] = []
    bone_cubes: Dict[str, List[Dict[str, Any]]] = {}
    if needs_root:
        out_bones.append({"name": root_name, "id": "bb_root", "parent": None,
                          "pivot": [0.0, 0.0, 0.0], "rotation": [0.0, 0.0, 0.0]})
        bone_cubes[root_name] = []
    for b in bones:
        if b.get("id") == "bb_root":
            continue
        pid = b.get("parent")
        parent = id_to_name.get(pid) if pid and pid != "bb_root" else None
        name = id_to_name[b["id"]]
        b_pivot = b.get("pivot") or [0.0, 0.0, 0.0]
        if not centered:
            b_pivot = _center_offset(b_pivot)
        out_bones.append({
            "name": name,
            "id": b.get("id"),
            "parent": parent,
            "_blockblend_visibility": b.get("visibility", True),
            "pivot": _flip_pivot(b_pivot),
            "rotation": _flip_rotation(b.get("rotation")),
        })
        for loc in b.get("locators", []):
            _add_locator(out_bones[-1], loc, centered)
        bone_cubes[name] = []

    tex_w = tex_h = 16
    if meshes and payload.get("textures"):
        first = payload["textures"][0]
        tex_w = int(first.get("width") or 16)
        tex_h = int(first.get("height") or 16)
    for c in cubes:
        ts = c.get("texture_size")
        if ts:
            try:
                tex_w, tex_h = int(ts[0]), int(ts[1])
                break
            except (TypeError, ValueError):
                pass
    if meshes:
        ts = meshes[0].get("texture_size")
        if isinstance(ts, (list, tuple)) and len(ts) == 2:
            tex_w, tex_h = int(ts[0]), int(ts[1])

    for c in cubes:
        bone_id = c.get("bone") or "bb_root"
        bname = id_to_name.get(bone_id)
        if bname is None:
            bname = root_name if needs_root else None
        if bname is None:
            continue
        uv: Optional[Dict[str, Any]] = None
        raw_uv = c.get("uv")
        if isinstance(raw_uv, dict) and raw_uv:
            uv = {}
            for side, f in raw_uv.items():
                if not isinstance(f, dict) or f.get("enabled") is False:
                    continue
                u = f.get("uv") or [0.0, 0.0, 0.0, 0.0]
                try:
                    u0, v0, u1, v1 = (float(x) for x in u)
                except (TypeError, ValueError):
                    continue
                if u1 - u0 == 0.0 and v1 - v0 == 0.0:
                    continue  # autouv 元素：jsonimport 用默认 box UV 兜底
                entry: Dict[str, Any] = {
                    "uv": [u0, v0],
                    "uv_size": [u1 - u0, v1 - v0],
                }
                rot = int(f.get("rotation") or 0) % 360
                if rot:
                    entry["rotation"] = rot
                ftex = f.get("texture")
                if ftex:
                    entry["texture"] = ftex
                uv[side] = entry
        origin = [float(x) for x in (c.get("origin") or [0.0, 0.0, 0.0])]
        size = [float(x) for x in (c.get("size") or [0.0, 0.0, 0.0])]
        c_pivot = c.get("pivot") or [0.0, 0.0, 0.0]
        if not centered:
            origin = _center_offset(origin)
            c_pivot = _center_offset(c_pivot)
        cube_dict = {
            "name": str(c.get("name") or c.get("id") or "cube"),
            "id": c.get("id"),
            "origin": _flip_origin(origin, size),
            "size": size,
            "pivot": _flip_pivot(c_pivot),
            "rotation": _flip_rotation(c.get("rotation")),
            "inflate": float(c.get("inflate") or 0.0),
            "mirror": bool(c.get("mirror") or False),
            "uv": uv,
            "texture": c.get("texture"),
            "_blockblend_faces": raw_uv,
            "_blockblend_texture_size": c.get("texture_size"),
            "_blockblend_visibility": c.get("visibility", True),
        }
        bone_cubes.setdefault(bname, []).append(cube_dict)

    for m in meshes:
        bname = id_to_name.get(m.get("bone") or "bb_root")
        if bname is None:
            continue
        pivot = m.get("pivot") or [0.0, 0.0, 0.0]
        if not centered:
            pivot = _center_offset(pivot)
        bone_cubes.setdefault(bname, []).append({
            "name": str(m.get("name") or m.get("id") or "mesh"),
            "id": m.get("id"), "_blockblend_mesh": m,
            "pivot": _flip_pivot(pivot),
            "rotation": _flip_rotation(m.get("rotation")),
            "_blockblend_visibility": m.get("visibility", True),
            "_blockblend_texture_size": m.get("texture_size"),
        })

    for b in out_bones:
        b["cubes"] = bone_cubes.get(b["name"], [])

    return {"minecraft:geometry": [{
        "description": {
            "identifier": "geometry.blockblend",
            "texture_width": tex_w,
            "texture_height": tex_h,
        },
        # 私有标记：jsonimport 据此在 armature 记录源工程坐标系（serialize_mc
        # 反推对称 +8）。只影响同步/导入路径，mcblend 结构不解析它。
        "_blockblend_centered_grid": centered,
        "_blockblend_uv_space": "blockbench",
        "bones": out_bones,
    }]}


def payload_to_bedrock_geometry(payload: Dict[str, Any],
                                identifier: str = "geometry.blockblend") -> Dict[str, Any]:
    """Managed Blender snapshot → directly exportable MesHY-compatible geometry."""
    from .polymesh import elements_to_bedrock
    geometry = payload_to_geometry(payload)["minecraft:geometry"][0]
    desc = geometry["description"]
    desc["identifier"] = identifier
    width = float(desc["texture_width"])
    height = float(desc["texture_height"])
    by_id = {b["id"]: b for b in payload.get("bones") or []}
    by_name = {b["name"]: b for b in geometry["bones"]}
    for bone in geometry["bones"]:
        bone.pop("id", None)
        bone.pop("_blockblend_visibility", None)
        bone["cubes"] = [{k: v for k, v in c.items()
                          if not k.startswith("_blockblend_") and k != "id"}
                         for c in bone["cubes"] if "_blockblend_mesh" not in c]
    for mid, grouped in _group_meshes(payload.get("meshes") or []).items():
        source = by_id.get(mid)
        name = source["name"] if source else "root"
        target = by_name.get(name)
        if target is not None:
            target["poly_mesh"] = elements_to_bedrock(grouped, width, height)
    geometry.pop("_blockblend_centered_grid", None)
    return {"format_version": "1.12.0", "minecraft:geometry": [geometry]}


def _group_meshes(meshes: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    out: Dict[str, List[Dict[str, Any]]] = {}
    for mesh in meshes:
        out.setdefault(mesh.get("bone") or "bb_root", []).append(mesh)
    return out


def load_geometry_dict(path: str) -> Tuple[Optional[Dict[str, Any]], str]:
    """读模型文件 → Bedrock geometry dict。

    :returns: (geometry dict, error)。成功时 error 为空串。
    """
    if not os.path.isfile(path):
        return None, f"文件不存在: {path}"
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        return None, f"JSON 解析失败: {e}"
    if not isinstance(data, dict):
        return None, "模型文件顶层必须是 JSON 对象"

    if "minecraft:geometry" in data:
        return data, ""  # Bedrock geometry json 直接透传
    if "outliner" in data or "elements" in data:
        from pathlib import Path
        from .preview_assets import project_files
        assets = project_files(data, Path(path).resolve().parent)
        geometry = _bbmodel_to_geometry(data)
        if assets:
            geometry['_blockblend_effect_files'] = assets
        return geometry, ""
    return None, "无法识别的模型格式（需要 Bedrock geometry json 或 .bbmodel）"
