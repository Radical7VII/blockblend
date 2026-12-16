"""blender --factory-startup --enable-event-simulate -noaudio -p 60 60 1560 980 -P tests/gui_motion_rt.py"""
from pathlib import Path
import sys
import tempfile
import traceback

import bpy
import numpy as np

if not {'--factory-startup', '--enable-event-simulate'}.issubset(sys.argv) or bpy.data.filepath:
    raise RuntimeError('Use a disposable Blender process with event simulation')
sys.path.insert(0, str(Path(__file__).resolve().parent))
from headless_workspace_assets_rt import fixture, write, blender_addon
from blender_addon import animlib, motion_files, motion_ui

bpy.context.preferences.view.show_splash = False
blender_addon.register()
tmp = tempfile.TemporaryDirectory()
ops = bpy.ops.blockblend
seen = []


def on_menu(self, context):
    seen.append(motion_ui._row_id(context))


def click(window, x, y, event='LEFTMOUSE'):
    coords = dict(x=round(x), y=round(y))
    window.event_simulate(type='MOUSEMOVE', value='NOTHING', **coords)
    # Wait for the native button hover state before dispatching the press.
    yield .2
    for value in ('PRESS', 'RELEASE'):
        window.event_simulate(type=event, value=value, **coords)


def press_key(window, x, y, key):
    coords = dict(x=round(x), y=round(y))
    window.event_simulate(type='MOUSEMOVE', value='NOTHING', **coords)
    yield .15
    for value in ('PRESS', 'RELEASE'):
        window.event_simulate(type=key, value=value, **coords)


def selected_y(window, region):
    # The width and vertical offset of the native panel differ between versions.
    # Locate the wide blue active-row button in a factory dark theme.
    file = str(Path(tmp.name)/'properties.png')
    with bpy.context.temp_override(window=window):
        bpy.ops.screen.screenshot(filepath=file)
    image = bpy.data.images.load(file, check_existing=False)
    try:
        rgba = np.empty(len(image.pixels), dtype=np.float32)
        image.pixels.foreach_get(rgba)
        pixels = rgba.reshape(image.size[1], image.size[0], 4)
        roi = pixels[region.y:region.y+region.height, region.x:region.x+region.width]
        red, green, blue = roi[:, :, 0], roi[:, :, 1], roi[:, :, 2]
        counts = ((blue > green*1.32) & (green > red*1.25) & (blue > .22)).sum(axis=1)
        rows = np.where(counts > region.width*.32)[0]
        assert len(rows) > 3, (counts.max(), region.width, region.height)
        return region.y + round(float(np.median(rows)))
    finally:
        bpy.data.images.remove(image)


