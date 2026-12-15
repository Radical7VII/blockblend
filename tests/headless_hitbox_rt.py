"""Blender 5.2 -b -P tests/headless_hitbox_rt.py -- RIG.geo.json weapons_arm.animation.json"""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blender_addon
from blender_addon import animlib, asset_io, exporter_anim, exporter_geo, exporter_hitbox as hb, jsonimport
from tools import blockblend_cli as cli


def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def check_pair(folder, source, action):
    actual = read(folder / source.name)
    assert actual['format_version'] == '1.8.0'
    expected = read(source)['animations']
    assert actual['animations'].keys() == expected.keys()
    for name, clip in actual['animations'].items():
        assert set(clip) == {'loop', 'bones', 'animation_length'}
        assert clip['bones'].keys() == expected[name]['bones'].keys(), name
        for channels in clip['bones'].values():
            for track in channels.values():
                for vector in track.values():
                    assert isinstance(vector, list) and len(vector) == 3
                    assert all(type(v) in (float, int) for v in vector)
    data = read(folder / 'behavior' / 'weapons_arm.hitbox.json')
    clips = data.pop('animations')
    assert data == dict(format_version='1.0', fps=30, units='blocks', scale_applied=1.)
    assert list(clips) == [action.name], list(clips)
    clip = clips[action.name]
    assert clip['animation_length'] == actual['animations'][action.name]['animation_length']
    assert list(clip['frames']) == list('23456'), list(clip['frames'])
    centers = []
    for frame in clip['frames'].values():
        box, = frame['hitboxes']
        trail, = frame['trails']
        assert box['hit_group'] == action.name and trail['vfx_tag'] == 'pulse_blade'
        axes = np.array(box['axes'])
        np.testing.assert_allclose(axes @ axes.T, np.eye(3), atol=1e-5)
        assert abs(np.linalg.det(axes) - 1) < 1e-4
        np.testing.assert_allclose(box['half_extents'], [.125, .25, 1.5], atol=1e-4)
        centers.append(box['center'])
        delta = np.subtract(trail['tip'], trail['base'])
        assert abs(np.linalg.norm(delta) - 3) < 1e-3
        np.testing.assert_allclose(delta / 3, axes[2], atol=1e-4)
        np.testing.assert_allclose(np.mean([trail['base'], trail['tip']], axis=0), box['center'], atol=1e-4)
    distances = np.linalg.norm(np.diff(centers, axis=0), axis=1)
    assert np.all((distances > .001) & (distances < 5)), distances
    print('TICKS', list(clip['frames']), 'CENTERS', centers, 'SAMPLE', json.dumps(clip['frames']['2']))
    return clips


def exercise_ui(arm, bone):
    for mode in ('OBJECT', 'POSE', 'EDIT'):
        bpy.context.view_layer.objects.active = arm
        arm.select_set(True)
        bpy.ops.object.mode_set(mode=mode)
        bones = arm.data.edit_bones if mode == 'EDIT' else arm.data.bones
        bones.active = bones[bone]
        selected = bones.active if mode == 'EDIT' else arm.pose.bones[bone]
        selected.select = True
        assert bpy.ops.blockblend.add_marker(kind='trail') == {'FINISHED'}
        obj = bpy.context.object
        assert obj.parent_bone == bone and obj['blockblend_type'] == 'trail'
        obj.blockblend_trail_axis = 'Z'
        assert obj['trail_axis'] == 'Z'
        assert bpy.ops.blockblend.key_marker(active=False) == {'FINISHED'}
        assert not obj['blockblend_active']
        assert bpy.ops.blockblend.bind_marker(all_actions=True) == {'FINISHED'}
        assert not obj['blockblend_action_id']
        bpy.data.objects.remove(obj, do_unlink=True)
    bpy.context.view_layer.objects.active = arm
    arm.select_set(True)
    arm.data.bones.active = None
    assert bpy.ops.blockblend.add_marker(kind='hitbox') == {'FINISHED'}
    root = bpy.context.object
    assert root.parent == arm and root.parent_type == 'OBJECT'
    assert root['blockblend_type'] == 'hitbox'
    bpy.data.objects.remove(root, do_unlink=True)


