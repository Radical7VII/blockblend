"""Native Action Editor replaces the View3D animation list."""
import runpy
from pathlib import Path
from types import SimpleNamespace

ns = runpy.run_path(str(Path(__file__).with_name('headless_animation_length_rt.py')))
bpy, arm, scene = ns['bpy'], ns['arm'], ns['scene']
from blender_addon import animlib, serialize_mc, ui, watcher

ui.register()
try:
    context = SimpleNamespace(scene=scene, space_data=SimpleNamespace(mode='ACTION'))
    assert ui.BLOCKBLEND_PT_action_editor.poll(context)
    context.space_data.mode = 'DOPESHEET'
    assert not ui.BLOCKBLEND_PT_action_editor.poll(context)
    assert not hasattr(bpy.types.Scene, 'blockblend_anim_list_index')
    actions = [animlib.entry_action(bpy.data, entry) for entry in animlib.entries(arm)]
    arm.animation_data.action = actions[1]
    assert animlib.current_action(arm) == actions[1]
    old_id = actions[0]['blockblend_id']
    actions[0].name = 'Renamed from native Action Editor'
    out = serialize_mc.serialize_mc_scene(scene)['animations']
    assert next(a for a in out if a['id'] == old_id)['name'] == actions[0].name
    assert animlib.current_action(arm) == actions[1]
finally:
    watcher.stop()
    ui.unregister()
assert not ui.BLOCKBLEND_PT_action_editor.is_registered
print('NATIVE ACTION EDITOR REGISTER SELECT RENAME PASSED')
