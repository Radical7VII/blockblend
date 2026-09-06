"""真实 Blender headless：动画整库 + 来源(origin)空动画同步回归(2026-09-06)。

BL→BB 应带出整条动作库：BB 导入的内容动画 + BL 新建的空动画(origin=
blender,含非当前)；从 BB 导入但 BL 空(origin=bb,可能纯 molang)不带出，
避免清 BB 内容。
运行：Blender --background --factory-startup --python tests/headless_anim_origin_rt.py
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
from blender_addon.serialize_mc import serialize_mc_scene
scene=bpy.context.scene; scene.frame_start=1; scene.frame_end=48
def anim(aid,name,rz):
    return {"id":aid,"name":name,"loop":"hold","length":1.0,
      "bones":{"b1":{"rotation":[{"time":0.0,"value":[0,rz,0],"interpolation":"linear"}],"position":[],"scale":[]}}}
payload={"protocol":"blockblend","version":3,"source":"blockbench","scene_id":"m",
  "bones":[{"id":"b1","name":"Arm","parent":None,"pivot":[0.0,8.0,0.0],"rotation":[0.0,0.0,0.0]}],
  "cubes":[],"animations":[anim("a1","Walk",10.0), anim("a2","Run",20.0)]}
geo=payload_to_geometry(payload)
r=GeometryImport(scene, geo, with_armature=True, animations=payload["animations"])
while not r.done: r.step(1<<30)
arm=next(o for o in scene.objects if o.type=='ARMATURE')
# 注册表(2026-09-06 v2):BL 新建走 add_entry(末尾追加,origin=blender)
ids={}
for nm in ("New1","New2","New3"):
    ids[nm]=animlib.add_entry(bpy.data, arm, name=nm)["id"]
# 一条「从BB导入但BL空」: origin=bb 非当前(注册表里有轨,序列化不带内容)
animlib.add_entry(bpy.data, arm, name="BBOnly", anim_id="x_bbonly",
                  origin="bb")
# 设当前 = New3(注册表 id)
assert animlib.activate(scene, arm, ids["New3"])
pl,_=serialize_mc_scene(scene,16.0,anim_dirty=True,return_ignored=True)
names=[a["name"] for a in pl.get("animations") or []]
print("serialized:", names)
# 顺序 = 注册表序 = BB 导入序(Walk/Run)+ BL 新建追加
assert names==["Walk","Run","New1","New2","New3"], names
assert "BBOnly" not in names, "origin=bb 空不应带出: %s" % names
# 每条动画用自己的帧范围算 length(导入=1.0s;BL 空新建=场景 48 帧)
by={a["name"]:a for a in (pl.get("animations") or [])}
assert by["Walk"]["length"]==1.0, by["Walk"]["length"]
assert by["Run"]["length"]==1.0, by["Run"]["length"]
assert abs(by["New1"]["length"]-(48-1)/24.0)<1e-3, by["New1"]["length"]
# BBOnly 轨还在注册表(面板可见、BB 无内容不被清)
assert "x_bbonly" in [e["id"] for e in animlib.entries(arm)]
print("=== ANIM ORIGIN LIBRARY ASSERTIONS PASSED ===")
