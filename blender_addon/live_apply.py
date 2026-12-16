"""Apply Blockbench deltas to the existing mcblend model on Blender's main thread."""
from contextlib import contextmanager
import base64
import math
from pathlib import Path
from tempfile import TemporaryDirectory

from . import jsonimport, loader, serialize_mc

ROOT = serialize_mc.BB_ROOT


def project_matches(scene, payload):
    project = payload.get("project_id")
    bound = getattr(scene, "blockblend_target_project_id", "")
    if not project or not bound or project == bound:
        return True
    msg = f"Blockbench 工程不匹配（收到 {project}，当前绑定 {bound}）"
    scene.blockblend_conflict_code = "project_mismatch"
    scene.blockblend_conflict_detail = msg
    scene.blockblend_last_error = msg
    print(f"[blockblend] {msg}")
    return False


def redraw_viewports(context):
    for window in context.window_manager.windows:
        for area in getattr(window.screen, "areas", ()):
            if area.type == 'VIEW_3D':
                area.tag_redraw()


def apply_textures_inplace(bpy_data, textures):
    """Reload packed PNGs through Blender, retaining image and material references."""
    import bpy

    count = 0
    with TemporaryDirectory(prefix="blockblend-") as directory:
        for index, texture in enumerate(textures):
            name, source = texture.get("name"), texture.get("source")
            if not name or not source:
                continue
            png = base64.b64decode(source.split(",", 1)[-1], validate=True)
            if not png.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError(f"纹理 {name} 不是 PNG")
            path = Path(directory) / f"{index}.png"
            path.write_bytes(png)
            image = bpy_data.images.get(name)
            if image is None:
                from .importer import _ensure_material_nodes

                image = bpy_data.images.load(str(path))
                image.name = name
                image.pack()
                image.filepath = f"//{name}"
                material = bpy_data.materials.get(name)
                if material is not None:
                    _ensure_material_nodes(material, name)
            else:
                filepath = image.filepath
                try:
                    if image.packed_file:
                        image.unpack(method='REMOVE')
                    image.filepath = str(path)
                    image.reload()
                    image.pack()
                finally:
                    image.filepath = filepath
            image.update()
            mode = texture.get("render_sides")
            if mode in ('auto', 'front', 'double'):
                from . import cube_render
                mat = bpy_data.materials.get(name)
                if mat and mat.node_tree and mat.get(cube_render.SIDES) != mode:
                    cube_render.change_sides(bpy_data.objects, mat, mode)
                image[cube_render.SIDES] = mode
            count += 1
    if count:
        redraw_viewports(bpy.context)
    return count


def _equal(a, b):
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_equal(value, b[key]) for key, value in a.items())
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isclose(a, b, rel_tol=1e-6, abs_tol=0.0002)
    return a == b


def _same_geometry(current, incoming):
    return current is not None and all(
        key in ("visibility", "locators") or (key == "uv" and value is None)
        or _equal(current.get(key), value)
        for key, value in incoming.items())


def _bone_matrices(bones):
    from mathutils import Euler, Matrix, Vector

    frames = {}
    visiting = set()

    def build(bid):
        if bid in frames:
            return frames[bid]
        if bid in visiting:
            raise ValueError("Blockbench 骨骼层级存在循环")
        visiting.add(bid)
        bone = bones[bid]
        pivot = Vector(jsonimport._mc_vec(bone["pivot"]))
        local_rot = Euler(jsonimport._mc_rotation(bone["rotation"]), 'XZY').to_matrix().to_4x4()
        parent = bone["parent"]
        if parent in bones:
            parent_matrix, parent_pivot = build(parent)
            matrix = parent_matrix @ Matrix.Translation(pivot - parent_pivot) @ local_rot
        else:
            matrix = Matrix.Translation(pivot) @ local_rot
        frames[bid] = matrix, pivot
        visiting.remove(bid)
        return frames[bid]

    for bid in bones:
        build(bid)
    return frames


@contextmanager
def _object_context(bpy, arm, *, edit_bones=False):
    context = bpy.context
    layer = context.view_layer
    active = layer.objects.active
    active_pointer = active.as_pointer() if active else None
    mode = active.mode if active else 'OBJECT'
    selected = set(context.selected_objects)
    arm_hidden = arm.hide_get()
    try:
        if mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        if edit_bones:
            for obj in context.selected_objects:
                if obj != arm:
                    obj.select_set(False)
            arm.hide_set(False)
            arm.select_set(True)
            layer.objects.active = arm
            bpy.ops.object.mode_set(mode='EDIT')
        yield
    finally:
        if edit_bones and arm.mode == 'EDIT':
            bpy.ops.object.mode_set(mode='OBJECT')
        if edit_bones:
            arm.hide_set(arm_hidden)
        for obj in layer.objects:
            if obj.select_get() != (obj in selected):
                obj.select_set(obj in selected)
        active = next((obj for obj in layer.objects if obj.as_pointer() == active_pointer), None)
        if active is not None:
            layer.objects.active = active
            if mode != 'OBJECT' and not active.hide_get():
                bpy.ops.object.mode_set(mode=mode)
        else:
            layer.objects.active = None


