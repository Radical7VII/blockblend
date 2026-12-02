"""Run with Blender 5.3 -b --factory-startup --python-exit-code 1 --python this_file."""
import base64
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bpy

from blender_addon import animlib, events, jsonimport, live_apply, loader, props, watcher
from blender_addon.serialize_mc import serialize_mc_scene

bpy.ops.wm.read_factory_settings(use_empty=True)
props.register()
scene = bpy.context.scene
scene.blockblend_target_project_id = "project"
parent = {"id": "p", "name": "Parent", "parent": "bb_root",
          "pivot": [10, 3, 15], "rotation": [20, 15, -25]}
child = {"id": "b", "name": "Bone", "parent": "p",
         "pivot": [11, 7, 13], "rotation": [7, -12, 9]}
cube = {"id": "c", "name": "Cube", "bone": "b", "pivot": [13, 9, 12],
        "origin": [9, 6, 10], "size": [3, 4, 6], "rotation": [15, 10, -20],
        "uv": {"north": {"uv": [1, 2, 5, 6], "rotation": 0}},
        "texture": "paint.png", "texture_size": [16, 16]}
initial = {"project_id": "project", "centered_grid": False,
           "bones": [parent, child], "cubes": [cube]}
job = jsonimport.GeometryImport(scene, loader.payload_to_geometry(initial))
while not job.done:
    job.step(4)
arm = job.armature
obj = next(o for o in arm.children if o.get("blockblend_bb", {}).get("id") == "c")
pointers = arm.as_pointer(), obj.as_pointer(), obj.data.as_pointer()
bpy.context.view_layer.objects.active = obj
obj.select_set(True)
watcher.ack_fingerprint(force=True)


def delta(**changes):
    payload = {"project_id": "project", "bones": [], "cubes": [], "deleted": [], **changes}
    events.dispatch(scene, {"model_changed": {
        "project_id": "project", "revision": scene.blockblend_last_revision + 1,
        "payload": payload}})
    return serialize_mc_scene(scene, arm=arm)


def near(a, b):
    assert len(a) == len(b) and all(abs(x - y) < 0.002 for x, y in zip(a, b)), (a, b)


edit = dict(cube, pivot=[12, 11, 16], origin=[8, 10, 12], size=[8, 4, 2],
            uv={"north": {"uv": [2, 3, 6, 7], "rotation": 90}})
out = delta(cubes=[edit])
actual = out["cubes"][0]
for key in ("origin", "pivot", "size", "rotation"):
    near(actual[key], edit[key])
near(actual["uv"]["north"]["uv"], edit["uv"]["north"]["uv"])
assert actual["uv"]["north"]["rotation"] == 90
assert bpy.context.active_object == obj and obj.select_get()
assert (arm.as_pointer(), obj.as_pointer(), obj.data.as_pointer()) == pointers
out = delta(cubes=[dict(actual, visibility=False)])
assert obj.hide_get() and not out["cubes"][0]["visibility"]
assert (arm.as_pointer(), obj.as_pointer(), obj.data.as_pointer()) == pointers

new = dict(parent, id="new", name="New", pivot=[15, 8, 8], rotation=[-5, 9, 20])
reparented = dict(child, name="Renamed", parent="new")
top = dict(cube, id="top", name="Top", bone="bb_root")
bpy.context.view_layer.objects.active = arm
arm.select_set(True)
bpy.ops.object.mode_set(mode='POSE')
out = delta(bones=[reparented, new], cubes=[top], deleted=["p"])
assert bpy.context.object == arm and arm.mode == 'POSE'
assert arm.data.bones.get("Parent") is None
assert arm.data.bones["Renamed"].parent == arm.data.bones["New"]
assert obj.parent_bone == "Renamed"
assert {c["id"]: c["bone"] for c in out["cubes"]} == {"c": "b", "top": "bb_root"}
for axis in ("pivot", "rotation"):
    near(next(b for b in out["bones"] if b["id"] == "b")[axis], reparented[axis])
out = delta(deleted=["top"])
assert [c["id"] for c in out["cubes"]] == ["c"]

mesh = {"id": "m", "name": "Poly", "bone": "b", "pivot": edit["pivot"],
        "rotation": [3, 5, 7], "texture_size": [16, 16],
        "vertices": {"a": [0, 0, 0], "b": [2, 0, 0], "c": [0, 2, 0]},
        "faces": {"f": {"vertices": ["a", "b", "c"],
                        "uv": {"a": [0, 0], "b": [16, 0], "c": [0, 16]},
                        "texture": None}}, "shading": "flat"}
