"""真实 Blender headless：无 origin 的空轨道在插帧同步时不丢(2026-09-06)。

用户实测：三个动画轨道(创建于 origin 属性上线前、无 blockblend_origin)，
给当前一条插帧时另两条整轨从 BB 消失。根因：序列化把「空且非当前」的
动画在 origin 缺失时也跳过(误当 BB 导入要保护)→ payload 只剩当前一条
→ 增量 diff 删其它。修法：只有明确 origin=='bb' 的空才跳过；缺失按 BL
侧带出。
运行：Blender --background --factory-startup --python tests/headless_anim_noorigin_rt.py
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
from blender_addon.serialize_mc import serialize_mc_scene
scene=bpy.context.scene; scene.frame_start=1; scene.frame_end=48
# 建 armature + 一骨 + 存值
bpy.ops.object.armature_add(location=(0,0,0))
arm=next(o for o in scene.objects if o.type=='ARMATURE')
bpy.context.view_layer.objects.active=arm; bpy.ops.object.mode_set(mode='EDIT')
eb=arm.data.edit_bones.new("Arm"); eb.head=(0,0,0); eb.tail=(0,1,0)
bpy.ops.object.mode_set(mode='OBJECT')
arm["blockblend_bb_bones"]={"Arm":{"id":"b1","pivot":[0,8,0],"rotation":[0,0,0]}}
if arm.animation_data is None: arm.animation_data_create()
# 3 条轨道:不设 origin(模拟旧版本创建),全空
a1=bpy.data.actions.new("A"); animlib.init_managed_action(a1,"A","ida")
a2=bpy.data.actions.new("B"); animlib.init_managed_action(a2,"B","idb")
a3=bpy.data.actions.new("C"); animlib.init_managed_action(a3,"C","idc")
arm.animation_data.action=a1
# 给当前 A 插一个 rotation 帧
scene.frame_set(2); bpy.context.view_layer.update()
pb=arm.pose.bones["Arm"]; pb.rotation_mode='XZY'; pb.rotation_euler=(0,0.3,0)
arm.keyframe_insert(data_path='pose.bones["Arm"].rotation_euler', frame=2)
pl,_=serialize_mc_scene(scene,16.0,anim_dirty=True,return_ignored=True)
names=sorted(a["name"] for a in pl.get("animations") or [])
print("serialized:", names)
assert names==["A","B","C"], f"插帧后其它轨道被丢: {names}"
print("=== NO-ORIGIN TRACKS KEPT ASSERTIONS PASSED ===")
