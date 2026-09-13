"""Run with Blender -b --factory-startup --python-exit-code 1 --python this_file."""
import sys
import json
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bpy

from blender_addon.jsonimport import GeometryImport
from blender_addon.loader import payload_to_geometry, payload_to_bedrock_geometry
from blender_addon.serialize_mc import serialize_mc_scene


def near(a, b):
    assert all(abs(float(x) - float(y)) < 0.002 for x, y in zip(a, b)), (a, b)


bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
payload = {
    "protocol": "blockblend", "version": 4, "source": "blockbench",
    "scene_id": "poly-headless", "scale": 16,
    "bones": [{"id": "bb_root", "name": "bb_root", "parent": None,
               "pivot": [0, 0, 0], "rotation": [0, 0, 0]},
              {"id": "b", "name": "Head", "parent": "bb_root",
               "pivot": [2, 8, 4], "rotation": [10, 20, 0]}],
    "cubes": [], "animations": [],
    "meshes": [{"id": "m", "name": "Triangle", "bone": "b",
                "pivot": [3, 9, 5], "rotation": [15, 5, 0],
                "texture_size": [64, 32],
                "vertices": {"a": [0, 0, 0], "b": [2, 0, 0],
                             "c": [2, 2, 0], "d": [0, 2, 0]},
                "faces": {
                    "f0": {"vertices": ["a", "b", "c"],
                           "uv": {"a": [0, 0], "b": [16, 0], "c": [16, 16]},
                           "texture": None},
                    "f1": {"vertices": ["a", "c", "d"],
                           "uv": {"a": [32, 0], "c": [16, 16], "d": [32, 16]},
                           "texture": None}}}],
}
job = GeometryImport(scene, payload_to_geometry(payload))
while not job.done:
    job.step(3)
obj = next(o for o in scene.objects if o.get("blockblend_bb", {}).get("id") == "m")
assert len(obj.data.polygons) == 2
assert obj.data.uv_layers.active is not None
near(obj.data.uv_layers.active.data[0].uv, [0, 1])
near(obj.data.uv_layers.active.data[3].uv, [0.5, 1])
out = serialize_mc_scene(scene)
assert out["version"] == 4 and out["cubes"] == []
mesh = out["meshes"][0]
near(mesh["pivot"], [3, 9, 5])
near(mesh["rotation"], [15, 5, 0])
near(mesh["vertices"]["b"], [2, 0, 0])
near(mesh["faces"]["f1"]["uv"]["a"], [32, 0])
# Blender UV 编辑器的 loop 值必须成为同步输出，而非导入时的存值。
obj.data.uv_layers.active.data[3].uv = [0.75, 0.25]
mesh = serialize_mc_scene(scene)["meshes"][0]
near(mesh["faces"]["f1"]["uv"]["a"], [48, 24])
exported = payload_to_bedrock_geometry(serialize_mc_scene(scene))
bone_geo = next(b for b in exported["minecraft:geometry"][0]["bones"]
                if b["name"] == "Head")
assert bone_geo["poly_mesh"]["normalized_uvs"] is True
assert len(bone_geo["poly_mesh"]["polys"]) == 2
assert [0.75, 0.25] in bone_geo["poly_mesh"]["uvs"]
print("poly mesh import/edit/UV roundtrip OK")

from blender_addon.ui import BlockBlendExportGeometryOperator
bpy.utils.register_class(BlockBlendExportGeometryOperator)
with tempfile.TemporaryDirectory(prefix="blockblend-poly-") as temp:
    target = Path(temp) / "edited.geo.json"
    result = bpy.ops.blockblend.export_geometry(filepath=str(target))
    assert result == {'FINISHED'}
    written = json.loads(target.read_text(encoding="utf-8"))
    written_poly = next(b["poly_mesh"] for b in
                        written["minecraft:geometry"][0]["bones"]
                        if b["name"] == "Head")
    assert [0.75, 0.25] in written_poly["uvs"]
bpy.utils.unregister_class(BlockBlendExportGeometryOperator)

# A direct exported Bedrock file must remain stable when Blender imports it back.
bpy.ops.object.select_all(action='SELECT')
bpy.ops.object.delete(use_global=False)
job = GeometryImport(scene, exported)
while not job.done:
    job.step(3)
again = payload_to_bedrock_geometry(serialize_mc_scene(scene))
original_poly = bone_geo["poly_mesh"]
round_poly = next(b["poly_mesh"] for b in again["minecraft:geometry"][0]["bones"]
                  if b["name"] == "Head")
for got, want in zip(round_poly["positions"], original_poly["positions"]):
    near(got, want)
assert round_poly["uvs"] == original_poly["uvs"]
print("Bedrock file reimport/export stable")

# Direct MesHY .geo.json path: normalized UV and padded triangle polygon.
bpy.ops.object.select_all(action='SELECT')
bpy.ops.object.delete(use_global=False)
geo = {"minecraft:geometry": [{
    "description": {"identifier": "geometry.meshtest",
                    "texture_width": 64, "texture_height": 32},
    "bones": [{"name": "Head", "pivot": [0, 0, 0],
               "poly_mesh": {"normalized_uvs": True,
                             "positions": [[-1, 0, 0], [-3, 0, 0], [-1, 2, 0]],
                             "uvs": [[0, 1], [0.5, 1], [0, 0.5]],
                             "polys": [[[0, 0, 0], [1, 0, 1],
                                        [2, 0, 2], [0, 0, 0]]]}}]}]}
job = GeometryImport(scene, geo)
while not job.done:
    job.step(3)
obj = next(o for o in scene.objects if o.type == 'MESH')
assert len(obj.data.vertices) == 3 and len(obj.data.polygons) == 1
near(obj.data.uv_layers.active.data[1].uv, [0.5, 1.0])
print("MesHY Bedrock poly_mesh import OK")
