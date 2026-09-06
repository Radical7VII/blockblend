"""真实 Blender headless：全量(重)导入不得删 BL 新建的动画轨道(2026-09-06)。

用户实测：建了 1-6 轨，在 5 时从 BB(重)导入 → 1-4(BL 建)在 BB 里全被删。
根因：全量导入收尾 _anim_cleanup 把 blockblend_id 不在 payload 的 action 全
删，没区分 BL 新建(origin=blender)还是 BB 导入(origin=bb)。本回归断言：
BL 新建轨道保留；origin=bb 且 BB 已没有的过期动画删除；新 BB 动画导入。
运行：Blender --background --factory-startup --python tests/headless_anim_keepbl_rt.py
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
# 1) 无动画的模型导入建 arm
p0={"protocol":"blockblend","version":3,"scene_id":"m",
  "bones":[{"id":"b1","name":"Arm","parent":None,"pivot":[0,8,0],"rotation":[0,0,0]}],"cubes":[],"animations":[]}
def imp(pl):
    r=GeometryImport(scene, payload_to_geometry(pl), with_armature=True, animations=pl.get("animations"))
    while not r.done: r.step(1<<30)
imp(p0)
# 2) BL 建轨道(origin=blender) + 一个 bb 过期(origin=bb)
b1=animlib.create_managed_action(bpy.data,"BLTrack")
stale=bpy.data.actions.new("Stale"); animlib.init_managed_action(stale,"Stale","x_stale",origin="bb")
print("before:", sorted(x.name for x in bpy.data.actions if x.get("blockblend_id")))
# 3) 重导入带 a1 动画
p1={"protocol":"blockblend","version":3,"scene_id":"m",
  "bones":[{"id":"b1","name":"Arm","parent":None,"pivot":[0,8,0],"rotation":[0,0,0]}],"cubes":[],
  "animations":[{"id":"a1","name":"Walk","loop":"hold","length":1.0,
    "bones":{"b1":{"rotation":[{"time":0.0,"value":[0,10,0],"interpolation":"linear"}],"position":[],"scale":[]}}}]}
imp(p1)
names=[x.name for x in bpy.data.actions if x.get("blockblend_id")]
print("after:", sorted(names))
assert "BLTrack" in names, "BL 新建轨道被全量导入删了"
assert "Stale" not in names, "bb 过期应被删"
assert "Walk" in names, "新 BB 动画应导入"
print("=== IMPORT KEEPS BL TRACKS ASSERTIONS PASSED ===")