model, source = map(Path, sys.argv[sys.argv.index('--') + 1:])
bpy.ops.wm.read_factory_settings(use_empty=True)
blender_addon.register()
scene = bpy.context.scene
scene.render.fps = 30
arm, _ = jsonimport.import_geometry(scene, asset_io.load_model(model))
job = exporter_anim.AnimationImport(scene, arm, exporter_anim.parse_file(source))
while not job.done:
    job.step(64)
assert not job.warnings, job.warnings
action, = [a for a in job.created if a.name.endswith('.blade.slash_1')]
assert animlib.activate(scene, arm, action['blockblend_id'])
bone = 'wpn_l_gen_pulse_blade'
original = exporter_geo.snapshot(scene, arm, animations=True)
opts = dict(bone=bone, action=action, location=(.25, -.65, .1), scale=(.5, 6, 1),
            active_frames=(3, 7), vfx_tag='pulse_blade')
box = hb.create_marker(arm, 'hitbox', name='probe_box', **opts)
trail = hb.create_marker(arm, 'trail', name='probe_trail', **opts)
assert box.empty_display_type == trail.empty_display_type == 'CUBE'
assert box.matrix_parent_inverse.is_identity
for frame, expected in ((2, False), (3, True), (7, True), (8, False)):
    scene.frame_set(frame)
    assert bool(box['blockblend_active']) == expected
    assert box.show_name == box.show_in_front == expected
scene.frame_set(4, subframe=.25)
assert exporter_geo.snapshot(scene, arm, animations=True) == original
with TemporaryDirectory(prefix='blockblend-hitbox-') as tmp:
    folder = Path(tmp)
    for kind in ('geo', 'bbmodel'):
        path = folder / ('model' + asset_io.SUFFIXES[kind])
        asset_io.export(scene, arm, kind, path)
        text = path.read_text(encoding='utf-8')
        assert 'probe_box' not in text and 'probe_trail' not in text
    arm.data.pose_position = 'REST'
    slot = arm.animation_data.action_slot
    cli.main(cli.arguments(['export-anim', '--group', 'weapons_arm', '--armature', arm.name,
                            '--with-hitbox', '--hitbox-dir', str(folder / 'behavior'), '-o', str(folder / source.name)]))
    assert arm.animation_data.action == action and arm.animation_data.action_slot == slot
    assert arm.data.pose_position == 'REST' and scene.frame_current_final == 4.25
    clips = check_pair(folder, source, action)
    cli.main(cli.arguments(['export-hitbox', '--batch', '--armature', arm.name, '--scale', '2',
                            '--fps', '15', '-o', str(folder)]))
    scaled = read(folder / 'weapons_arm.hitbox.json')
    assert scaled['scale_applied'] == 2 and scaled['fps'] == 15
    frames = scaled['animations'][action.name]['frames']
    assert list(frames) == list('123')
    np.testing.assert_allclose(frames['1']['hitboxes'][0]['center'],
        np.array(clips[action.name]['frames']['2']['hitboxes'][0]['center']) * 2, atol=.0002)
    asset_io.export(scene, arm, 'batch', folder / 'batch')
    assert read(folder / 'batch' / 'weapons_arm.hitbox.json')['animations'] == clips
    bpy.context.view_layer.objects.active = arm
    arm.blockblend_hitbox_dir = str(folder / 'paired')
    assert bpy.ops.blockblend.export_asset(kind='current', filepath=str(folder / 'one')) == {'FINISHED'}
    assert read(folder / 'paired' / 'one.hitbox.json')['animations'] == clips
    assert bpy.ops.blockblend.export_asset(kind='hitbox', filepath=str(folder / 'solo')) == {'FINISHED'}
    (folder / 'solo.hitbox.json').unlink()
    assert bpy.ops.blockblend.export_asset(kind='hitbox', repeat_last=True) == {'FINISHED'}
    assert read(folder / 'solo.hitbox.json')['animations'] == clips
    for obj in (box, trail):
        hb.key_active(obj, 3, False)
    assert not asset_io.export(scene, arm, 'hitbox', folder / 'inactive.hitbox.json')
    assert not (folder / 'inactive.hitbox.json').exists()
    for obj in (box, trail):
        bpy.data.objects.remove(obj, do_unlink=True)
    asset_io.export(scene, arm, 'current', folder / 'clean.animation.json')
    assert not (folder / 'clean.hitbox.json').exists()
    exercise_ui(arm, bone)
blender_addon.unregister()
print('HITBOX OK')
