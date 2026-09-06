"""真实 Blender headless：BB→BL 受控导入动画到既有 armature 动作库(2026-09-06)。

jsonimport.import_animations_into：payload 动画 → 带 blockblend_id 的 action
（loop/长度/帧范围 + pose bone fcurve，slot 写入），不重建几何、不删本地
动作库，结束恢复导入前的当前编辑动画。
运行：Blender --background --factory-startup --python tests/headless_anim_import_rt.py
"""
import sys
import os

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "blender_addon"))
sys.path.insert(0, REPO)
import bpy  # noqa: E402

for m in list(sys.modules):
    if m == "blender_addon" or m.startswith("blender_addon."):
        del sys.modules[m]
bpy.ops.wm.read_factory_settings(use_empty=True)

from blender_addon import animlib, jsonimport  # noqa: E402

scene = bpy.context.scene
bpy.ops.object.armature_add(location=(0, 0, 0))
arm = next(o for o in scene.objects if o.type == 'ARMATURE')
arm.name = "Rig"
bpy.context.view_layer.objects.active = arm
bpy.ops.object.mode_set(mode='EDIT')
eb = arm.data.edit_bones.new("Arm")
eb.head = (0, 0, 0)
eb.tail = (0, 1, 0)
bpy.ops.object.mode_set(mode='OBJECT')
arm["blockblend_bb_bones"] = {"Arm": {"id": "b1", "pivot": [0, 8, 0],
                                     "rotation": [0, 0, 0]}}
if arm.animation_data is None:
    arm.animation_data_create()
# 预置一个本地当前动画（导入结束应被恢复为当前）
cur = animlib.create_managed_action(bpy.data, "Local")
arm.animation_data.action = cur

payload_anims = [{
    "id": "bb_walk", "name": "Walk", "loop": "hold", "length": 1.0,
    "anim_time_update": "query.anim_time * 2",
    "blend_weight": "0.5",
    "bones": {"b1": {
        "rotation": [
            {"time": 0.0, "value": [0, 10, 0], "interpolation": "linear"},
            {"time": 0.5,
             "expr": {"x": "query.anim_time", "y": "0", "z": "0"},
             "interpolation": "linear"},
            {"time": 0.75, "value": [0, 20, 0], "post": [0, 30, 0],
             "interpolation": "step"},
        ],
        "position": [],
        "scale": [{"time": 0.25, "value": [1, 1, 1],
                   "interpolation": "linear"}]}},
}]
warn = []
n = jsonimport.import_animations_into(scene, bpy.data, arm, payload_anims,
                                      warnings=warn)
assert n == 1 and warn == [], (n, warn)
a = next((x for x in bpy.data.actions
          if x.get("blockblend_id") == "bb_walk"), None)
assert a is not None, "未建 action"
assert a["blockblend_loop"] == "hold", a["blockblend_loop"]
assert a.get("blockblend_frame_end") == 25, a.get("blockblend_frame_end")
assert arm.animation_data.action is cur, "原当前编辑动画未恢复"
# keyframe 在 action slot 里（临时挂上才读得到）
from blender_addon.jsonimport import _anim_fcurves_for  # noqa: E402
arm.animation_data.action = a
paths = [str(getattr(fc, 'data_path', ''))
         for fc in (_anim_fcurves_for(a, arm) or [])]
has = any('pose.bones["Arm"]' in p and 'rotation_euler' in p for p in paths)
arm.animation_data.action = cur
assert has, f"无 Arm rotation fcurve: {paths}"
# S2/S3：2dp post 与 molang expr 落 action sidecar（blockblend_kf）
import json  # noqa: E402
kf_raw = a.get("blockblend_kf")
assert kf_raw, "无 keyframe sidecar"
sc = json.loads(kf_raw)
assert sc["post"]["Arm"]["rotation"]["0.75"] == {
    "pre": [0.0, 20.0, 0.0], "post": [0.0, 30.0, 0.0]}, sc
assert sc["expr"]["Arm"]["rotation"]["0.5"]["x"] == "query.anim_time", sc
# 动画级 Molang 字段随注册表 entry
from blender_addon import animlib  # noqa: E402
e = animlib.entry_for_id(arm, "bb_walk")
assert e is not None and e["anim_time_update"] == "query.anim_time * 2", e

# round-trip：serialize_mc 回读原样（hold/字段/expr/post/数值帧）
from blender_addon.serialize_mc import serialize_mc_scene  # noqa: E402
pl, _ = serialize_mc_scene(scene, 16.0, anim_dirty=True,
                           return_ignored=True)
anims = pl.get("animations") or []
walk = next((x for x in anims if x.get("id") == "bb_walk"), None)
assert walk is not None, [x.get("id") for x in anims]
assert walk["loop"] == "hold", walk["loop"]
assert walk["anim_time_update"] == "query.anim_time * 2"
assert walk["blend_weight"] == "0.5"
rot = walk["bones"]["b1"]["rotation"]
by_time = {round(k["time"], 4): k for k in rot}
assert abs(by_time[0.0]["value"][1] - 10.0) < 0.5, by_time
assert by_time[0.5]["expr"]["x"] == "query.anim_time", by_time
t75 = by_time[0.75]
assert abs(t75["value"][1] - 20.0) < 0.5 and t75["post"][1] == 30.0, t75

print("=== ANIM IMPORT (BB->BL) ASSERTIONS PASSED ===")
