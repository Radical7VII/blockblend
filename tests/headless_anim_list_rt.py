"""Real Blender animation list registration, filtering, selection and rename."""
import runpy
from pathlib import Path
from types import SimpleNamespace

ns = runpy.run_path(str(Path(__file__).with_name('headless_animation_length_rt.py')))
bpy, arm, scene = ns['bpy'], ns['arm'], ns['scene']
from blender_addon import animlib, serialize_mc, ui, watcher

ui.register()
try:
    unrelated = bpy.data.actions.new('Unrelated')
    items = animlib.entries(arm)
    actions = [animlib.entry_action(bpy.data, e) for e in items]
    flags, order = ui.BLOCKBLEND_UL_animations.filter_items(
        SimpleNamespace(bitflag_filter_item=1), bpy.context, bpy.data, 'actions')
    visible = sorted((i for i, flag in enumerate(flags) if flag), key=lambda i: order[i])
    assert [bpy.data.actions[i] for i in visible] == actions
    scene.blockblend_anim_list_index = bpy.data.actions.find(actions[1].name)
    assert animlib.current_action(arm) == actions[1]
    assert scene.blockblend_anim_list_index == bpy.data.actions.find(actions[1].name)
    scene.blockblend_anim_list_index = bpy.data.actions.find(unrelated.name)
    assert animlib.current_action(arm) == actions[1]
    # Inline editing targets the actual Action, including an inactive animation.
    old_id = actions[0]['blockblend_id']
    actions[0].name = 'Renamed from animation list'
    out = serialize_mc.serialize_mc_scene(scene)['animations']
    assert next(a for a in out if a['id'] == old_id)['name'] == actions[0].name
    assert animlib.current_action(arm) == actions[1]
finally:
    watcher.stop()
    ui.unregister()
assert not hasattr(bpy.types.Scene, 'blockblend_anim_list_index')
print('ANIMATION LIST REGISTER FILTER SELECT RENAME PASSED')
