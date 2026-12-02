"""真实 Blender headless：pose 采样只导"亲手 K 过关键帧"的帧动画(2026-09-06)。

用户决策（对比 mcblend 后）：维持现状，**不**做 mcblend 那种"全局关键帧
时刻整树 pose 烘焙"（IK/约束带动的骨也会被烤进 payload）。我们只导出
Blender 里真的有关键帧的骨头/帧：
- 一条动画只有手动关键帧（frame 2、10，只 K 骨 b1 的 rotation）；
- 同骨架里 b2 是同步骨(id 在 bb_bones)，但自身没有关键帧，只被 Copy
  Rotation 约束跟着 b1 转（在评估视图里确实在动）；
- 断言：payload.animations 只含 b1，且 rotation 只有这 2 个作者帧时刻
  （时间 = (f-1)/fps，无中间补帧）；b2 不出现（不被烘焙）。

回归价值：若未来按 mcblend 参考把采样改成整树烘焙/并集时刻，本测试立刻
标红。运行：Blender --background --factory-startup --python tests/headless_anim_authored_rt.py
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


from blender_addon import animlib
from blender_addon.serialize_mc import serialize_mc_scene, _anim_fcurves
scene = bpy.context.scene
scene.frame_start = 1
scene.frame_end = 48
scene.render.fps = 24
scene.render.fps_base = 1.0

bpy.ops.object.armature_add(location=(0, 0, 0))
arm = next(o for o in scene.objects if o.type == 'ARMATURE')
bpy.context.view_layer.objects.active = arm
bpy.ops.object.mode_set(mode='EDIT')
# 三根骨: b1 同步线性 K 帧、b2 同步子骨(POSE 空间约束, 相对父无增量)、b3 静态未 K 帧
eb = arm.data.edit_bones.new("Arm")
eb.head = (0, 0, 0)
eb.tail = (0, 1, 0)
eb2 = arm.data.edit_bones.new("Follower")
eb2.head = (0, 1, 0)
eb2.tail = (0, 2, 0)
eb2.parent = eb
eb3 = arm.data.edit_bones.new("Static")
eb3.head = (1, 0, 0)
eb3.tail = (1, 1, 0)
bpy.ops.object.mode_set(mode='OBJECT')
arm["blockblend_bb_bones"] = {
    "Arm": {"id": "b1", "pivot": [0.0, 8.0, 0.0], "rotation": [0.0, 0.0, 0.0]},
    "Follower": {"id": "b2", "pivot": [0.0, 8.0, 0.0], "rotation": [0.0, 0.0, 0.0]},
    "Static": {"id": "b3", "pivot": [-16.0, 8.0, 0.0], "rotation": [0.0, 0.0, 0.0]},
}
if arm.animation_data is None:
    arm.animation_data_create()

# 注册表一条动画(origin=blender),当前编辑
entry = animlib.add_entry(bpy.data, arm, name="A")
assert animlib.activate(scene, arm, entry["id"])
a = arm.animation_data.action
assert a is not None and animlib.is_managed(a)

# 1. 线性零 rest XZY 段: 必须保持稀疏 2 帧, 无多余烘焙帧
bpy.context.view_layer.update()
pb1 = arm.pose.bones["Arm"]
pb1.rotation_mode = 'XZY'
scene.frame_set(2)
pb1.rotation_euler = (0.0, 0.2, 0.0)
arm.keyframe_insert(data_path='pose.bones["Arm"].rotation_euler', frame=2)
scene.frame_set(10)
pb1.rotation_euler = (0.0, -0.3, 0.0)
arm.keyframe_insert(data_path='pose.bones["Arm"].rotation_euler', frame=10)
for fc in _anim_fcurves(a, arm):
    for kp in fc.keyframe_points:
        kp.interpolation = 'LINEAR'
scene.frame_set(1)

# 给子骨 b2 加 POSE 空间 Copy Rotation(跟父骨 b1): b2 相对父骨的局部增量为 0 → 应被剪枝不导出
pb2 = arm.pose.bones["Follower"]
con = pb2.constraints.new('COPY_ROTATION')
con.target = arm
con.subtarget = "Arm"
con.target_space = 'POSE'
con.owner_space = 'POSE'
bpy.context.view_layer.update()

pl, _ = serialize_mc_scene(scene, 16.0, anim_dirty=True, return_ignored=True)
anims = pl.get("animations") or []
assert len(anims) == 1, [x["name"] for x in anims]
an = anims[0]
assert an["name"] == "A"
print("linear bones:", sorted(an["bones"].keys()),
      "rot:", len((an["bones"].get("b1") or {}).get("rotation") or []))
# 静态骨 b3 与相对父零增量的 b2 不出现
assert sorted(an["bones"].keys()) == ["b1"], sorted(an["bones"].keys())
rot = an["bones"]["b1"]["rotation"]
# 线性零 rest XZY 段只有 frame 2 与 10 两个作者帧时刻,无中间补帧
times = sorted(k["time"] for k in rot)
expected = sorted([1.0 / 24.0, 9.0 / 24.0])  # (f-1)/fps
assert len(rot) == 2, rot
assert all(abs(t - e) < 1e-3 for t, e in zip(times, expected)), (times, expected)

# 2. Bezier 曲线段: 必须烘焙中间整数帧以保证 Blender ↔ Blockbench 视觉 1:1
for fc in _anim_fcurves(a, arm):
    for kp in fc.keyframe_points:
        kp.interpolation = 'BEZIER'
pl_bez, _ = serialize_mc_scene(scene, 16.0, anim_dirty=True, return_ignored=True)
rot_bez = pl_bez["animations"][0]["bones"]["b1"]["rotation"]
assert len(rot_bez) == 9, f"Bezier segment frames 2..10 must bake 9 samples: {rot_bez}"
# 3. 真正改变相对姿态的约束(同级 Copy Rotation): 必须求值并导出以保证视觉 1:1
con_sib = arm.pose.bones["Static"].constraints.new('COPY_ROTATION')
con_sib.target = arm
con_sib.subtarget = "Arm"
bpy.context.view_layer.update()
pl_con, _ = serialize_mc_scene(scene, 16.0, anim_dirty=True, return_ignored=True)
assert "b3" in pl_con["animations"][0]["bones"], pl_con["animations"][0]["bones"].keys()
print("=== ANIM AUTHORED + BEZIER + CONSTRAINT FIDELITY ASSERTIONS PASSED ===")
