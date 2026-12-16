"""Blender -b --factory-startup -P ... -- /path/to/blockbench-v5.2.4"""
import json
import math
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

import bpy
from mathutils import Vector

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
import blender_addon
from blender_addon import (animlib, asset_io, controllers, coord, exporter_anim, exporter_bbmodel,
                           jsonimport, loader, serialize_mc)

reference = sys.argv[sys.argv.index('--')+1]
times = [i/96 for i in range(97)]
hierarchy = [dict(uuid='a', name='root', origin=[0, 3, 0], rotation=[0]*3, probe=[1, 2, 3]),
             dict(uuid='b', name='tilted', origin=[3, 7, 2], rotation=[16, 15, -9],
                  parent='root', probe=[-2, 4, 3])]


def sample(clip=None, **kwargs):
    return json.loads(subprocess.check_output(
        ['node', str(root/'tests/blockbench_reference.cjs'), reference],
        input=json.dumps(dict(animation=clip, times=times, hierarchy=hierarchy, **kwargs)).encode()))


def frame(time, channel, interp, v, post=None, **kwargs):
    return dict(time=time, channel=channel, interpolation=interp,
                data_points=[dict(zip('xyz', map(str, xyz))) for xyz in ([v, post] if post else [v])],
                **kwargs)


handles = dict(bezier_left_time=[-.08, -.11, -.12], bezier_left_value=[2, -3, 1],
               bezier_right_time=[.15, .1, .05], bezier_right_value=[-3, 1, 2])
keys = [frame(t, 'rotation', 'catmullrom', v) for t, v in
        [(0, [0]*3), (.25, [35, 5, -10]), (.75, [-12, 21, 17]), (1, [0]*3)]]
keys += [frame(t, 'position', 'bezier', v, **handles) for t, v in
         [(0, [0]*3), (.5, [6, 1, -3]), (1, [0]*3)]]
keys += [frame(0, 'scale', 'step', [1]*3), frame(.25, 'scale', 'linear', [2, 1, 1]),
         frame(.5, 'scale', 'linear', [1]*3, [.5, 1, 1]), frame(1, 'scale', 'linear', [1]*3)]
clip = dict(name='animation.rig.test', length=1, loop='loop', snapping=24,
            animators={'a': dict(name='root', type='bone', keyframes=keys),
                       'b': dict(name='tilted', type='bone', keyframes=keys[:4])})
project = dict(meta=dict(model_format='bedrock'), name='test', elements=[],
               groups=hierarchy,
               outliner=[dict(uuid='a', children=[dict(uuid='b', children=[])])], animations=[clip])
bpy.ops.wm.read_factory_settings(use_empty=True)
blender_addon.register()
scene = bpy.context.scene
scene.render.fps = 24
arm, _ = jsonimport.import_geometry(scene, loader._bbmodel_to_geometry(project))
arm.data.pose_position = 'POSE'


def measure():
    result = {'root': dict(rotation=[], position=[], scale=[], probe=[]), 'tilted': dict(rotation=[], probe=[])}
    for t in times:
        f = 1 + t*24
        scene.frame_set(math.floor(f), subframe=f % 1)
        bpy.context.view_layer.update()
        pb = arm.pose.bones['root']
        result['root']['rotation'].append(serialize_mc._rotation_from_euler_xzy(pb.rotation_euler))
        result['root']['position'].append([-pb.location.x*16, pb.location.z*16, pb.location.y*16])
        result['root']['scale'].append([pb.scale.x, pb.scale.z, pb.scale.y])
        result['tilted']['rotation'].append(serialize_mc._pose_rotation_delta(
            arm.pose.bones['tilted'], {'tilted':[16, 15, -9]}, 'tilted'))
        for bone in hierarchy:
            name = bone['name']
            offset = Vector(coord.to_bb_vec(bone['probe']))/16
            point = arm.pose.bones[name].matrix @ offset
            result[name]['probe'].append(coord.pivot_from_translation(point, 16))
    return result


def compare(label, actual, expected):
    errors = {}
    for bone, tracks in expected.items():
        for channel, values in tracks.items():
            actual_values = actual[bone][channel]
            error, i = max((max(abs(x-y) for x, y in zip(v, actual_values[i])), i)
                           for i, v in enumerate(values))
            errors[bone, channel] = round(error, 6)
            limit = dict(rotation=.25, position=.025, scale=.005, probe=.06)[channel]
            assert error < limit, (label, bone, channel, error, times[i], values[i], actual_values[i])
    print(label, errors)


expected = sample(clip)
ctrl = {'controller.animation.test': dict(initial_state="idle", states={
    "idle": dict(animations=['idle'], transitions=[{"move": "q.speed > 0"}],
                 on_entry=['v.ready = 1;'], blend_via_shortest_path=True,
                 blend_transition={'0.0': 1, '0.3': 0}),
    "move": dict(animations=[{'walk': 'query.speed'}], transitions=[{"idle": "!q.speed"}],
                 particle_effects=[dict(effect='dust'), dict(effect='smoke', bind_to_actor=False)],
                 sound_effects=[dict(effect='step')])
})}
items = controllers.to_project(dict(animation_controllers=ctrl), {})
assert sample(controllers=items) == ctrl
compare("Blender playback", measure(), expected)
with TemporaryDirectory() as tmp:
    out = Path(tmp) / 'out.bbmodel'
    asset_io.export(scene, arm, 'bbmodel', out)
    exported, = json.loads(out.read_text())['animations']
    root_bone = next(b for b in exported['animators'].values() if b['name'] == 'root')
    assert next(k for k in root_bone['keyframes'] if k['channel'] == 'position')['bezier_right_value'] == [-3, 1, 2]
    compare("Project roundtrip", sample(exported), expected)
    path = Path(tmp)/'out.animation.json'
    asset_io.export(scene, arm, 'current', path, numeric=False)
    compare("Blockbench Bedrock loader", sample(bedrock=json.loads(path.read_text())), expected)
    parsed, = exporter_anim.parse_file(path)
    groups = {name: dict(name=name, uuid=name) for name in parsed['bones']}
    converted = exporter_bbmodel._animation(dict(parsed, id='test', fps=24), groups)
    compare("Bedrock roundtrip", sample(converted), expected)
    asset_io.export(scene, arm, 'current', path, numeric=True)
    compare("Numeric Bedrock loader", sample(bedrock=json.loads(path.read_text())), expected)
    # Change the native curve handles and an authored key. Source caches must not mask edits.
    curves = serialize_mc._anim_fcurves(animlib.current_action(arm), arm)
    for fc in curves:
        if fc.array_index == 0 and 'root' in fc.data_path:
            if fc.data_path.endswith('location'):
                fc.keyframe_points[0].handle_right.y += .15
            if fc.data_path.endswith('rotation_euler'):
                fc.keyframe_points[1].co.y += .16
            fc.update()
    scene.frame_set(1)
    edited = measure()
    assert edited['root']['rotation'][24] != expected['root']['rotation'][24]
    asset_io.export(scene, arm, 'bbmodel', out)
    updated, = json.loads(out.read_text())['animations']
    compare("Blender authored → Blockbench", sample(updated), edited)
    asset_io.export(scene, arm, 'current', path, numeric=False)
    compare("Blender authored → Bedrock loader", sample(bedrock=json.loads(path.read_text())), edited)
blender_addon.unregister()
print("BLOCKBENCH REFERENCE OK")