def _update_bones(bpy, arm, specs, matrices, names, changed, deleted):
    with _object_context(bpy, arm, edit_bones=True):
        edit = arm.data.edit_bones
        for bid in deleted:
            edit.remove(edit[names.pop(bid)])
        # Vacate names in a single pass so two bones can exchange names. Blender
        # retargets bone parents and animation paths when each name changes.
        for bid in changed:
            old = names.get(bid)
            if old is not None and specs[bid]["name"] != old:
                eb = edit[old]
                eb.name = f"__blockblend_{bid}"
                names[bid] = eb.name
        for bid in specs:
            if bid not in changed:
                continue
            old = names.get(bid)
            eb = edit[old] if old is not None else edit.new(specs[bid]["name"])
            eb.name = specs[bid]["name"]
            eb["blockblend_id"] = bid
            names[bid] = eb.name
        for bid in changed:
            eb = edit[names[bid]]
            eb.use_connect = False
            eb.parent = edit.get(names.get(specs[bid]["parent"], ""))
            eb.head = (0, 0, 0)
            eb.tail = (0, jsonimport.BONE_TAIL_LENGTH, 0)
            eb.matrix = matrices[bid][0]


def _mesh_updates(arm, job, work, matrices, names, existing):
    for bid, entry in work:
        obj = existing.get(entry["id"])
        job._do_cube((bid, entry), obj)
        obj = job.cube_objs[-1][0]
        existing[entry["id"]] = obj
        name = names[bid]
        obj.parent = arm
        obj.parent_type = 'BONE'
        obj.parent_bone = name
        obj.matrix_parent_inverse.identity()
        local = [a - b for a, b in zip(jsonimport._mc_vec(entry["pivot"]), matrices[bid][1])]
        local[1] -= serialize_mc.bone_tail_offset(arm, name)
        obj.location = local
        obj.rotation_mode = 'XZY'
        obj.rotation_euler = jsonimport._mc_rotation(entry["rotation"])
        obj.matrix_parent_inverse.identity()


