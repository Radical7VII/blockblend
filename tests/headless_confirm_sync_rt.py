"""Real Blender regressions: nested rest pivots, animation sampling, timers.

Blender --background --factory-startup --python-exit-code 1 --python tests/headless_confirm_sync_rt.py
"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bpy
from mathutils import Vector
from blender_addon import jsonimport, animlib, serialize_mc as sm
from blender_addon.loader import payload_to_geometry
from blender_addon.serializer import to_incremental


def near(got, want, label):
    assert max(abs(a-b) for a, b in zip(got, want)) < 0.002, (label, list(got), want)


def fixture():
    return {'protocol':'blockblend','version':3,'scene_id':'confirm-sync-test','scale':16,
        'bones':[
            {'id':'bb_root','name':'bb_root','parent':None,'pivot':[0,0,0],'rotation':[0,0,0]},
            {'id':'b','name':'Parent','parent':'bb_root','pivot':[2,7,4],'rotation':[30,20,15]},
            {'id':'d','name':'Child','parent':'b','pivot':[5,14,3],'rotation':[10,5,20]}],
        'cubes':[{'id':'c','name':'Cube','bone':'d','origin':[4,10,2],'size':[3,5,2],
                  'pivot':[5,12,3],'rotation':[15,20,5]}], 'animations':[]}

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
payload = fixture()
runner = jsonimport.GeometryImport(scene, payload_to_geometry(payload))
while not runner.done:
    runner.step(100)
arm = runner.armature
out = sm.serialize_mc_scene(scene)
for domain, keys in [('bones', ('pivot', 'rotation')), ('cubes', ('origin','size','pivot','rotation'))]:
    by_id = {x['id']: x for x in out[domain]}
    for original in payload[domain]:
        for key in keys:
            near(by_id[original['id']][key], original[key], (domain,key))
# Repeated load/export must not accumulate offsets.
for _ in range(3):
    bpy.ops.object.select_all(action='SELECT')
    bpy.ops.object.delete(use_global=False)
    runner = jsonimport.GeometryImport(scene, payload_to_geometry(out))
    while not runner.done: runner.step(100)
    arm = runner.armature
    out = sm.serialize_mc_scene(scene)
near(next(b for b in out['bones'] if b['id']=='d')['pivot'], [5,14,3], 'three round trips')

# Rest edit follows through to descendants in incremental payloads.
_, baseline = to_incremental(out, None)
bpy.context.view_layer.objects.active = arm
arm.select_set(True)
bpy.ops.object.mode_set(mode='EDIT')
eb = arm.data.edit_bones['Child']
eb.translate(Vector((0,0,0.25)))
bpy.ops.object.mode_set(mode='OBJECT')
bpy.context.view_layer.update()
changed = sm.serialize_mc_scene(scene)
inc, _ = to_incremental(changed, baseline)
assert any(c['id']=='c' for c in inc['cubes']), inc

# Animated bones have nonzero rest rotations; subframes must be sampled exactly.
animations = [dict(id='walk', name='Walk', loop='hold', length=1,
    bones={'d':{'rotation':[{'time':0.125,'value':[12,24,-8],'interpolation':'linear'}],
                'position':[{'time':0.125,'value':[2,3,4],'interpolation':'linear'}],
                'scale':[{'time':0.125,'value':[1.2,0.8,1.1],'interpolation':'linear'}]}})]
scene.render.fps = 30
warn = []
jsonimport.import_animations_into(scene, bpy.data, arm, animations, warnings=warn)
assert not warn, warn
walk = next(a for a in bpy.data.actions if a.get('blockblend_id')=='walk')
arm.animation_data.action = walk
scene.frame_set(4, subframe=0.75)
slot = arm.animation_data.action_slot
before = arm.pose.bones['Child'].matrix.copy()
result = sm.serialize_mc_scene(scene)
actual = next(a for a in result['animations'] if a['id']=='walk')['bones']['d']
for ch, want in [('rotation',[12,24,-8]), ('position',[2,3,4]), ('scale',[1.2,0.8,1.1])]:
    near(actual[ch][0]['value'], want, ch)
    assert actual[ch][0]['time'] == 0.125, actual
assert scene.frame_current == 4 and abs(scene.frame_subframe-0.75)<1e-6
assert arm.animation_data.action == walk and arm.animation_data.action_slot == slot
near([v for row in arm.pose.bones['Child'].matrix for v in row],
     [v for row in before for v in row], 'pose restored')

# Bone rename/duplicate/add and cube duplication retain unique stable identities.
old_id = arm.data.bones['Child'].get('blockblend_id')
arm.data.bones['Child'].name = 'RenamedChild'
renamed = sm.serialize_mc_scene(scene)
assert next(b for b in renamed['bones'] if b['name']=='RenamedChild')['id'] == old_id
bpy.ops.object.mode_set(mode='EDIT')
eb = arm.data.edit_bones.new('AddedBone')
eb.head = (0,0,0)
eb.tail = (0,0.3,0)
eb.parent = arm.data.edit_bones['Parent']
bpy.ops.object.mode_set(mode='OBJECT')
added = sm.serialize_mc_scene(scene)
assert any(b['name']=='AddedBone' for b in added['bones'])
cube = next(o for o in scene.objects if o.type=='MESH')
duplicate = cube.copy()
duplicate.data = cube.data.copy()
scene.collection.objects.link(duplicate)
duplicate.location.x += 0.25
copies = sm.serialize_mc_scene(scene)
assert len(copies['cubes']) == 2
assert len({c['id'] for c in copies['cubes']}) == 2
# Continuous rotations must not collapse 720 degrees into a zero delta.
bpy.ops.object.mode_set(mode='EDIT')
spin_bone = arm.data.edit_bones.new('SpinBone')
spin_bone.head = (0,0,0)
spin_bone.tail = (0,0.3,0)
bpy.ops.object.mode_set(mode='OBJECT')
spin = animlib.create_managed_action(bpy.data, 'Spin')
arm.animation_data.action = spin
pb = arm.pose.bones['SpinBone']
pb.rotation_mode = 'XZY'
for frame, value in [(1,0), (31,720)]:
    import math
    pb.rotation_euler = (0,0,math.radians(value))
    pb.keyframe_insert('rotation_euler', frame=frame)
for fc in sm._anim_fcurves(spin, arm):
    for key in fc.keyframe_points: key.interpolation = 'LINEAR'
sp = sm.serialize_mc_scene(scene)
spin_id = next(b['id'] for b in sp['bones'] if b['name']=='SpinBone')
spin_anim = next(a for a in sp['animations'] if a['name']=='Spin')
near(spin_anim['bones'][spin_id]['rotation'][-1]['value'], [0,720,0], '720 degree rotation')
# Object-mode whole-rig transform must survive export/import in world space.
arm.animation_data.action = None
for pose in arm.pose.bones: pose.matrix_basis.identity()
arm.location = (0.3, -0.2, 0.5)
arm.rotation_euler = (0.2, -0.35, 0.4)
arm.scale = (1.5, 1.5, 1.5)
bpy.context.view_layer.update()
world_before = sorted(tuple(o.matrix_world @ v.co) for o in scene.objects if o.type=='MESH' for v in o.data.vertices)
transformed = sm.serialize_mc_scene(scene)
# Cache must not be mutated by uniform scale baking.
assert transformed == sm.serialize_mc_scene(scene)
faces = {face: {'uv':[1,2,4,6], 'rotation':90 if face=='north' else 0,
                 'enabled':face!='east'} for face in ('north','south','east','west','up','down')}
transformed['cubes'][0]['uv'] = faces
transformed['cubes'][0]['texture_size'] = [32,64]
transformed['cubes'][0]['visibility'] = False
copy_scene = bpy.data.scenes.new('Rig transform round trip')
bpy.context.window.scene = copy_scene
runner = jsonimport.GeometryImport(copy_scene, payload_to_geometry(transformed))
while not runner.done: runner.step(100)
bpy.context.view_layer.update()
world_after = sorted(tuple(o.matrix_world @ v.co) for o in copy_scene.objects if o.type=='MESH' for v in o.data.vertices)
assert len(world_before)==len(world_after)
for a,b in zip(world_after,world_before): near(a,b,'whole rig world-space round trip')
reexported = sm.serialize_mc_scene(copy_scene)
kept = next(c for c in reexported['cubes'] if c['id']==transformed['cubes'][0]['id'])
assert kept['uv']==faces, kept['uv']
assert kept['texture_size']==[32,64], kept['texture_size']
assert kept['visibility'] is False
bpy.context.window.scene = scene
arm.scale = (1,2,1)
bpy.context.view_layer.update()
try:
    sm.serialize_mc_scene(scene)
except ValueError as exc:
    assert '缩放' in str(exc)
else:
    raise AssertionError('nonuniform rig scale must not silently corrupt geometry')
arm.location = (0,0,0)
arm.rotation_euler = (0,0,0)
arm.scale = (1,1,1)
bpy.context.view_layer.update()

# Same scene keeps its identity across rename after property registration.
# Real timer register returns None, so the callback is the only valid handle.
from blender_addon import watcher, props
props.register()
watcher._timer = None
watcher._mark_dirty()
assert watcher._timer is watcher._timer_callback
assert bpy.app.timers.is_registered(watcher._timer)
watcher._mark_dirty()
watcher.stop()
assert not bpy.app.timers.is_registered(watcher._timer_callback)
sid = sm.serialize_mc_scene(scene)['scene_id']
scene.name = 'RenamedScene'
assert sm.serialize_mc_scene(scene)['scene_id'] == sid
# Optional artifacts for a separate live Blockbench test project.
if '--live-artifacts' in sys.argv:
    import json
    Path('/tmp/blockblend-live-payload.json').write_text(json.dumps(sm.serialize_mc_scene(scene)))
    scene.blockblend_enabled = False
    bpy.ops.wm.save_as_mainfile(filepath='/tmp/blockblend-sync-test.blend')
# File loading must re-register the watcher, without pushing a different project.
watcher.register()
bpy.ops.wm.read_factory_settings(use_empty=True)
assert watcher._on_depsgraph_update in bpy.app.handlers.depsgraph_update_post
assert watcher._on_load_post in bpy.app.handlers.load_post
assert bpy.app.timers.is_registered(watcher._on_vis_poll)
assert not bpy.context.scene.blockblend_enabled
watcher.unregister()
assert watcher._on_load_post not in bpy.app.handlers.load_post
print('CONFIRM SYNC REAL BLENDER REGRESSIONS PASSED')
