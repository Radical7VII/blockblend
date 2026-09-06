"""真实 Blender headless：mcblend 式 armature 注册表动画回归(2026-09-06 v2)。

用户实测回归场景 + 新架构契约：
- 建 3 条轨道(注册表 add_entry,origin=blender,空)→ 给当前一条插关键帧
  → 其它空轨**仍保留**且按注册表序带出(不再被"扫描/prune/来源缺失"误删)。
- 顺序 = 注册表序(BB 导入序 + BL 新建末尾追加)。
- 每条动画用自己的帧范围算 length(导入 1.0s ≠ BL 新建用场景)。
- 删除一条(remove_entry)→ payload 不含它、注册表同步移除、action 删掉。
- 设当前来回切:导入帧长不被 scene 范围覆盖(activate owner 规则)。

运行：Blender --background --factory-startup --python tests/headless_anim_registry_rt.py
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
scene = bpy.context.scene
scene.frame_start = 1
scene.frame_end = 48

def anim(aid, name, rz):
    return {"id": aid, "name": name, "loop": "hold", "length": 1.0,
            "bones": {"b1": {"rotation": [
                {"time": 0.0, "value": [0, rz, 0],
                 "interpolation": "linear"}], "position": [], "scale": []}}}

payload = {"protocol": "blockblend", "version": 3, "source": "blockbench",
           "scene_id": "m",
           "bones": [{"id": "b1", "name": "Arm", "parent": None,
                      "pivot": [0.0, 8.0, 0.0], "rotation": [0.0, 0.0, 0.0]}],
           "cubes": [],
           "animations": [anim("a1", "Walk", 10.0), anim("a2", "Run", 20.0)]}
geo = payload_to_geometry(payload)
r = GeometryImport(scene, geo, with_armature=True,
                   animations=payload["animations"])
while not r.done:
    r.step(1 << 30)
arm = next(o for o in scene.objects if o.type == 'ARMATURE')
# 注册表已由收尾建立: Walk, Run (payload 序)
assert [e["name"] for e in animlib.entries(arm)] == ["Walk", "Run"]

# BL 新建 3 条空轨道(origin=blender,追加末尾)
ids = {}
for nm in ("A", "B", "C"):
    ids[nm] = animlib.add_entry(bpy.data, arm, name=nm)["id"]
assert [e["name"] for e in animlib.entries(arm)] == ["Walk", "Run", "A", "B", "C"]

# 从未 activate 过的导入轨(Run,import 收尾停在它、scene 未反映其 25 帧):
# 切走不写回 → 帧长保持导入值(owner 规则)
assert animlib.activate(scene, arm, ids["C"])
assert next(e for e in animlib.entries(arm)
            if e["id"] == "a2")["frame_end"] == 25, "切走不应覆盖导入帧长"
# 激活过(owner=该轨)后,active 期间用户改 scene 范围 → 切走记录(普通语义)
assert animlib.activate(scene, arm, ids["A"])
scene.frame_set(2)
bpy.context.view_layer.update()
pb = arm.pose.bones["Arm"]
pb.rotation_mode = 'XZY'
pb.rotation_euler = (0, 0.3, 0)
arm.keyframe_insert(data_path='pose.bones["Arm"].rotation_euler', frame=2)

pl, _ = serialize_mc_scene(scene, 16.0, anim_dirty=True, return_ignored=True)
names = [a["name"] for a in (pl.get("animations") or [])]
print("serialized:", names)
assert names == ["Walk", "Run", "A", "B", "C"], \
    "插帧推送必须整库带出(空轨不能丢): %s" % names
by = {a["name"]: a for a in (pl.get("animations") or [])}
# Walk/Run 是导入 1.0s(帧长 25); A/B/C 空新建 = scene 48 帧
assert by["Walk"]["length"] == 1.0 and by["Run"]["length"] == 1.0
assert abs(by["A"]["length"] - (48 - 1) / 24.0) < 1e-3
# 激活 Walk(套 1..25,owner=a1);active 期间用户拖回 48 → 切 C 记录 48
assert animlib.activate(scene, arm, "a1")
scene.frame_end = 48
assert animlib.activate(scene, arm, ids["C"])
assert next(e for e in animlib.entries(arm)
            if e["id"] == "a1")["frame_end"] == 48, \
    "active 期间改 scene 应记录"
# 删除 B:注册表/action/payload 三处一致
animlib.remove_entry(bpy.data, arm, ids["B"])
assert [e["name"] for e in animlib.entries(arm)] == ["Walk", "Run", "A", "C"]
assert bpy.data.actions.get("B") is None
pl2, _ = serialize_mc_scene(scene, 16.0, anim_dirty=True, return_ignored=True)
assert [a["name"] for a in (pl2.get("animations") or [])] == \
    ["Walk", "Run", "A", "C"]
print("=== ANIM REGISTRY ASSERTIONS PASSED ===")
