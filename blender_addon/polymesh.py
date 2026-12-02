"""Bedrock poly_mesh ↔ Blockbench Mesh / Blender loop UV conversion.

No bpy import: these conversions are also exercised by offline tests. Meshy stores
polys as [position index, normal index, UV index] per corner; duplicate corners
pad triangles to four. Its UVs are optionally normalized and use bottom-left V.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Tuple


def bedrock_to_element(poly: Dict[str, Any], tex_w: float, tex_h: float,
                       name: str = "mesh") -> Dict[str, Any]:
    """Bedrock poly_mesh → Blockbench-local Mesh-shaped import record."""
    positions = poly.get("positions") or []
    uvs = poly.get("uvs") or []
    normalized = bool(poly.get("normalized_uvs", False))
    vertices = {f"v{i}": [-float(p[0]), float(p[1]), float(p[2])]
                for i, p in enumerate(positions) if len(p) == 3}
    faces: Dict[str, Any] = {}
    for fi, corners in enumerate(poly.get("polys") or []):
        order: List[str] = []
        face_uv: Dict[str, List[float]] = {}
        for corner in corners:
            if len(corner) < 3:
                continue
            vi, _, ti = corner[:3]
            key = f"v{vi}"
            if key not in vertices or key in order or not (0 <= ti < len(uvs)):
                continue  # Meshy 三角形用第一个角补齐到四个
            u, v = (float(x) for x in uvs[ti][:2])
            order.append(key)
            face_uv[key] = [u * tex_w if normalized else u,
                            tex_h - (v * tex_h if normalized else v)]
        if 3 <= len(order) <= 4:
            faces[f"f{fi}"] = {"vertices": order, "uv": face_uv,
                              "texture": None}
    return {"name": name, "pivot": [0.0, 0.0, 0.0],
            "rotation": [0.0, 0.0, 0.0], "vertices": vertices,
            "faces": faces, "visibility": True}


def _mesh_texture_size(obj: Any, stored: Dict[str, Any]) -> Tuple[float, float]:
    """Resolve poly-mesh UV space size: stored texture_size first, then material image."""
    ts = stored.get("texture_size")
    if isinstance(ts, (list, tuple)) and len(ts) >= 2:
        try:
            w, h = float(ts[0]), float(ts[1])
            if w > 0 and h > 0:
                return w, h
        except (TypeError, ValueError):
            pass
    data = getattr(obj, "data", None)
    for mat in getattr(data, "materials", None) or ():
        tree = getattr(mat, "node_tree", None)
        for node in getattr(tree, "nodes", None) or ():
            size = getattr(getattr(node, "image", None), "size", None)
            if size is not None:
                try:
                    w, h = float(size[0]), float(size[1])
                    if w > 0 and h > 0:
                        return w, h
                except (TypeError, ValueError, IndexError):
                    continue
    return 16.0, 16.0


def blender_to_element(obj: Any, stored: Dict[str, Any], pivot: List[float],
                       rotation: List[float], bone_id: str,
                       scale_override: Any = None) -> Dict[str, Any]:
    """Read the current Blender geometry and per-loop UV (not imported sidecar)."""
    data = obj.data
    old_vkeys = list(stored.get("vertex_keys") or [])
    old_fkeys = list(stored.get("face_keys") or [])
    old_textures = list(stored.get("face_textures") or [])
    vkeys = old_vkeys if len(old_vkeys) == len(data.vertices) else [
        f"v{i}" for i in range(len(data.vertices))]
    scl_src = scale_override if scale_override is not None else obj.scale
    sx, sy, sz = (float(v) for v in scl_src)
    det_neg = (sx * sy * sz) < 0.0
    vertices = {
        vkeys[i]: [-float(v.co[0]) * sx * 16.0,
                   float(v.co[2]) * sz * 16.0,
                   float(v.co[1]) * sy * 16.0]
        for i, v in enumerate(data.vertices)
    }
    layer = getattr(getattr(data, "uv_layers", None), "active", None)
    width, height = _mesh_texture_size(obj, stored)
    materials = list(getattr(data, "materials", None) or ())
    topo_same = len(old_fkeys) == len(data.polygons)
    faces = {}
    for fi, poly in enumerate(data.polygons):
        ids = list(poly.vertices)
        loops = list(poly.loop_indices)
        # Negative determinant scale mirrors coordinates; reverse winding to keep outward normals.
        if det_neg:
            ids = list(reversed(ids))
            loops = list(reversed(loops))
        # Bedrock polys 是三/四边；ngon 按扇形三角剖分，保留每角 UV。
        parts = [(ids, loops)] if len(ids) <= 4 else [
            ([ids[0], ids[j], ids[j + 1]],
             [loops[0], loops[j], loops[j + 1]])
            for j in range(1, len(ids) - 1)]
        face_tex = None
        if len(materials) > 1:
            try:
                mat = materials[poly.material_index]
                mname = getattr(mat, "name", None)
                if mname:
                    face_tex = str(mname)
            except (IndexError, AttributeError, TypeError):
                pass
        if face_tex is None and topo_same and fi < len(old_textures):
            raw_t = old_textures[fi]
            face_tex = str(raw_t) if raw_t else None
        elif face_tex is None and len(materials) == 1:
            raw_t = old_textures[fi] if (topo_same and fi < len(old_textures)) else None
            if raw_t:
                face_tex = str(raw_t)
            else:
                mname = getattr(materials[0], "name", None)
                face_tex = str(mname) if (mname and not old_textures) else None
        for pi, (part_ids, part_loops) in enumerate(parts):
            if len(part_ids) < 3:
                continue
            key = (old_fkeys[fi] if topo_same and fi < len(old_fkeys) and pi == 0
                   else f"f{fi}_{pi}")
            uv = {}
            for vi, li in zip(part_ids, part_loops):
                coord = layer.data[li].uv if layer is not None else (0.0, 1.0)
                uv[vkeys[vi]] = [float(coord[0]) * width,
                                 (1.0 - float(coord[1])) * height]
            faces[key] = {
                "vertices": [vkeys[i] for i in part_ids], "uv": uv,
                "texture": face_tex,
            }
    vkey_set = set(vkeys)
    raw_seams = stored.get("seams") or {}
    seams = {
        k: v for k, v in raw_seams.items()
        if isinstance(k, str) and (
            "_" not in k or all(part in vkey_set for part in k.split("_", 1))
        )
    }
    return {"id": stored.get("id"), "name": obj.name, "bone": bone_id,
            "pivot": pivot, "rotation": rotation, "vertices": vertices,
            "faces": faces, "texture_size": [width, height],
            "seams": seams,
            "shading": stored.get("shading") or "flat",
            "visibility": not (obj.hide_get() if hasattr(obj, "hide_get") else False)}


def _rotate(local: List[float], degrees: List[float]) -> List[float]:
    """MesHY rotatePoint order: X, Y, Z; element origin is added afterwards."""
    x, y, z = local
    rx, ry, rz = (math.radians(float(v)) for v in degrees)
    y, z = y*math.cos(rx) - z*math.sin(rx), y*math.sin(rx) + z*math.cos(rx)
    x, z = x*math.cos(ry) + z*math.sin(ry), -x*math.sin(ry) + z*math.cos(ry)
    x, y = x*math.cos(rz) - y*math.sin(rz), x*math.sin(rz) + y*math.cos(rz)
    return [x, y, z]


def elements_to_bedrock(meshes: List[Dict[str, Any]], width: float,
                        height: float) -> Dict[str, Any]:
    """Combine meshes of one bone into Bedrock poly_mesh (MesHY's layout).

    Geometry positions are bone/model-space (not local to Mesh origin), X mirrored.
    UVs are normalized with bottom-left V, and polys are padded to four corners.
    """
    result: Dict[str, Any] = {"normalized_uvs": True, "positions": [],
                              "normals": [], "uvs": [], "polys": []}
    uv_ids: Dict[tuple, int] = {}
    normal_ids: Dict[tuple, int] = {}
    for mesh in meshes:
        positions = result["positions"]
        keys = list(mesh.get("vertices") or {})
        start = len(positions)
        pivot = mesh.get("pivot") or [0.0, 0.0, 0.0]
        for key in keys:
            xyz = _rotate(mesh["vertices"][key], mesh.get("rotation") or [0, 0, 0])
            positions.append([-(xyz[0] + pivot[0]), xyz[1] + pivot[1],
                              xyz[2] + pivot[2]])
        v_ids = {key: start + i for i, key in enumerate(keys)}
        for face in (mesh.get("faces") or {}).values():
            corners = face.get("vertices") or []
            if len(corners) not in (3, 4) or any(k not in v_ids for k in corners):
                continue
            a, b, c = (positions[v_ids[k]] for k in corners[:3])
            ab = [b[i] - a[i] for i in range(3)]
            ac = [c[i] - a[i] for i in range(3)]
            normal = (ab[1]*ac[2]-ab[2]*ac[1],
                      ab[2]*ac[0]-ab[0]*ac[2],
                      ab[0]*ac[1]-ab[1]*ac[0])
            length = math.sqrt(sum(v*v for v in normal))
            normal = tuple(v/length for v in normal) if length else (0.0, 1.0, 0.0)
            if normal not in normal_ids:
                normal_ids[normal] = len(result["normals"])
                result["normals"].append(list(normal))
            n_id = normal_ids[normal]
            poly = []
            for key in corners:
                u, v = (face.get("uv") or {}).get(key, [0.0, 0.0])
                uv = (float(u)/width, 1.0-float(v)/height)
                if uv not in uv_ids:
                    uv_ids[uv] = len(result["uvs"])
                    result["uvs"].append(list(uv))
                poly.append([v_ids[key], n_id, uv_ids[uv]])
            if len(poly) == 3:
                poly.append(list(poly[0]))
            result["polys"].append(poly)
    return result
