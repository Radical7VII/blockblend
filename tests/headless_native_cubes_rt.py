"""Ordinary Blender cubes and Actions must round-trip without a setup operator.

blender -b --factory-startup --python-exit-code 1 -P tests/headless_native_cubes_rt.py
"""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import json
import math
import sys

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blender_addon
from blender_addon import (animlib, asset_io, controller_nodes, controller_preview, exporter_anim,
                           exporter_geo, jsonimport, model_uv, native_export, preview_ui,
                           texture_canvas, ui)


def select(*objects):
    bpy.ops.object.select_all(action='DESELECT')
    for obj in objects:
        obj.select_set(True)
    bpy.context.view_layer.objects.active = objects[0]


def export(root, stem, kind, suffix):
    path = root / (stem + suffix)
    assert bpy.ops.blockblend.export_asset(kind=kind, filepath=str(path)) == {'FINISHED'}
    return json.loads(path.read_text())


def check_export_dialog(root):
    operator = bpy.ops.blockblend.export_asset.get_rna_type()
    assert operator.name == 'Export'
    assert operator.properties['check_existing'].default
    for kind, suffix in asset_io.SUFFIXES.items():
        op = SimpleNamespace(kind=kind, filepath=str(root / 'Cube.001'))
        assert ui.BlockBlendExport.check(op, bpy.context)
        assert op.filepath == str(root / ('Cube.001' + suffix))
        assert not ui.BlockBlendExport.check(op, bpy.context)
    for kind in ('png', 'batch'):
        op = SimpleNamespace(kind=kind, filepath=str(root))
        assert not ui.BlockBlendExport.check(op, bpy.context)
        assert op.filepath == str(root)


def world(obj):
    return [obj.matrix_world @ v.co for v in obj.data.vertices]


def compare(a, b):
    return max(min((p-q).length for p in b) for q in a)


def roundtrip(scene, root, name, obj):
    arm, _ = jsonimport.import_geometry(scene, asset_io.load_model(root / (name+'.bbmodel')))
    arm.data.pose_position = 'POSE'
    copy = next(c for c in arm.children if c.type == 'MESH')
    assert arm.animation_data and arm.animation_data.action
    worst = 0
    for step in range(97):
        f = 1+step/4
        scene.frame_set(math.floor(f), subframe=f % 1)
        bpy.context.view_layer.update()
        delta = compare(world(obj), world(copy))*16
        worst = max(delta, worst)
        assert delta < .006, (name, f, delta, tuple(world(obj)[0]), tuple(world(copy)[0]))
    print(f'PASS: {name} 97 samples, max world corner deviation {worst:.6f} px')
    return arm


