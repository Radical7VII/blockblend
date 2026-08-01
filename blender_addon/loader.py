"""模型文件（.bbmodel / Bedrock geometry json）→ BlockBlend payload。

纯逻辑模块：顶层不 import bpy（离线 pytest 约束），供「导入模型 JSON」
operator 与测试使用。解析结果与 Blockbench 端 /snapshot 快照同构
（source='blockbench'，pivot 绝对、UV 六面矩形），直接喂给 importer.apply_snapshot。

支持两种格式：
- Blockbench 工程（.bbmodel）：outliner 树 + elements（uuid 字典）+ textures
- Bedrock geometry json：minecraft:geometry 的 bones/cubes（含 poly_mesh 跳过）

非目标：动画（bbmodel 的 animations 结构复杂，几何导入为主）、poly_mesh、
locator。这些节点在解析时跳过。
"""
import json
from typing import Any, Dict, List, Optional, Tuple

BB_ROOT = "bb_root"
_FACE_DIRS = ('north', 'east', 'south', 'west', 'up', 'down')


def _bb_root_payload() -> List[Dict[str, Any]]:
    return [{
        "id": BB_ROOT, "name": BB_ROOT, "parent": None,
        "pivot": [0.0, 0.0, 0.0], "rotation": [0.0, 0.0, 0.0],
    }]


def _payload(bones: List[Dict[str, Any]], cubes: List[Dict[str, Any]],
             scene_id: str) -> Dict[str, Any]:
    return {
        "protocol": "blockblend", "version": 2, "source": "blockbench",
        "scene_id": scene_id, "scale": 1.0,
        "bones": bones, "cubes": cubes, "animations": [],
    }


# ── .bbmodel（Blockbench 工程）────────────────────────────────────


def parse_bbmodel(data: Dict[str, Any]) -> Dict[str, Any]:
    """bbmodel JSON → SyncPayload（几何 + UV + 材质名，无动画）。"""
    elements: Dict[str, Any] = {
        e.get("uuid"): e for e in (data.get("elements") or [])
        if isinstance(e, dict) and e.get("uuid")
    }
    textures: Dict[str, Any] = {
        t.get("uuid"): t for t in (data.get("textures") or [])
        if isinstance(t, dict) and t.get("uuid")
    }
    bones = _bb_root_payload()
    cubes: List[Dict[str, Any]] = []

    def emit_cube(el: Dict[str, Any], bone_id: str) -> None:
        # 纹理：cube 级 texture（uuid 引用）；未指定时兜底找第一个 face.texture
        tex_ref = el.get("texture")
        if not isinstance(tex_ref, str):
            for f in (el.get("faces") or {}).values():
                if isinstance(f, dict) and isinstance(f.get("texture"), str):
                    tex_ref = f["texture"]
                    break
        tex = textures.get(tex_ref) if isinstance(tex_ref, str) else None
        uv = None
        if tex is not None:
            uv = {}
            for d in _FACE_DIRS:
                face = (el.get("faces") or {}).get(d)
                if face and face.get("enabled", True):
                    fuv = face.get("uv")
                    if isinstance(fuv, (list, tuple)) and len(fuv) >= 4:
                        uv[d] = {
                            "uv": [float(fuv[0]), float(fuv[1]),
                                   float(fuv[2]), float(fuv[3])],
                            "rotation": int(face.get("rotation") or 0),
                        }
        fr = el.get("from") or [0.0, 0.0, 0.0]
        to = el.get("to") or [0.0, 0.0, 0.0]
        cubes.append({
            "id": el.get("uuid", ""), "name": el.get("name", "cube"),
            "bone": bone_id,
            "origin": [float(fr[i]) for i in range(3)],
            "size": [float(to[i] - fr[i]) for i in range(3)],
            "pivot": [float(x) for x in (el.get("origin") or [0.0, 0.0, 0.0])],
            "rotation": [float(x) for x in (el.get("rotation") or [0.0, 0.0, 0.0])],
            "inflate": 0.0,
            "uv": uv,
            "texture": tex.get("name") if tex is not None else None,
            "texture_size": ([float(tex["width"]), float(tex["height"])]
                             if tex is not None else None),
        })

    def walk(nodes: Any, parent_id: str) -> None:
        for node in nodes or []:
            if isinstance(node, str):
                # children 里的 uuid 字符串 → cube 引用
                el = elements.get(node)
                if el is not None:
                    emit_cube(el, parent_id)
            elif isinstance(node, dict):
                if node.get("type") == "cube":
                    el = elements.get(node.get("uuid")) or node
                    emit_cube(el, parent_id)
                    walk(node.get("children"), parent_id)
                else:
                    # group（bbmodel 的 group 无 type 字段）
                    nid = node.get("uuid") or node.get("name")
                    bones.append({
                        "id": nid, "name": node.get("name", "group"),
                        "parent": parent_id if parent_id != BB_ROOT else None,
                        "pivot": [float(x) for x in (node.get("origin") or [0.0, 0.0, 0.0])],
                        "rotation": [float(x) for x in (node.get("rotation") or [0.0, 0.0, 0.0])],
                    })
                    walk(node.get("children"), nid)

    walk(data.get("outliner"), BB_ROOT)
    return _payload(bones, cubes, data.get("name") or "bbmodel")


