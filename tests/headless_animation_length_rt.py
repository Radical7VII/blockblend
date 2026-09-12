"""Blender --background --factory-startup --python-exit-code 1 --python this_file.py"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bpy
from blender_addon import animlib, jsonimport, props, serialize_mc, watcher
from blender_addon.loader import payload_to_geometry
bpy.ops.wm.read_factory_settings(use_empty=True)
props.register()
scene=bpy.context.scene
scene.render.fps=24
p=dict(protocol='blockblend',version=3,scene_id='duration-test',scale=16,
       bones=[dict(id='bb_root',name='bb_root',parent=None,pivot=[0,0,0],rotation=[0,0,0]),
              dict(id='b',name='Bone',parent='bb_root',pivot=[0,0,0],rotation=[0,0,0])],cubes=[],
       animations=[dict(id=n,name=n,loop='once',length=2,bones={'b':{'rotation':[
           dict(time=0,value=[0,0,0],interpolation='linear'),
           dict(time=1,value=[0,30,0],interpolation='linear')]}}) for n in ('Walk','Idle')])
r=jsonimport.GeometryImport(scene,payload_to_geometry(p),animations=p['animations'])
while not r.done:r.step(100)
arm=r.armature
assert animlib.activate(scene,arm,'Walk')
watcher._frame_range_changed(scene)
def lengths():return {a['id']:a['length'] for a in serialize_mc.serialize_mc_scene(scene)['animations']}
assert lengths()=={'Walk':2,'Idle':2},lengths()
scene.frame_end=97
watcher._frame_range_changed(scene)
assert lengths()=={'Walk':4,'Idle':2},lengths()
scene.frame_end=37
watcher._frame_range_changed(scene)
assert lengths()=={'Walk':1.5,'Idle':2},lengths()
a=arm.animation_data.action
a.use_frame_range=True
a.frame_start=1
a.frame_end=121
assert lengths()=={'Walk':5,'Idle':2},lengths()
a.frame_end=49
assert lengths()=={'Walk':2,'Idle':2},lengths()
# A metadata-only Action edit must schedule the normal confirm-gated send.
scene.blockblend_enabled=True
watcher._on_frame_poll()
watcher._dirty=False
a.frame_end=73
watcher._on_frame_poll()
assert watcher._dirty and watcher._anim_dirty
assert lengths()=={'Walk':3,'Idle':2},lengths()
watcher.stop()
print('ANIMATION DURATION REAL BLENDER PASSED')