def standalone(root):
    scene = bpy.context.scene
    scene.render.fps = 24
    cube = bpy.context.object
    assert cube.type == 'MESH' and model_uv.is_loose(cube)
    assert not hasattr(bpy.types, 'BLOCKBLEND_OT_new_model')
    assert not bpy.data.armatures
    uvs = [tuple(p.uv) for p in cube.data.uv_layers.active.data]
    ids = set(cube.keys())
    static = export(root, 'raw', 'geo', '.geo.json')['minecraft:geometry'][0]
    bone, = static['bones']
    assert bone['name'] == 'root' and bone['cubes'][0]['size'] == [32]*3
    assert len(bone['cubes'][0]['uv']) == 6
    project = export(root, 'raw', 'bbmodel', '.bbmodel')
    assert not project['animations'] and len(project['elements']) == 1
    assert set(cube.keys()) == ids and not bpy.data.armatures
    assert uvs == [tuple(p.uv) for p in cube.data.uv_layers.active.data]
    cube.data.uv_layers.remove(cube.data.uv_layers.active)
    no_uv = export(root, 'unmapped', 'geo', '.geo.json')['minecraft:geometry'][0]
    assert no_uv['bones'][0]['cubes'][0]['uv'] == [0, 0]
    assert not cube.data.uv_layers
    cube.scale = (.25, .25, .25)
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    cube.name = 'Body'
    assert bpy.ops.blockblend.texture_template(density='2') == {'FINISHED'}
    assert model_uv.current_offset(cube) == (0, 0)
    old = texture_canvas.face_image(cube)
    assert old.packed_file
    bpy.ops.mesh.primitive_cube_add(size=.25, location=(2, 1, 3))
    second = bpy.context.object
    assert bpy.ops.blockblend.texture_template(scope='APPEND') == {'FINISHED'}
    image = texture_canvas.face_image(second)
    assert image and image == texture_canvas.face_image(cube) and image != old
    assert model_uv.current_offset(cube) == (0, 0)
    bpy.ops.object.duplicate()
    third = bpy.context.object
    third.location.x += 1
    select(cube, second, third)
    multi = export(root, 'multi', 'bbmodel', '.bbmodel')
    assert len({c['uuid'] for c in multi['elements']}) == 3
    assert len(multi['textures']) == 1 and all(c['box_uv'] for c in multi['elements'])
    assert bpy.ops.blockblend.export_asset(kind='png', directory=str(root)) == {'FINISHED'}
    png, = root.glob('*.png')
    assert png.read_bytes().startswith(b'\x89PNG')
    bpy.ops.mesh.primitive_uv_sphere_add()
    assert not model_uv.is_cube(bpy.context.object)
    select(cube)
    for v in cube.data.vertices:
        v.co.x += .1
        v.co.z += .2
    for f, pos, rot, scale in (
            (1, (.5, .25, .62), (.24, .13, -.19), (.8, 1, 1.2)),
            (13, (-.12, -.5, .2), (-.35, -.3, .5), (1.5, .83, 1)),
            (25, (.75, .5, .4), (.3, -.35, .7), (1, 1.5, 1.1))):
        cube.location, cube.rotation_euler, cube.scale = pos, rot, scale
        for path in ('location', 'rotation_euler', 'scale'):
            cube.keyframe_insert(data_path=path, frame=f)
    action = cube.animation_data.action
    action.name = 'animation.native.object'
    scene.frame_set(8, subframe=.375)
    keys = set(action.keys())
    start = world(cube)
    project = export(root, 'object', 'bbmodel', '.bbmodel')
    assert len(project['elements']) == 1
    geo = export(root, 'object', 'geo', '.geo.json')['minecraft:geometry'][0]
    clip = export(root, 'object', 'current', '.animation.json')['animations'][action.name]
    assert list(clip['bones']) == [cube.name] and clip['animation_length'] == 1.0
    assert list(clip['bones']) == [b['name'] for b in geo['bones']]
    assert scene.frame_current_final == 8.375 and cube.animation_data.action == action
    assert not cube.parent and not bpy.data.armatures and not cube.constraints
    assert set(action.keys()) == keys and set(bpy.context.selected_objects) == {cube}
    assert compare(world(cube), start) < 1e-6
    arm = roundtrip(scene, root, 'object', cube)
    # An imported rig, along with unrelated meshes, must not absorb loose boxes.
    assert len(exporter_geo.snapshot(scene, arm)['cubes']) == 1
    select(second)
    assert native_export.target(bpy.context) == second
    assert ui._panel_arm(bpy.context) is None
    assert not controller_nodes.BLOCKBLEND_PT_controllers.poll(bpy.context)
    assert not preview_ui.BLOCKBLEND_PT_preview.poll(bpy.context)
    isolated = export(root, 'isolated', 'bbmodel', '.bbmodel')
    assert [e['name'] for e in isolated['elements']] == [second.name]
    assert not isolated['animations']
    # Current actions on several selected objects form a single timeline.
    for f, scale in ((1, 1), (13, 0), (25, -1)):
        second.scale.x = scale
        second.keyframe_insert(data_path='scale', frame=f, index=0)
    select(second, cube, third)
    scene.frame_set(13)
    assert model_uv.is_loose(second)
    cube.location.z = .96  # A temporary edit that hasn't been keyed.
    batch = export(root, 'selected', 'bbmodel', '.bbmodel')
    assert abs(cube.location.z - .96) < 1e-6
    assert len(batch['elements']) == 3 and len(batch['animations']) == 1
    segment, = batch['animations']
    assert segment['name'] == second.animation_data.action.name
    tracks = {a['name']: a for a in segment['animators'].values()}
    assert set(tracks) == {second.name, cube.name}
    assert {k['channel'] for k in tracks[second.name]['keyframes']} == {'scale'}
    assert float(tracks[second.name]['keyframes'][-1]['data_points'][0]['x']) == -1
    print('PASS: combined selection, zero and negative scale, unkeyed edits preserved')


