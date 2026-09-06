"""真实 Blender headless：动画展示顺序与 BB 一致(2026-09-06)。

BL 面板动作库顺序应同 BB 动画列表：导入时按 payload 顺序写 blockblend_order，
BL 新建追加到末尾(同 BB 追加)。
运行：Blender --background --factory-startup --python tests/headless_anim_order_rt.py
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


from blender_addon.loader import payload_to_geometry
from blender_addon.jsonimport import GeometryImport
from blender_addon import animlib
scene=bpy.context.scene
def anim(aid,name): return {"id":aid,"name":name,"loop":"once","length":1.0,
 "bones":{"b1":{"rotation":[{"time":0.0,"value":[0,10,0],"interpolation":"linear"}],"position":[],"scale":[]}}}
pl={"protocol":"blockblend","version":3,"scene_id":"m",
 "bones":[{"id":"b1","name":"Arm","parent":None,"pivot":[0,8,0],"rotation":[0,0,0]}],"cubes":[],
 "animations":[anim("a2","Run"),anim("a1","Walk")]}  # BB 顺序: Run 在前
r=GeometryImport(scene, payload_to_geometry(pl), with_armature=True, animations=pl["animations"])
while not r.done: r.step(1<<30)
got=[(a.name, animlib.order_of(a)) for a in animlib.managed_actions(bpy.data.actions)]
print("order:", got)
assert got[0][0]=="Run" and got[1][0]=="Walk", got
# BL 新建追加末尾
animlib.create_managed_action(bpy.data,"New", order=2)
got2=[a.name for a in animlib.managed_actions(bpy.data.actions)]
assert got2==["Run","Walk","New"], got2
print("=== ANIM ORDER ASSERTIONS PASSED ===")