def apply_incremental_inplace(scene, bpy_data, arm, payload):
    """Apply upserts and explicit deletions, preserving the Armature and Mesh objects."""
    if not project_matches(scene, payload):
        return False

    import bpy
    from . import animlib, molang_preview, serializer

    deleted = set(payload.get("deleted") or [])
    bone_updates = {b["id"]: b for b in payload.get("bones") or [] if b["id"] != ROOT}
    updates = [*(payload.get("cubes") or []), *(payload.get("meshes") or [])]
    animations = payload.get("animations") or []
    centered = bool(arm.get("blockblend_centered_grid", True))
    if payload.get("centered_grid", centered) != centered:
        raise ValueError("Blockbench 工程坐标系已切换，请重新拉取当前工程")
    if payload.get("textures"):
        apply_textures_inplace(bpy_data, payload["textures"])

    if bone_updates or updates or deleted:
        current = serialize_mc.serialize_mc_scene(scene, arm=arm, anim_dirty=False)
        existing_bones = {b["id"]: b for b in current["bones"] if b["id"] != ROOT}
        names = {b.get("blockblend_id"): b.name for b in serialize_mc._bones_of(arm)}
        objects = {meta["id"]: obj for obj in scene.objects
                   if obj.type == 'MESH' and obj.parent == arm
                   and (meta := obj.get("blockblend_bb")) and meta.get("id")}
        current_mesh = {c["id"]: c for c in [*current["cubes"], *current.get("meshes", [])]}
        specs = {bid: b for bid, b in existing_bones.items() if bid not in deleted}
        specs.update(bone_updates)
        # Use unique temporary names in the plan. Blender allocates display names
        # separately and the protocol continues to refer to stable ids.
        converted_ids = {f"bone:{bid}": bid for bid in specs}
        converted_ids["root"] = ROOT
        changed = {bid for bid, b in bone_updates.items()
                   if not _same_geometry(existing_bones.get(bid), b)}
        removed_bones = deleted.intersection(existing_bones)
        for bid, bone in list(specs.items()):
            if bone.get("parent") in removed_bones:
                specs[bid] = dict(bone, parent=ROOT)
                changed.add(bid)
        while True:
            descendants = changed | {bid for bid, b in specs.items() if b.get("parent") in changed}
            if descendants == changed:
                break
            changed = descendants
        incoming_ids = {c["id"] for c in updates}
        updates.extend(dict(c, bone=ROOT) for cid, c in current_mesh.items()
                       if cid in objects and cid not in incoming_ids and cid not in deleted
                       and c.get("bone") in removed_bones)
        unknown = {c.get("bone") or ROOT for c in updates} - specs.keys() - {ROOT}
        if unknown:
            raise ValueError(f"Blockbench 增量引用未知骨骼 {sorted(unknown)}")
        geometry_updates = []
        for c in updates:
            old = current_mesh.get(c["id"])
            if c["id"] in objects and _same_geometry(old, c) and (c.get("bone") or ROOT) not in changed:
                continue
            # A null cube UV leaves the existing UV and face texture assignments intact.
            if old and "vertices" not in c and c.get("uv") is None:
                c = dict(c, uv=old.get("uv"))
            geometry_updates.append(c)
        if ROOT not in names and any((c.get("bone") or ROOT) == ROOT for c in geometry_updates):
            changed.add(ROOT)
        plan_payload = {
            "centered_grid": centered,
            "bones": [dict(b, name=f"bone:{bid}") for bid, b in specs.items()],
            "cubes": [c for c in geometry_updates if "vertices" not in c],
            "meshes": [c for c in geometry_updates if "vertices" in c],
        }
        geometry = loader.payload_to_geometry(plan_payload)
        plan = jsonimport._plan_import(geometry)
        converted = {}
        for bone in plan["bones"]:
            bid = converted_ids[bone["name"]]
            converted[bid] = dict(bone, name=specs.get(bid, {}).get("name", "root"),
                                  parent=converted_ids.get(bone["parent"]))
        matrices = _bone_matrices(converted)

        # Capture ownership before editing bones (a rename changes parent_bone).
        owners = {names[bid] for bid in removed_bones}
        owners.update(names[bid] for bid, bone in bone_updates.items()
                      if bid in names and 'locators' in bone)
        markers = {obj.get('blockblend_id'): obj for obj in arm.children
                   if obj.type == 'EMPTY' and obj.get('blockblend_type') == 'locator'
                   and obj.parent_bone in owners} if owners else {}
        if changed or removed_bones:
            _update_bones(bpy, arm, converted, matrices, names, changed, removed_bones)
        for owner, pivot, name, raw in plan['locators']:
            bid = converted_ids[owner]
            if 'locators' not in bone_updates.get(bid, {}):
                continue
            jsonimport.import_locator(scene, arm, names[bid], pivot, name, raw,
                                      obj=markers.pop(raw['id'], None))
        for stale in markers.values():
            bpy_data.objects.remove(stale, do_unlink=True)
        if changed or removed_bones or bone_updates:
            metadata = serialize_mc._as_dict(arm.get("blockblend_bb_bones"))
            by_id = {value.get("id"): value for value in metadata.values()}
            for bid, b in bone_updates.items():
                bones = arm.data.edit_bones if arm.mode == "EDIT" else arm.data.bones
                bones[names[bid]].hide = not b.get("visibility", True)
            arm["blockblend_bb_bones"] = {
                name: dict(by_id.get(bid) or {}, id=bid, **{
                    key: (loader._flip_rotation(converted[bid][key]) if key == "rotation"
                          else converted[bid][key])
                    for key in ("pivot", "rotation", "visibility") if bid in converted
                }) for bid, name in names.items()
            }

        work = [(converted_ids[name], entry) for name, entry in plan["cubes"]]
        if work or deleted.intersection(objects):
            with _object_context(bpy, arm):
                for cid in deleted.intersection(objects):
                    obj = objects.pop(cid)
                    mesh = obj.data
                    bpy_data.objects.remove(obj, do_unlink=True)
                    if mesh.users == 0:
                        bpy_data.meshes.remove(mesh)
                if work:
                    job = jsonimport.GeometryImport(scene, geometry)
                    _mesh_updates(arm, job, work, matrices, names, objects)
        for c in updates:
            obj = objects.get(c["id"])
            if obj is None:
                continue
            visible = c.get("visibility", True)
            obj["blockblend_bb"]["visibility"] = visible
            if obj.get("blockblend_group_hidden"):
                obj["blockblend_group_saved_eye"] = visible
            else:
                obj.hide_set(not visible)
        serialize_mc.sync_group_visibility(arm, objects.values())

    warnings = []
    if animations:
        jsonimport.import_animations_into(scene, bpy_data, arm, animations, warnings=warnings,
                                          replace_channels=True)
    removed_actions = deleted.intersection(entry["id"] for entry in animlib.entries(arm))
    for aid in removed_actions:
        animlib.remove_entry(bpy_data, arm, aid)
    if animations or removed_actions or bone_updates:
        molang_preview.sync_for_arm(scene, arm)
    if warnings:
        scene.blockblend_anim_warning = "\n".join(warnings)

    serialize_mc.clear_rest_cache()
    serialize_mc.clear_size_cache()
    serializer.clear_part_cache()
    serializer.clear_uv_cache()
    bpy.context.view_layer.update()
    return True
