"""模型文件 → Bedrock geometry dict（供 mcimport.ModelLoader 解析）。

纯逻辑模块：顶层不 import bpy（离线 pytest 约束）。用户 2026-08-01 要求导入
JSON 模型功能全部替换为 mcblend 原版（`mcimport.py`），本模块只负责把用户给的
模型文件归一化成 mcblend 能直接解析的 `minecraft:geometry` 结构：

- Bedrock geometry json（.json / .geo.json）：直接透传（已是 mcblend 格式）。
- Blockbench 工程（.bbmodel）：outliner 树 + elements → geometry dict
  （group → bone，element → cube；element 的六面显式 UV [u0,v0,u1,v1]
  转成 mcblend 的 per-face {uv, uv_size} 格式）。

已知取舍（相对 mcblend 原版输入范围）：
- .bbmodel 元素的 face.rotation（UV 旋转 90/180/270）是 Blockbench 扩展，
  Bedrock 格式无此字段，转换时丢弃。
- .bbmodel 自动 UV（autouv）元素不带显式 faces，转换后交 mcblend
  `_create_default_uv` 按 Bedrock 布局展开。
- .bbmodel 的动画 / 纹理 / 材质不转换（几何导入）。
"""
import json
import os
from typing import Any, Dict, List, Optional, Tuple

_FACE_DIRS = ('north', 'east', 'south', 'west', 'up', 'down')


# ── .bbmodel → Bedrock geometry dict ─────────────────────────────


def _element_to_cube(el: Dict[str, Any]) -> Dict[str, Any]:
    """bbmodel element（from/to/uv/rotation）→ Bedrock cube dict。"""
    fr = [float(x) for x in (el.get("from") or [0.0, 0.0, 0.0])]
    to = [float(x) for x in (el.get("to") or [0.0, 0.0, 0.0])]
    origin = [min(fr[i], to[i]) for i in range(3)]
    size = [abs(to[i] - fr[i]) for i in range(3)]
    uv = {}
    for d in _FACE_DIRS:
        face = (el.get("faces") or {}).get(d)
        if face and face.get("enabled", True):
            fuv = face.get("uv")
            if isinstance(fuv, (list, tuple)) and len(fuv) >= 4:
                uv[d] = {
                    "uv": [float(fuv[0]), float(fuv[1])],
                    "uv_size": [float(fuv[2]) - float(fuv[0]),
                                float(fuv[3]) - float(fuv[1])],
                }
    return {
        "origin": origin,
        "size": size,
        "pivot": [float(x) for x in (el.get("origin") or [0.0, 0.0, 0.0])],
        "rotation": [float(x) for x in (el.get("rotation") or [0.0, 0.0, 0.0])],
        "inflate": float(el.get("inflate") or 0.0),
        "mirror": bool(el.get("mirror_uv") or False),
        "uv": uv if uv else None,
    }


def _bbmodel_to_geometry(data: Dict[str, Any]) -> Dict[str, Any]:
    """bbmodel JSON → Bedrock geometry dict（minecraft:geometry[0] 同构）。"""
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
    bones: List[Dict[str, Any]] = []

    def walk(nodes: Any, parent: Optional[str]) -> None:
        for node in nodes or []:
            if isinstance(node, str):
                # children 里的 uuid 字符串 → 挂到当前（最近压入的）bone
                el = elements.get(node)
                if el is not None:
                    if not bones:
                        bones.append({"name": "root", "parent": None,
                                      "pivot": [0, 0, 0],
                                      "rotation": [0, 0, 0], "cubes": []})
                    bones[-1]["cubes"].append(_element_to_cube(el))
                continue
            if not isinstance(node, dict):
                continue
            if node.get("type") == "cube":
                el = elements.get(node.get("uuid")) or node
                if not bones:
                    bones.append({"name": "root", "parent": None,
                                  "pivot": [0, 0, 0], "rotation": [0, 0, 0],
                                  "cubes": []})
                bones[-1]["cubes"].append(_element_to_cube(el))
                walk(node.get("children"), parent)
            else:
                # group（bbmodel 的 group 无 type 字段）
                name = str(node.get("name") or node.get("uuid") or "group")
                bones.append({
                    "name": name,
                    "parent": parent,
                    "pivot": [float(x) for x in
                              (node.get("origin") or [0.0, 0.0, 0.0])],
                    "rotation": [float(x) for x in
                                 (node.get("rotation") or [0.0, 0.0, 0.0])],
                    "cubes": [],
                })
                walk(node.get("children"), name)

    walk(data.get("outliner"), None)
    name = data.get("name") or "bbmodel"
    return {
        "description": {
            "identifier": f"geometry.{name}",
            "texture_width": tex_w,
            "texture_height": tex_h,
        },
        "bones": bones,
    }


# ── 入口 ─────────────────────────────────────────────────────────


def load_geometry_dict(path: str) -> Tuple[Optional[Dict[str, Any]], str]:
    """读模型文件 → Bedrock geometry dict（mcimport.ModelLoader 直接可吃）。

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
        return _bbmodel_to_geometry(data), ""  # .bbmodel 转换
    return None, "无法识别的模型格式（需要 Bedrock geometry json 或 .bbmodel）"
