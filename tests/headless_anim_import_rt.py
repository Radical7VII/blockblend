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
    "bones": {"b1": {
        "rotation": [{"time": 0.0, "value": [0, 10, 0],
                      "interpolation": "linear"}],
        "position": [], "scale": []}},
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

print("=== ANIM IMPORT (BB->BL) ASSERTIONS PASSED ===")
