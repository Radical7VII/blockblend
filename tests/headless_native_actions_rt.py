"""Real Blender native Action data-block workflow regression."""
import runpy
from tempfile import TemporaryDirectory
from pathlib import Path
ns = runpy.run_path(str(Path(__file__).with_name('headless_animation_length_rt.py')))
bpy, arm, scene = ns['bpy'], ns['arm'], ns['scene']
from blender_addon import serialize_mc, animlib, watcher

def export(): return {a['id']:a for a in serialize_mc.serialize_mc_scene(scene)['animations']}
original=arm.animation_data.action
original_id=original['blockblend_id']
copy=original.copy()
arm.animation_data.action=copy
out=export()
assert copy['blockblend_id']!=original_id
assert len(out)==3 and original_id in out
assert out[original_id]['name']==original.name
copy_id=copy['blockblend_id']
copy.name='Native renamed copy'
out=export()
assert len(out)==3 and out[copy_id]['name']=='Native renamed copy'
assert next(e for e in animlib.entries(arm) if e['id']==copy_id)['name']==copy.name
# An empty Action should be adopted before the first keyframe.
new=bpy.data.actions.new('Native empty Action')
arm.animation_data.action=new
out=export()
assert len(out)==4 and out[new['blockblend_id']]['bones']=={}
# Native unlink does not mean delete the saved library animation.
arm.animation_data.action=None
assert len(export())==4
watcher._on_frame_poll()
watcher._dirty=False
arm.animation_data.action=original
watcher._on_frame_poll()
assert watcher._dirty, "native Action binding changes must trigger sync without keyframe edits"
watcher.stop()
assert len(export())==4
assert original['blockblend_id']==original_id
# Models imported without any animation need the same native workflow.
empty_scene=bpy.data.scenes.new('Native actions on empty library')
bpy.context.window.scene=empty_scene
p=dict(ns['p'], animations=[])
r=ns['jsonimport'].GeometryImport(empty_scene, ns['payload_to_geometry'](p))
while not r.done:r.step(100)
empty_arm=r.armature
empty_arm.animation_data_create()
empty_action=bpy.data.actions.new('First native Action')
empty_arm.animation_data.action=empty_action
first=serialize_mc.serialize_mc_scene(empty_scene)['animations']
assert len(first)==1 and first[0]['name']==empty_action.name
first_id=first[0]['id']
empty_action.name='First native renamed'
assert serialize_mc.serialize_mc_scene(empty_scene)['animations'][0]['id']==first_id
print('NATIVE ACTION CREATE COPY RENAME UNLINK PASSED')

assert all(a.use_fake_user for a in (original, copy, new, empty_action))
empty_action.use_frame_range = True
empty_action.frame_start = 3
empty_action.frame_end = 61
empty_action.use_cyclic = True
first = serialize_mc.serialize_mc_scene(empty_scene)['animations'][0]
entry = animlib.entry_for_id(empty_arm, first_id)
assert entry['loop'] == first['loop'] == empty_action['blockblend_loop'] == 'loop'
assert (entry['frame_start'], entry['frame_end']) == (3, 61)
empty_action.use_cyclic = False
assert serialize_mc.serialize_mc_scene(empty_scene)['animations'][0]['loop'] == 'once'
animlib.set_entry_loop(empty_arm, first_id, 'hold', bpy.data)
assert serialize_mc.serialize_mc_scene(empty_scene)['animations'][0]['loop'] == 'hold'
empty_arm.animation_data.action = None
assert len(serialize_mc.serialize_mc_scene(empty_scene)['animations']) == 1
bpy.data.actions.remove(empty_action, do_unlink=True)
assert serialize_mc.serialize_mc_scene(empty_scene)['animations'] == []
assert animlib.entry_for_id(empty_arm, first_id) is None
print('NATIVE ACTION FAKE USER / CYCLIC / RANGE / DELETE PASSED')

# Save after native unlink to verify that the inactive Actions survive a .blend write.
with TemporaryDirectory() as tmp:
    blend = str(Path(tmp) / "native-library.blend")
    bpy.ops.wm.save_as_mainfile(filepath=blend, copy=True)
    with bpy.data.libraries.load(blend) as (source, _):
        assert {original.name, copy.name, new.name}.issubset(source.actions)
print('NATIVE UNLINKED ACTIONS SURVIVE SAVE')