# ── Bedrock geometry json ─────────────────────────────────────────


def parse_geometry_json(data: Dict[str, Any]) -> Dict[str, Any]:
    """minecraft:geometry JSON → SyncPayload（几何 + UV，无动画/locator/poly_mesh）。"""
    geos = data.get("minecraft:geometry") or [data]
    geo = geos[0] if isinstance(geos, list) and geos else {}
    desc = geo.get("description") or {}
    tex_w = float(desc.get("texture_width") or 16.0)
    tex_h = float(desc.get("texture_height") or 16.0)
    bones = _bb_root_payload()
    cubes: List[Dict[str, Any]] = []
    cube_seq = [0]

    def walk(bone: Dict[str, Any]) -> None:
        bid = bone.get("name") or "bone"
        bones.append({
            "id": bid, "name": bid,
            "parent": bone.get("parent"),
            "pivot": [float(x) for x in (bone.get("pivot") or [0.0, 0.0, 0.0])],
            "rotation": [float(x) for x in (bone.get("rotation") or [0.0, 0.0, 0.0])],
        })
        for c in bone.get("cubes") or []:
            if not isinstance(c, dict) or c.get("poly_mesh"):
                continue  # poly_mesh 跳过（几何导入非目标）
            origin = [float(x) for x in (c.get("origin") or [0.0, 0.0, 0.0])]
            size = [float(x) for x in (c.get("size") or [0.0, 0.0, 0.0])]
            inflate = float(c.get("inflate") or 0.0)
            # inflate 烘焙进几何（与 snapshot.ts 一致）
            origin = [origin[i] - inflate for i in range(3)]
            size = [size[i] + 2 * inflate for i in range(3)]
            pivot = [float(x) for x in (c.get("pivot") or [
                origin[i] + size[i] / 2.0 for i in range(3)])]
            uv = None
            cuv = c.get("uv")
            if isinstance(cuv, dict):
                uv = {}
                for d, f in cuv.items():
                    if isinstance(f, dict) and f.get("uv") and f.get("uv_size"):
                        u0, v0 = (float(x) for x in f["uv"])
                        w, h = (float(x) for x in f["uv_size"])
                        uv[d] = {"uv": [u0, v0, u0 + w, v0 + h], "rotation": 0}
            cube_seq[0] += 1
            cubes.append({
                "id": f"{bid}.{cube_seq[0]}", "name": c.get("name") or f"cube{cube_seq[0]}",
                "bone": bid,
                "origin": origin, "size": size, "pivot": pivot,
                "rotation": [float(x) for x in (c.get("rotation") or [0.0, 0.0, 0.0])],
                "inflate": 0.0,
                "uv": uv,
                "texture": c.get("texture"),
                "texture_size": [tex_w, tex_h] if uv is not None else None,
            })
        for child in bone.get("children") or []:
            walk(child)

    for b in geo.get("bones") or []:
        walk(b)
    return _payload(bones, cubes, desc.get("identifier") or "geometry")


# ── 入口 ──────────────────────────────────────────────────────────


def load_model_payload(path: str) -> Tuple[Optional[Dict[str, Any]], str]:
    """读模型文件 → (payload, error)。成功时 error 为空串。"""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return None, f"文件不存在: {path}"
    except json.JSONDecodeError as e:
        return None, f"JSON 解析失败: {e}"
    if not isinstance(data, dict):
        return None, "文件内容不是 JSON 对象"
    try:
        if path.lower().endswith(".bbmodel"):
            payload = parse_bbmodel(data)
        else:
            payload = parse_geometry_json(data)
    except Exception as e:
        return None, f"模型解析失败: {e}"
    if not payload.get("bones") or not payload.get("cubes"):
        return None, "模型没有可导入的节点（bones/cubes 为空）"
    return payload, ""