delta(meshes=[mesh])
poly = next(o for o in arm.children if o.get("blockblend_bb", {}).get("id") == "m")
poly_pointer, mesh_pointer = poly.as_pointer(), poly.data.as_pointer()
quad = dict(mesh, vertices={**mesh["vertices"], "d": [2, 2, 0]}, shading="smooth",
            faces={"f": {"vertices": ["a", "b", "d", "c"],
                         "uv": {"a": [0, 0], "b": [16, 0], "c": [0, 16], "d": [16, 16]},
                         "texture": None}})
out = delta(meshes=[quad])
assert (poly.as_pointer(), poly.data.as_pointer()) == (poly_pointer, mesh_pointer)
assert len(poly.data.vertices) == 4 and poly.data.polygons[0].use_smooth
assert out["meshes"][0]["faces"] == quad["faces"]
assert out["meshes"][0]["shading"] == "smooth"
delta(deleted=["m"])

animation = {"id": "walk", "name": "Walk", "loop": "hold", "length": 1,
             "blend_weight": "v.blend", "bones": {"b": {"rotation": [
                 {"time": 0, "value": [10, 20, 30], "interpolation": "linear"},
                 {"time": 0.5, "expr": ["v.x", "0", "0"], "interpolation": "linear"}]}}}
delta(animations=[animation])
entry = animlib.entry_for_id(arm, "walk")
action = animlib.entry_action(bpy.data, entry)
assert action.use_fake_user and entry["blend_weight"] == "v.blend"
assert animlib.kf_sidecar(action)
pointer = action.as_pointer()
delta(animations=[dict(animation, length=2, blend_weight="v.other", bones={})])
assert animlib.entry_action(bpy.data, animlib.entry_for_id(arm, "walk")).as_pointer() == pointer
assert not animlib.kf_sidecar(action)
assert animlib.entry_for_id(arm, "walk")["blend_weight"] == "v.other"
animlib.activate(scene, arm, "walk")
assert not jsonimport._anim_fcurves_for(action, arm)
delta(deleted=["walk"])
assert animlib.entry_for_id(arm, "walk") is None
assert arm.animation_data.action is None

with TemporaryDirectory() as directory:
    path = str(Path(directory) / "generated.png")

    def paint(width, color):
        source = bpy.data.images.new("generated", width, 2, alpha=True)
        source.pixels[:] = color * (width * 2)
        source.filepath_raw = path
        source.file_format = 'PNG'
        source.save()
        bpy.data.images.remove(source)
        return {"name": "paint.png", "source": base64.b64encode(Path(path).read_bytes()).decode()}

    for width, color in ((2, (1, 0, 0, 1)), (4, (0, 1, 0, 1))):
        events.dispatch(scene, {"texture_changed": {"project_id": "project",
            "revision": scene.blockblend_last_revision + 1, "textures": [paint(width, color)]}})
        image = bpy.data.images["paint.png"]
        if width == 2:
            image_pointer = image.as_pointer()
        assert image.as_pointer() == image_pointer and image.packed_file
        assert tuple(image.size) == (width, 2), tuple(image.size)
        near(image.pixels[:4], color)
        node = next(n for n in bpy.data.materials["paint.png"].node_tree.nodes if n.type == "TEX_IMAGE")
        assert node.image == image

assert watcher._last_acked_fp == watcher.payload_fingerprint(watcher._serialize(scene))
scene["blockblend_enabled"] = True
watcher._start_send = lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("echo"))
watcher._dirty = True
watcher._last_dirty_at = 0
assert watcher._timer_callback() is None
scene["blockblend_enabled"] = False
watcher.ack_fingerprint(force=True)
obj.location.x += 0.25
# Keep the unsent cube edit while remotely changing an unrelated bone.
sent_cube = watcher._sent_fps["c:c"]
out = delta(bones=[dict(new, visibility=False)])
assert watcher._sent_fps["c:c"] == sent_cube
_, actual_fps = watcher.to_incremental(out, None)
assert watcher._sent_fps["b:new"] == actual_fps["b:new"]
assert actual_fps["c:c"] != sent_cube

print("M5 live apply round-trip OK")