def rigged(root):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.preferences.addon_enable(module='blender_addon')
    scene = bpy.context.scene
    scene.render.fps = 24
    bpy.ops.mesh.primitive_cube_add(size=.5, location=(.25, -.1, .7))
    box = bpy.context.object
    bpy.ops.object.armature_add(location=(.25, 0, .125))
    arm = bpy.context.object
    bone = arm.data.bones[0]
    arm.data.bones.active = bone
    box.select_set(True)
    bpy.ops.object.parent_set(type='BONE')
    assert box.parent == arm and box.parent_bone == bone.name
    select(arm)
    bpy.ops.object.mode_set(mode='POSE')
    pb = arm.pose.bones[0]
    pb.rotation_mode = 'XYZ'
    for f, angle in ((1, 0), (13, .55), (25, -.4)):
        pb.rotation_euler = (.05*angle, angle, .4*angle)
        pb.location = (angle/4, angle/3, 0)
        pb.scale = (1+angle/3, 1, 1-angle/4)
        for path in ('rotation_euler', 'location', 'scale'):
            pb.keyframe_insert(data_path=path, frame=f)
    action = arm.animation_data.action
    action.name = 'animation.native.pose'
    keys = [set(o.keys()) for o in (box, arm, action, bone)]
    scene.frame_set(7, subframe=.25)
    project = export(root, 'pose', 'bbmodel', '.bbmodel')
    assert project['animations'][0]['name'] == action.name
    clip = export(root, 'pose', 'current', '.animation.json')['animations'][action.name]
    assert clip['animation_length'] == 1 and bone.name in clip['bones']
    assert keys == [set(o.keys()) for o in (box, arm, action, bone)]
    assert scene.frame_current_final == 7.25 and bpy.context.mode == 'POSE'
    assert bpy.context.active_object == arm and arm.animation_data.action == action
    bpy.ops.object.mode_set(mode='OBJECT')
    select(box)
    assert native_export.target(bpy.context) == arm
    roundtrip(scene, root, 'pose', box)
    select(arm)
    assert controller_nodes.BLOCKBLEND_PT_controllers.poll(bpy.context)
    original = arm.animation_data.action, arm.animation_data.action_slot, pb.rotation_mode, box.parent
    before = set(bpy.data.objects)
    control = root / 'native.animation_controllers.json'
    control.write_text(json.dumps({'animation_controllers': {'controller.animation.native': {
        'states': {'default': {'animations': ['pose']}}}}}))
    assert bpy.ops.blockblend.controller_file(filepath=str(control)) == {'FINISHED'}
    tree, = controller_nodes.trees(arm)
    assert tree.nodes['default'].clips[0].action == action
    assert ui._panel_arm(bpy.context) == arm
    assert len(animlib.entries(arm)) == 1
    assert original == (arm.animation_data.action, arm.animation_data.action_slot, pb.rotation_mode, box.parent)
    assert set(bpy.data.objects) == before
    scene.frame_set(13)
    expected = world(box)
    scene.frame_set(1)
    player = controller_preview.Playback(tree, scene)
    try:
        player.update(0)
        player.update(.5)
        bpy.context.view_layer.update()
        assert compare(expected, world(box))*16 < .006, compare(expected, world(box))*16
    finally:
        player.restore()
    assert original == (arm.animation_data.action, arm.animation_data.action_slot, pb.rotation_mode, box.parent)
    project = export(root, 'controller', 'bbmodel', '.bbmodel')
    assert len(project['animations']) == 1 and project['animations'][0]['length'] == 1
    assert len(project['elements']) == 1 and len(project['animation_controllers']) == 1
    print('PASS: attached controller plays original native rig, no duplicate mesh or armature')


def import_action(root, mode):
    bpy.ops.object.armature_add()
    arm = bpy.context.object
    pb = arm.pose.bones[0]
    pb.rotation_mode = mode
    prop = {'QUATERNION': 'rotation_quaternion', 'AXIS_ANGLE': 'rotation_axis_angle'}.get(mode, 'rotation_euler')
    pb.keyframe_insert(data_path=prop, frame=1)
    original = arm.animation_data.action
    if mode == 'QUATERNION':
        assert bpy.ops.blockblend.anim_event(kind='timeline', seconds=0, script='v.a=1;') == {'FINISHED'}
        assert 'blockblend_metadata' in original and len(animlib.entries(arm)) == 1
    source = exporter_anim.parse_file(root/'pose.animation.json')
    job = exporter_anim.AnimationImport(bpy.context.scene, arm, source)
    while not job.done:
        job.step(10)
    assert not job.warnings and arm.animation_data.action == original and pb.rotation_mode == mode
    imported, = job.created
    assert animlib.activate(bpy.context.scene, arm, imported['blockblend_id'])
    bpy.context.scene.frame_set(13)
    from mathutils import Euler
    turn = Euler((.05*.55, .55, .4*.55), 'XYZ').to_quaternion()
    angle = pb.matrix_basis.to_quaternion().rotation_difference(turn).angle
    assert min(angle, abs(math.tau-angle)) < .002, (mode, angle, pb.rotation_mode)
    assert animlib.activate(bpy.context.scene, arm, original['blockblend_id'])
    assert pb.rotation_mode == mode
    print('PASS: native rotation mode', mode)


bpy.ops.wm.read_factory_settings(use_empty=False)
bpy.ops.preferences.addon_enable(module='blender_addon')
with TemporaryDirectory() as directory:
    check_export_dialog(Path(directory))
    standalone(Path(directory))
    rigged(Path(directory))
    for mode in ('QUATERNION', 'XYZ', 'AXIS_ANGLE'):
        import_action(Path(directory), mode)
print('PASS: default cube, native UV, selection, duplicate, direct object and pose Actions')
