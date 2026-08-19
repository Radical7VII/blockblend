"""mcblend 场景 → SyncPayload（BL→BB 推送，阶段 2：几何）。

mcblend 场景：armature 骨骼 + cube 挂 BONE parent（keep-transform + 不翻 X
[x,z,y]/16）。读 jsonimport 存的原始 BB 值生成 payload——armature 的
correction（BONE 锚点 head−tail）+ Blender 重解算使矩阵反推不精确，mcblend
同：导入时存 mcpivot、导出读值。id 按对象名稳定生成（sha1 前缀 b:/c:）。

动画暂空（阶段 3 迁移 pose bone）；编辑检测（矩阵/顶点 vs 存值）后续。
"""
import hashlib
from typing import Any, Dict, List, Optional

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


def serialize_mc_scene(scene: Any, scale: float = 16.0) -> Dict[str, Any]:
    """mcblend 场景 → SyncPayload（读 jsonimport 存的 blockblend_bb 值）。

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

    bones: List[Dict[str, Any]] = [{
        "id": BB_ROOT, "name": BB_ROOT, "parent": None,
        "pivot": [0.0, 0.0, 0.0], "rotation": [0.0, 0.0, 0.0],
    }]
    for b in arm.data.bones:
        sv = _as_dict(stored_bones.get(b.name))
        if not sv:
            continue  # 用户自建骨骼（无存值）不参与同步
        bones.append({
            "id": _stable_id(b.name, "b"),
            "name": b.name,
            "parent": b.parent.name if b.parent else BB_ROOT,
            "pivot": [float(x) for x in sv.get("pivot") or [0.0, 0.0, 0.0]],
            "rotation": [float(x) for x in sv.get("rotation") or [0.0, 0.0, 0.0]],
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
        uv: Optional[Dict[str, Any]] = None
        raw_uv = sv.get("uv")
        if isinstance(raw_uv, dict) and raw_uv:
            uv = {}
            for side, rect in raw_uv.items():
                uv[side] = {"uv": [float(x) for x in rect], "rotation": 0}
        cubes.append({
            "id": _stable_id(o.name, "c"),
            "name": o.name,
            "bone": o.parent_bone or BB_ROOT,
            "origin": [float(x) for x in sv.get("origin") or [0.0, 0.0, 0.0]],
            "size": [float(x) for x in sv.get("size") or [0.0, 0.0, 0.0]],
            "pivot": [float(x) for x in sv.get("pivot") or [0.0, 0.0, 0.0]],
            "rotation": [float(x) for x in sv.get("rotation") or [0.0, 0.0, 0.0]],
            "inflate": float(sv.get("inflate") or 0.0),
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
