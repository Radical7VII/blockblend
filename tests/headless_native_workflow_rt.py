"""Native modeling, Properties, and add-on lifecycle on Blender 5.3."""
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bpy
from mathutils import Matrix
import blender_addon
from blender_addon import animlib, jsonimport, molang_ui, motion_ui, props, serialize_mc, ui
from blender_addon.loader import payload_to_geometry


def close(actual, expected):
    assert len(actual) == len(expected)
    assert all(abs(a - b) < 1e-5 for a, b in zip(actual, expected)), (actual, expected)


def cube_payload(obj):
    return next(c for c in serialize_mc.serialize_mc_scene(scene)["cubes"]
                if c["id"] == obj["blockblend_bb"]["id"])


bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
blender_addon.register()
try:
    for name, callback in ui._UI_CALLBACKS:
        assert callback in getattr(bpy.types, name)._dyn_ui_initialize()
    payload = {
        "protocol": "blockblend", "version": 3, "scene_id": "native-modeling", "scale": 16,
        "bones": [
            {"id": "bb_root", "name": "bb_root", "parent": None,
             "pivot": [0, 0, 0], "rotation": [0, 0, 0]},
            {"id": "base", "name": "base", "parent": "bb_root",
             "pivot": [1, 2, 3], "rotation": [0, 0, 0]},
            {"id": "left", "name": "hand.L", "parent": "base",
             "pivot": [5, 6, 7], "rotation": [0, 0, 0]},
            {"id": "right", "name": "hand.R", "parent": "base",
             "pivot": [-5, 6, 7], "rotation": [0, 0, 0]},
        ],
        "cubes": [],
        "animations": [],
    }
    runner = jsonimport.GeometryImport(scene, payload_to_geometry(payload))
    while not runner.done:
        runner.step(100)
    arm = runner.armature
    bpy.context.view_layer.objects.active = arm
    arm.select_set(True)
    assert bpy.ops.blockblend.add_cube(size_x=4, size_y=6, size_z=8) == {'FINISHED'}
    cube = bpy.context.object
    assert cube.parent == arm and cube.parent_type == 'BONE'
    assert cube.rotation_mode == 'XZY'
    assert (len(cube.data.vertices), len(cube.data.polygons), len(cube.data.uv_layers)) == (8, 6, 1)
    out = cube_payload(cube)
    close(out["size"], (4, 6, 8))
    close(out["pivot"], (0, 0, 0))
    close(out["origin"], (-2, -3, -4))
    assert len(out["uv"]) == 6

    before = cube.data.vertices[0].co.copy()
    cube.blockblend_cube_inflate = 1.5
    assert all(abs(abs(a - b) - 1.5 / 16) < 1e-6
               for a, b in zip(cube.data.vertices[0].co, before))
    out = cube_payload(cube)
    close(out["size"], (4, 6, 8))
    close(out["origin"], (-2, -3, -4))
    assert out["inflate"] == 1.5
    cube.blockblend_cube_mirror = True
    mirrored_uv = cube_payload(cube)
    assert mirrored_uv["mirror"] is True
    from blender_addon.serializer import object_fingerprints
    key = f"c:{out['id']}"
    assert object_fingerprints({"cubes": [out]})[key] != object_fingerprints({"cubes": [mirrored_uv]})[key]

    bpy.context.view_layer.objects.active = arm
    arm.select_set(True)
    bpy.ops.object.mode_set(mode='POSE')
    arm.data.bones.active = arm.data.bones["hand.L"]
    pose_bone = arm.pose.bones["hand.L"]
    (pose_bone if hasattr(pose_bone, "select") else pose_bone.bone).select = True
    assert bpy.context.active_pose_bone.name == "hand.L"
    assert bpy.ops.blockblend.add_cube(name='finger.L', size_x=2, size_y=4, size_z=6) == {'FINISHED'}
    finger = bpy.data.objects["finger.L"]
    bpy.ops.object.mode_set(mode='OBJECT')
    assert finger.parent_bone == "hand.L"
    close(cube_payload(finger)["pivot"], (5, 6, 7))
    close(cube_payload(finger)["size"], (2, 4, 6))

    bpy.ops.object.mode_set(mode='EDIT')
    edit_bone = arm.data.edit_bones["hand.R"]
    arm.data.edit_bones.active = edit_bone
    edit_bone.select = True
    assert bpy.ops.blockblend.add_cube(name='edit cube') == {'FINISHED'}
    bpy.ops.object.mode_set(mode='OBJECT')
    edit_cube = bpy.data.objects["edit cube"]
    assert edit_cube.parent_bone == "hand.R"
    close(cube_payload(edit_cube)["pivot"], (-5, 6, 7))

    bone = arm.data.bones["hand.L"]
    assert ui.BLOCKBLEND_PT_bone_props.poll(SimpleNamespace(object=arm, bone=bone))
    bone.blockblend_group_hidden = True
    assert bone.hide and finger.hide_get()
    bone.blockblend_group_hidden = False
    assert not bone.hide and not finger.hide_get()
    assert ui.BLOCKBLEND_PT_object_cube.poll(SimpleNamespace(object=finger))

    finger.location.x -= 2 / 16
    finger.rotation_euler = (0.2, 0.3, 0.4)
    finger.data.transform(Matrix.Translation((0.04, 0, 0)))
    bpy.context.view_layer.update()
    serialize_mc.clear_size_cache()
    for selected in bpy.context.selected_objects:
        selected.select_set(False)
    finger.select_set(True)
    bpy.context.view_layer.objects.active = finger
    assert bpy.ops.blockblend.mirror_selected() == {'FINISHED'}
    mirrored = bpy.context.object
    assert mirrored.name == "finger.R" and mirrored.parent_bone == "hand.R"
    assert mirrored.data != finger.data
    assert mirrored.blockblend_id != finger.blockblend_id
    assert mirrored.blockblend_id == mirrored["blockblend_bb"]["id"]
    assert finger.blockblend_id == finger["blockblend_bb"]["id"]
    source, reflected = cube_payload(finger), cube_payload(mirrored)
    assert reflected["mirror"] is True and source["mirror"] is False
    close(reflected["pivot"], (-source["pivot"][0], *source["pivot"][1:]))
    close(reflected["origin"],
          (-(source["origin"][0] + source["size"][0]), *source["origin"][1:]))
    close(reflected["size"], source["size"])
    close(reflected["rotation"], (source["rotation"][0], -source["rotation"][1], -source["rotation"][2]))
    assert set(reflected["uv"]) == set(source["uv"])
    assert reflected["uv"]["east"]["uv"] != source["uv"]["east"]["uv"]

    assert motion_ui.BLOCKBLEND_PT_motion_library.poll(
        SimpleNamespace(scene=scene, object=arm, area=SimpleNamespace(type='PROPERTIES'),
                        space_data=SimpleNamespace(context='OBJECT')))
    arm.animation_data_create()
    a = bpy.data.actions.new("Molang")
    arm.animation_data.action = a
    animlib.reconcile_native_actions(bpy.data, arm, scene)
    for field in props._ANIM_MOLANG_PROPS:
        prop = f"blockblend_anim_{field}"
        setattr(scene, prop, "query.anim_time")
        assert getattr(scene, prop) == "query.anim_time"
        assert animlib.current(arm)[0][field] == "query.anim_time"
        setattr(scene, prop, "")
        assert field not in animlib.current(arm)[0]
    scene.blockblend_anim_loop = "hold"
    assert scene.blockblend_anim_loop == "hold" and not a.use_cyclic
    scene.blockblend_anim_loop = "loop"
    assert scene.blockblend_anim_loop == "loop" and a.use_cyclic
    scene.frame_start, scene.frame_end = 3, 51
    assert bpy.ops.blockblend.anim_range() == {'FINISHED'}
    assert a.use_frame_range and (a.frame_start, a.frame_end) == (3, 51)
finally:
    blender_addon.unregister()

for name, callback in ui._UI_CALLBACKS:
    assert callback not in getattr(bpy.types, name)._dyn_ui_initialize()
for cls in (*ui._classes, *molang_ui._CLASSES, *motion_ui._CLASSES):
    assert not cls.is_registered
assert not hasattr(bpy.types.Scene, 'blockblend_anim_loop')
assert not hasattr(bpy.types.Object, 'blockblend_cube_inflate')
assert not hasattr(bpy.types.Object, 'blockblend_cube_mirror')
assert not hasattr(bpy.types.Bone, 'blockblend_group_hidden')
print('NATIVE MODELING / PROPERTIES / UI LIFECYCLE PASSED')
