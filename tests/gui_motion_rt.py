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
        rows = np.where(counts > region.width*.36)[0]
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
    area.spaces.active.context = 'OBJECT'
    yield .5
    with c.temp_override(window=win, area=area, region=region):
        assert motion_ui.editing(c)
        assert bpy.ops.view2d.pan(deltay=-1200) == {'FINISHED'}
    yield .5
    y = selected_y(win, region)
    scale = c.preferences.system.ui_scale
    x = region.x + region.width*.38
    play_x = region.x + region.width - 46*scale
    print('PROPS ROW', x, y, play_x, scale, flush=True)
    bpy.types.UI_MT_button_context_menu.append(on_menu)
    yield from click(win, x, y - 20*scale, 'RIGHTMOUSE')
    yield .45
    bpy.types.UI_MT_button_context_menu.remove(on_menu)
    assert idle['id'] in seen, (seen, idle)
    yield from click(win, x, y, 'ESC')
    yield .3
    assert arm.animation_data.action == a
    yield from click(win, x, y - 20*scale)
    yield .45
    assert arm.animation_data.action == b
    with c.temp_override(window=win, area=area, region=region):
        assert ops.motion_loop(anim_id=walk['id'], mode='loop') == {'FINISHED'}
    scene.use_preview_range = True
    scene.frame_preview_start, scene.frame_preview_end = 4, 6
    yield from click(win, play_x, y)
    yield .65
    assert arm.animation_data.action == a and win.screen.is_animation_playing
    assert (scene.frame_start, scene.frame_end) == (1, 25)
    assert (scene.frame_preview_start, scene.frame_preview_end) == (1, 24)
    assert arm.data.pose_position == 'POSE'
    yield from click(win, play_x, y)
    yield .5
    assert not win.screen.is_animation_playing
    assert scene.use_preview_range and (scene.frame_preview_start, scene.frame_preview_end) == (4, 6)
    scene.use_preview_range = False
    with c.temp_override(window=win, area=area, region=region):
        assert ops.motion_speed(anim_id=walk['id'], factor=3) == {'FINISHED'}
        assert ops.motion_loop(anim_id=walk['id'], mode='hold') == {'FINISHED'}
        assert ops.motion_play(anim_id=walk['id']) == {'FINISHED'}
    yield .85
    assert not win.screen.is_animation_playing and scene.frame_current == scene.frame_end
    assert not scene.use_preview_range
    with c.temp_override(window=win, area=area, region=region):
        assert ops.open_action_editor() == {'FINISHED'}
    yield .6
    assert area.type == 'PROPERTIES' and area.spaces.active.context == 'OBJECT'
    editor = next(a for a in win.screen.areas if a.type == 'DOPESHEET_EDITOR' and a.spaces.active.mode == 'ACTION')
    assert editor.width >= view.width*.95
    assert not any(panel.bl_space_type in ('DOPESHEET_EDITOR', 'GRAPH_EDITOR')
                   for panel in bpy.types.Panel.__subclasses__() if panel.is_registered
                   and panel.__module__.startswith('blender_addon.'))
    with c.temp_override(window=win, area=area, region=region):
        editor.spaces.active.show_region_ui = False
        assert ops.open_action_editor() == {'FINISHED'}
        assert not editor.spaces.active.show_region_ui
        if c.mode == 'POSE':
            assert ops.motion_pose() == {'FINISHED'}
        assert ops.anim_new('INVOKE_DEFAULT') == {'RUNNING_MODAL'}
    yield .5
    yield from click(win, x, y, 'RET')
    yield .6
    assert len(animlib.entries(arm)) == 3
    assert animlib.current_action(arm).name == 'animation.demo.new'
    file = folder/'animations/extra.animation.json'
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
