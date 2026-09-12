"""Run: Blender --background --factory-startup --python tests/headless_molang_preview_rt.py"""
import math
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import bpy

bpy.ops.wm.read_factory_settings(use_empty=True)
import blender_addon
from blender_addon import animlib, molang_preview, watcher
from blender_addon.serialize_mc import serialize_mc_scene

blender_addon.register()
scene = bpy.context.scene
scene.render.fps = 24
bpy.ops.object.armature_add(location=(0, 0, 0))
arm = bpy.context.object
arm.name = "Rig"
arm["blockblend_bb_bones"] = {"Bone": {"id": "b1", "pivot": [0, 0, 0],
                                       "rotation": [0, 0, 0]}}
arm.animation_data_create()
entry = animlib.add_entry(bpy.data, arm, name="Molang")
assert animlib.activate(scene, arm, entry["id"])
bpy.ops.object.mode_set(mode='POSE')
assert bpy.context.active_pose_bone is not None
sync_requests = []
original_request_sync = watcher._request_sync
watcher._request_sync = lambda: sync_requests.append(scene.frame_current_final)
scene.blockblend_enabled = True

result = bpy.ops.blockblend.molang_edit(
    'EXEC_DEFAULT', channel='rotation',
    x='math.sin(query.anim_time * 360) * 30', y='0', z='0')
assert result == {'FINISHED'}, result
sc = animlib.kf_sidecar(animlib.current_action(arm))
assert sc['expr']['Bone']['rotation']['0.0']['x'].startswith('math.sin')
scene.blockblend_molang_preview = True
assert not molang_preview.status(), molang_preview.status()
before_play = len(sync_requests)
scene.frame_set(7)  # t = 0.25 s; sin(90 degrees) = 1
assert len(sync_requests) == before_play, sync_requests
assert not molang_preview.status(), molang_preview.status()
actual = arm.pose.bones['Bone'].rotation_euler.x
assert math.isclose(actual, -math.radians(30), abs_tol=1e-3), actual
payload = serialize_mc_scene(scene, anim_dirty=True)
key = payload['animations'][0]['bones']['b1']['rotation'][0]
assert key['expr']['x'] == 'math.sin(query.anim_time * 360) * 30', key
# A native numeric neighbor must participate in the same interpolation as
# the expression evaluated at the CURRENT playback time.
arm.pose.bones['Bone'].rotation_euler.x = -math.radians(60)
arm.keyframe_insert(data_path='pose.bones["Bone"].rotation_euler', frame=13)
molang_preview.refresh(scene, arm)
molang_preview.apply(scene, arm)
actual = arm.pose.bones['Bone'].rotation_euler.x
assert math.isclose(actual, -math.radians(45), abs_tol=1e-3), actual
before_disable = len(sync_requests)
scene.blockblend_molang_preview = False
scene.frame_set(7)
assert len(sync_requests) == before_disable, sync_requests
assert math.isclose(arm.pose.bones['Bone'].rotation_euler.x,
                    -math.radians(60), abs_tol=1e-3)
scene.frame_set(1)
assert bpy.ops.blockblend.molang_edit('EXEC_DEFAULT', remove=True,
                                    channel='rotation') == {'FINISHED'}
assert not animlib.kf_sidecar(animlib.current_action(arm)).get('expr')
watcher._request_sync = original_request_sync
scene.blockblend_enabled = False
blender_addon.unregister()
print('MOLANG PREVIEW OK')
