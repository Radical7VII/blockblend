"""blender --factory-startup --enable-event-simulate -p 50 50 1370 840 -P tests/gui_workspace_editor_rt.py

Run in a disposable Blender process. Check for WORKSPACE EDITOR PASS.
"""
from pathlib import Path
import json
import sys
import tempfile
import traceback
from types import SimpleNamespace
from unittest.mock import patch
import bpy
from bpy_extras.view3d_utils import location_3d_to_region_2d

if not {'--factory-startup', '--enable-event-simulate'}.issubset(sys.argv) or bpy.data.filepath:
    raise RuntimeError('Run in a fresh factory-startup process with event simulation')
sys.path.insert(0, str(Path(__file__).resolve().parent))
from headless_workspace_assets_rt import fixture, blender_addon, workspace_editor as editor

bpy.context.preferences.view.show_splash = False
blender_addon.register()
tmp = tempfile.TemporaryDirectory()


def regions():
    window = bpy.context.window_manager.windows[0]
    area = next(a for a in window.screen.areas if a.ui_type == editor.TYPE)
    region = next(r for r in area.regions if r.type == 'WINDOW')
    state = editor._views[area.spaces.active.as_pointer()]
    return window, area, region, state


def send(event, values, ctrl=False, index=2):
    window, area, region, state = regions()
    _, x, y = next(t for t in state.tiles() if t[0] == index)
    scale = bpy.context.preferences.system.ui_scale
    cy = min(state.height-12, max(12, y+state.step/2))
    coords = dict(x=region.x + int((x+state.pitch/2)*scale), y=region.y + int(cy*scale))
    window.event_simulate(type='MOUSEMOVE', value='NOTHING', **coords)
    for value in values:
        window.event_simulate(type=event, value=value, ctrl=ctrl, **coords)


def check_directory_picker(alternative):
    window, area, region, state = regions()
    scene = window.scene
    original = scene.blockblend_directory
    scene.blockblend_model_search = 'test13'
    scale = bpy.context.preferences.system.ui_scale
    arrow, refresh = state.left-37, state.left-18

    def send_at(event, value, x=arrow, y=18):
        window.event_simulate(type=event, value=value, x=region.x+round(x*scale),
                              y=region.y+region.height-round(y*scale))

    def click(x, y=18):
        send_at('MOUSEMOVE', 'NOTHING', x, y)
        send_at('LEFTMOUSE', 'PRESS', x, y)
        send_at('LEFTMOUSE', 'RELEASE', x, y)

    # Never let the button-up event that opens the menu choose a directory.
    source = editor.ui.workspace
    with patch.object(source, 'scan', wraps=source.scan) as scan:
        yield .25
        click(65)
        yield .4
        send_at('ESC', 'PRESS', 65)
        send_at('ESC', 'RELEASE', 65)
        yield .25
        send_at('LEFTMOUSE', 'PRESS', refresh)
        send_at('LEFTMOUSE', 'RELEASE', arrow)
        yield .25
        assert bpy.ops.blockblend.asset_directory(directory=original+'/') == {'FINISHED'}
        assert scene.blockblend_model_search == 'test13'
        assert scene.blockblend_directory == original
        scan.assert_not_called()

        send_at('MOUSEMOVE', 'NOTHING')
        send_at('LEFTMOUSE', 'PRESS')
        yield .3
        send_at('LEFTMOUSE', 'RELEASE')
        yield .65
        scan.assert_not_called()
        assert scene.blockblend_model_search == 'test13'
        # A separate click on the second row must still reach the open menu.
        click(arrow-16, 38)
        yield .5
        scan.assert_called_once_with(alternative.resolve())
        assert scene.blockblend_directory == str(alternative)
        assert len(scene.blockblend_models) == 1
        click(refresh)
        yield .5
        assert scan.call_count == 2
        with bpy.context.temp_override(window=window, area=area, region=region):
            assert bpy.ops.blockblend.asset_directory('INVOKE_DEFAULT') == {'RUNNING_MODAL'}
        yield .9
        picker, browser = next((w, a) for w in bpy.context.window_manager.windows
                               for a in w.screen.areas if a.type == 'FILE_BROWSER')
        with bpy.context.temp_override(window=picker, area=browser,
                                       region=next(r for r in browser.regions if r.type == 'WINDOW')):
            bpy.ops.file.cancel()
        yield .4
        assert scan.call_count == 2 and scene.blockblend_directory == str(alternative)
    print('DIRECTORY PICKER PASS')


