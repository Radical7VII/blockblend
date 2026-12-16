"""Managing clips in Object Properties leaves native Action edits intact."""
import runpy
from pathlib import Path
from types import SimpleNamespace

ns = runpy.run_path(str(Path(__file__).with_name('headless_animation_length_rt.py')))
bpy, arm, scene = ns['bpy'], ns['arm'], ns['scene']
from blender_addon import animlib, serialize_mc, ui, watcher, motion_ui

ui.register()
motion_ui.register()
try:
    context = SimpleNamespace(scene=scene, object=arm, active_object=arm,
                              area=SimpleNamespace(type='PROPERTIES'),
                              space_data=SimpleNamespace(context='OBJECT'))
    assert motion_ui.BLOCKBLEND_PT_motion_library.poll(context)
    context.area.type = 'DOPESHEET_EDITOR'
    assert not motion_ui.BLOCKBLEND_PT_motion_library.poll(context)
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
    motion_ui.unregister()
    ui.unregister()
assert not motion_ui.BLOCKBLEND_PT_motion_library.is_registered
print('NATIVE ACTION EDITOR REGISTER SELECT RENAME PASSED')