def run():
    c = bpy.context
    win = c.window_manager.windows[0]
    scene = c.scene
    view = next(a for a in win.screen.areas if a.type == 'VIEW_3D')
    area = next(a for a in win.screen.areas if a.type == 'PROPERTIES')
    region = next(r for r in area.regions if r.type == 'WINDOW')
    folder = Path(tmp.name) / 'rp'
    geo, tex, path = fixture(folder)
    source = [p.read_bytes() for p in (geo, tex, path)]
    with c.temp_override(window=win, area=view, region=next(r for r in view.regions if r.type == 'WINDOW')):
        scene.blockblend_directory = str(folder)
        assert ops.scan_models() == ops.open_workspace_model(index=0) == {'FINISHED'}
    yield .8
    arm = scene.blockblend_active_armature
    (walk, a), (idle, b) = animlib.action_entries(bpy.data, arm)

    # Selecting a child cube in Object Mode still shows the rig's animation UIList.
    cube = next(obj for obj in arm.children if obj.type == 'MESH')
    for obj in c.selected_objects:
        obj.select_set(False)
    cube.select_set(True)
    c.view_layer.objects.active = cube
    area.spaces.active.context = 'OBJECT'
    yield .5
    with c.temp_override(window=win, area=area, region=region):
        assert motion_ui._owner(c) == arm
        assert motion_ui.BLOCKBLEND_PT_motion_library.poll(c)
        assert bpy.ops.view2d.pan(deltay=-1200) == {'FINISHED'}
    yield .5

    y = selected_y(win, region)
    scale = c.preferences.system.ui_scale
    x = region.x + region.width * .38
    view_cx = view.x + view.width * .5
    view_cy = view.y + view.height * .5
    print('PROPS UILIST ROW', x, y, scale, flush=True)

    # Right-clicking an inactive UIList row opens its context menu without switching mode.
    bpy.types.UI_MT_button_context_menu.append(on_menu)
    yield from click(win, x, y - 20 * scale, 'RIGHTMOUSE')
    yield .45
    bpy.types.UI_MT_button_context_menu.remove(on_menu)
    assert idle['id'] in seen, (seen, idle)
    yield from click(win, x, y, 'ESC')
    yield .3
    assert arm.animation_data.action == a
    assert c.mode == 'OBJECT' and c.active_object == cube

    # Left-clicking a UIList row activates that animation AND enters Pose Mode on the rig.
    yield from click(win, x, y - 20 * scale)
    yield .5
    assert arm.animation_data.action == b
    assert c.mode == 'POSE' and c.active_object == arm and arm.data.pose_position == 'POSE'

    # Re-locate active row (idle) after switching from Cube to Armature, then right-click active & click back to walk.
    idle_y = selected_y(win, region)
    seen.clear()
    bpy.types.UI_MT_button_context_menu.append(on_menu)
    yield from click(win, x, idle_y, 'RIGHTMOUSE')
    yield .45
    bpy.types.UI_MT_button_context_menu.remove(on_menu)
    assert idle['id'] in seen, (seen, idle)
    yield from click(win, x, idle_y, 'ESC')
    yield .3
    yield from click(win, x, idle_y + 20 * scale)
    yield .4
    assert arm.animation_data.action == a

    # Native Spacebar playback: loop mode skips closing duplicate frame (end - 1) and restores range.
    with c.temp_override(window=win, area=area, region=region):
        assert ops.motion_loop(anim_id=walk['id'], mode='loop') == {'FINISHED'}
    scene.use_preview_range = False
    yield from press_key(win, view_cx, view_cy, 'SPACE')
    yield .55
    assert arm.animation_data.action == a and win.screen.is_animation_playing
    assert (scene.frame_start, scene.frame_end) == (1, 25)
    assert scene.use_preview_range and (scene.frame_preview_start, scene.frame_preview_end) == (1, 24)
    assert arm.data.pose_position == 'POSE'
    yield from press_key(win, view_cx, view_cy, 'SPACE')
    yield .45
    assert not win.screen.is_animation_playing
    assert not scene.use_preview_range

    # User-defined Blender preview range is respected on Spacebar playback.
    scene.use_preview_range = True
    scene.frame_preview_start, scene.frame_preview_end = 4, 6
    yield from press_key(win, view_cx, view_cy, 'SPACE')
    yield .45
    assert win.screen.is_animation_playing
    assert (scene.frame_preview_start, scene.frame_preview_end) == (4, 6)
    yield from press_key(win, view_cx, view_cy, 'SPACE')
    yield .4
    assert not win.screen.is_animation_playing
    assert scene.use_preview_range and (scene.frame_preview_start, scene.frame_preview_end) == (4, 6)
    scene.use_preview_range = False

    # Native Spacebar playback: hold stops at end frame and auto-rewinds on next Spacebar press.
    with c.temp_override(window=win, area=area, region=region):
        assert ops.motion_speed(anim_id=walk['id'], factor=3) == {'FINISHED'}
        assert ops.motion_loop(anim_id=walk['id'], mode='hold') == {'FINISHED'}
    scene.frame_set(scene.frame_start)
    yield from press_key(win, view_cx, view_cy, 'SPACE')
    yield .85
    assert not win.screen.is_animation_playing and scene.frame_current == scene.frame_end
    yield from press_key(win, view_cx, view_cy, 'SPACE')
    yield .25
    assert win.screen.is_animation_playing
    yield from press_key(win, view_cx, view_cy, 'SPACE')
    yield .35
    assert not win.screen.is_animation_playing

    # Native Spacebar playback: once stops and rewinds to start frame.
    with c.temp_override(window=win, area=area, region=region):
        assert ops.motion_loop(anim_id=walk['id'], mode='once') == {'FINISHED'}
    scene.frame_set(scene.frame_start)
    yield from press_key(win, view_cx, view_cy, 'SPACE')
    yield .85
    assert not win.screen.is_animation_playing and scene.frame_current == scene.frame_start

    # Opening Action Editor still leaves native editors free of custom addon panels.
    with c.temp_override(window=win, area=area, region=region):
        assert ops.open_action_editor() == {'FINISHED'}
    yield .6
    assert area.type == 'PROPERTIES' and area.spaces.active.context == 'OBJECT'
    editor = next(a for a in win.screen.areas if a.type == 'DOPESHEET_EDITOR' and a.spaces.active.mode == 'ACTION')
    assert editor.width >= view.width * .95
    assert not any(panel.bl_space_type in ('DOPESHEET_EDITOR', 'GRAPH_EDITOR')
                   for panel in bpy.types.Panel.__subclasses__() if panel.is_registered
                   and panel.__module__.startswith('blender_addon.'))
    with c.temp_override(window=win, area=area, region=region):
        if c.mode == 'POSE':
            bpy.ops.object.mode_set(mode='OBJECT')
        assert ops.anim_new('INVOKE_DEFAULT') == {'RUNNING_MODAL'}
    yield .5
    yield from click(win, x, y, 'RET')
    yield .6
    assert len(animlib.entries(arm)) == 3
    assert animlib.current_action(arm).name == 'animation.demo.new'
    file = folder / 'animations/extra.animation.json'
    write(file, {'animations': {'animation.test.spin': dict(bones={'body': dict(rotation=[10, 0, 0])})}})
    with c.temp_override(window=win, area=area, region=region):
        assert ops.import_animation(filepath=str(file)) == {'RUNNING_MODAL'}
    yield 1
    assert ('animations/extra.animation.json', 'animation.test.spin') in motion_files.sources(arm).values()
    assert [p.read_bytes() for p in (geo, tex, path)] == source
    print('OBJECT PROPERTIES MOTION PASS', bpy.app.version_string)


steps = run()


def tick():
    try:
        return next(steps)
    except StopIteration:
        pass
    except Exception:
        traceback.print_exc()
        print('OBJECT PROPERTIES MOTION FAILED')
    tmp.cleanup()
    bpy.ops.wm.quit_blender()


bpy.app.timers.register(tick, first_interval=1)