def run():
    window = bpy.context.window_manager.windows[0]
    libraries = list(bpy.context.preferences.filepaths.asset_libraries.keys())
    area = next(a for a in window.screen.areas if a.type == 'VIEW_3D')
    with bpy.context.temp_override(window=window, area=area):
        path, texture, animation = fixture(Path(tmp.name))
        originals = [p.read_bytes() for p in (path, texture, animation)]
        for idx in range(32):
            path.with_name(f'test{idx}.geo.json').write_bytes(path.read_bytes())
        bpy.context.scene.blockblend_directory = tmp.name
        assert bpy.ops.blockblend.asset_browser('INVOKE_DEFAULT') == {'FINISHED'}
    yield 1.5
    window, area, region, state = regions()
    scene = bpy.context.scene
    assert list(bpy.context.preferences.filepaths.asset_libraries.keys()) == libraries
    assert area.type == 'NODE_EDITOR' and area.ui_type == 'BlockBlendAssetTree'
    before = state.size, state.columns
    assert state.left == 240 and state.catalog.counts['entity'] == 33
    send('WHEELDOWNMOUSE', ['PRESS'])
    yield .4
    assert state.scroll > 0 and state.size == before[0], state.scroll
    send('WHEELUPMOUSE', ['PRESS'])
    yield .4
    send('WHEELDOWNMOUSE', ['PRESS']*4, ctrl=True)
    yield .7
    assert state.size < before[0] and state.columns > before[1], (state.size, state.columns, before)
    reduced = state.size
    send('WHEELUPMOUSE', ['PRESS'], ctrl=True)
    yield .5
    assert state.size > reduced
    send('T', ['PRESS', 'RELEASE'])
    yield .35
    assert not state.left and not scene.blockblend_show_catalog
    send('T', ['PRESS', 'RELEASE'])
    yield .35
    assert state.left == 240
    _, _, _, bottom = next(item for item in state.catalog_rows() if item[0] == 'entity')
    for e, v in (('MOUSEMOVE', 'NOTHING'), ('LEFTMOUSE', 'PRESS'), ('LEFTMOUSE', 'RELEASE')):
        window.event_simulate(type=e, value=v, x=region.x+76, y=region.y+int(bottom+11))
    yield .3
    assert scene.blockblend_asset_catalog == 'entity'
    # Drag the divider, without changing the current directory or selection.
    scale = bpy.context.preferences.system.ui_scale
    for event, value, x in [('MOUSEMOVE', 'NOTHING', 240), ('LEFTMOUSE', 'PRESS', 240),
                            ('MOUSEMOVE', 'NOTHING', 184), ('LEFTMOUSE', 'RELEASE', 184)]:
        window.event_simulate(type=event, value=value, x=region.x+round(x*scale), y=region.y+60)
    yield .35
    assert abs(state.left-184) <= 1 and scene.blockblend_asset_catalog == 'entity', state.left
    scene.blockblend_catalog_width = 240
    scene.blockblend_model_search = 'test13'
    yield .35
    assert len(state.indices) == 1 and state.catalog.labels[state.indices[0]] == 'test13'
    jobs = editor.workspace_thumbs._jobs
    shown = jobs.pages[area.spaces.active.as_pointer()]
    assert len(shown) == 1 and 'test13.geo.json' in shown[0][1]
    assert jobs.ready[shown[0]] is not None and not jobs.pending
    scene.blockblend_model_search = 'no matching model'
    yield .25
    assert not jobs.pages and not jobs.pending
    scene.blockblend_model_search = ''
    scene.blockblend_asset_display = 'LIST'
    yield .35
    assert state.columns == 1 and len(state.indices) == 33
    send('LEFTMOUSE', ['PRESS', 'RELEASE'], index=1)
    yield .2
    send('LEFTMOUSE', ['PRESS', 'RELEASE'], ctrl=True, index=2)
    yield .25
    assert state.selected == {1, 2}, state.selected
    scene.blockblend_asset_display = 'GRID'
    yield .3
    send('N', ['PRESS', 'RELEASE'])
    yield .8
    sidebar = next(r for r in area.regions if r.type == 'UI')
    assert sidebar.width > 1 and sidebar.active_panel_category == '资产'
    with bpy.context.temp_override(window=window, area=area, region=region):
        bpy.context.scene.blockblend_asset_size = 110
        bpy.context.scene.blockblend_asset_checker = True
    yield .4
    assert state.size == 110
    send('LEFTMOUSE', ['PRESS', 'RELEASE'])
    yield .6
    assert bpy.context.scene.blockblend_model_index == 2
    send('RIGHT_ARROW', ['PRESS', 'RELEASE'])
    yield .4
    assert bpy.context.scene.blockblend_model_index == 3
    viewport = next(a for a in window.screen.areas if a.type == 'VIEW_3D')
    target = next(r for r in viewport.regions if r.type == 'WINDOW')
    pos = dict(x=target.x + int(target.width * .68), y=target.y + int(target.height * .43))
    scene = bpy.context.scene
    for cancel in (True, False):
        send('LEFTMOUSE', ['PRESS'], index=0)
        window.event_simulate(type='MOUSEMOVE', value='NOTHING', **pos)
        yield .4
        assert editor._drag is not None
        if cancel:
            window.event_simulate(type='ESC', value='PRESS', **pos)
            window.event_simulate(type='ESC', value='RELEASE', **pos)
        window.event_simulate(type='LEFTMOUSE', value='RELEASE', **pos)
        yield .8
        assert editor._drag is None
        if cancel:
            assert scene.blockblend_active_armature is None
    arm = scene.blockblend_active_armature
    assert arm and arm.location.length > .1 and abs(arm.location.z) < 1.e-4
    coords = location_3d_to_region_2d(target, viewport.spaces.active.region_3d, arm.location)
    assert abs(coords.x + target.x - pos['x']) < 2 and abs(coords.y + target.y - pos['y']) < 2
    assert arm.animation_data.action and len(bpy.data.actions) >= 2
    mesh = next(o for o in arm.children if o.type == 'MESH')
    assert any(n.type == 'TEX_IMAGE' and n.image for n in mesh.active_material.node_tree.nodes)
    assert bpy.ops.blockblend.save_workspace_model() == {'FINISHED'}
    for p, raw in zip((path, texture, animation), originals):
        assert p.read_bytes() == raw, (p.name, p.read_bytes()[:1500])
    mesh.location.x += .25
    assert bpy.ops.blockblend.save_workspace_model() == {'FINISHED'}
    model = json.loads(path.read_bytes())['minecraft:geometry'][0]
    assert len(model['bones']) == 1 and model['bones'][0]['pivot'] == [0, 0, 0]
    x, y, z = model['bones'][0]['cubes'][0]['origin']
    assert abs(abs(x) - 4) < 1.e-4 and abs(y) + abs(z) < 1.e-4, (x, y, z)
    assert texture.read_bytes() == originals[1] and animation.read_bytes() == originals[2]
    print('VIEWPORT DROP PASS', tuple(arm.location))
    send('LEFTMOUSE', ['PRESS', 'RELEASE', 'PRESS', 'RELEASE'])
    yield 1.5
    assert bpy.context.scene.blockblend_active_armature != arm
    assert bpy.context.scene.blockblend_model_index == 2
    # Switch the Editor Type manually in a new scene, without running the
    # split operator. The original scene's directory must take precedence.
    area.type = 'VIEW_3D'
    project = bpy.data.scenes.new('Default Directory')
    directory = Path(tmp.name) / 'separate'
    fixture(directory)
    old_prefs = editor._prefs
    editor._prefs = lambda: SimpleNamespace(workspace_directory=str(directory))
    try:
        window.scene = project
        area.ui_type = editor.TYPE
        yield 1.0
        assert project.blockblend_directory == str(directory)
        assert len(project.blockblend_models) == 1
        assert regions()[3].catalog.counts['entity'] == 1
        window.scene = scene
        yield .8
        assert scene.blockblend_directory == tmp.name
        assert regions()[3].catalog.counts['entity'] == 33
        assert list(bpy.context.preferences.filepaths.asset_libraries.keys()) == libraries
        yield from check_directory_picker(directory)
    finally:
        editor._prefs = old_prefs
    print('DIRECT EDITOR PASS')
    print('WORKSPACE EDITOR PASS', before, state.columns)


steps = run()


def tick():
    try:
        return next(steps)
    except StopIteration:
        pass
    except Exception:
        traceback.print_exc()
        print('WORKSPACE EDITOR FAILED')
    tmp.cleanup()
    bpy.ops.wm.quit_blender()


bpy.app.timers.register(tick, first_interval=1)
