"""Exercise Blender's own S, UV G and Action I in a disposable Blender 5.1 window.

blender --factory-startup --enable-event-simulate -p 16 50 1600 970 -P tests/gui_pixel_snap_rt.py
The test succeeds only if the console prints PASS. Never run in a working file.
"""
from pathlib import Path
import sys
import traceback

import bpy
from mathutils import Quaternion

if not {'--factory-startup', '--enable-event-simulate'}.issubset(sys.argv) or bpy.data.filepath:
    raise RuntimeError('Run in a fresh factory-startup process with event simulation')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
bpy.context.preferences.view.show_splash = False


def area(kind):
    return next(a for a in bpy.context.screen.areas if a.type == kind)


def region(a):
    return next(r for r in a.regions if r.type == 'WINDOW')


def override(a):
    return bpy.context.temp_override(area=a, region=region(a))


def center(a):
    r = region(a)
    return r.x + r.width//2, r.y + r.height//2


def send(key, x, y):
    win = bpy.context.window
    for value in (('NOTHING',) if key == 'MOUSEMOVE' else ('PRESS', 'RELEASE')):
        options = {'unicode': '2'} if value == 'PRESS' and key == 'TWO' else {}
        win.event_simulate(type=key, value=value, x=int(x), y=int(y), **options)


def flow():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.context.preferences.view.show_splash = False
    bpy.context.preferences.view.smooth_view = 0
    bpy.ops.preferences.addon_enable(module='blender_addon')
    yield .3
    from blender_addon import model_uv, native_export, pixel_snap, texture_canvas
    view = area('VIEW_3D')
    names = ('Four', 'Six', 'Body', 'Thirteen')
    widths = (4, 6, 8, 13)

    def cubes():
        return [bpy.data.objects[n] for n in names]

    def dimensions():
        return tuple(model_uv.dimensions(o)[0] for o in cubes())

    def offsets():
        return [model_uv.current_offset(o) for o in cubes()]

    def atlas_state():
        images = {texture_canvas.face_image(o) for o in cubes()}
        image, = images
        return tuple(image.size), bytes(image.packed_file.data)

    with override(view):
        bpy.ops.mesh.primitive_cube_add(size=.5)
        plain = bpy.context.object
        assert model_uv.is_loose(plain)
        view.spaces.active.show_region_ui = True
    yield .45
    sidebar = next(r for r in view.regions if r.type == 'UI')
    sidebar.active_panel_category = 'Item'
    yield .2
    with override(view):
        assert not pixel_snap._native_view(bpy.context)
    sidebar.active_panel_category = 'BlockBlend'
    yield .4
    with override(view):
        assert pixel_snap._native_view(bpy.context)
    x, y = center(view)
    x += 200
    for key in ('MOUSEMOVE', 'S', 'X'):
        send(key, x, y)
        yield .12
    send('MOUSEMOVE', x+40, y)
    yield .2
    assert model_uv.dimensions(plain)[0] == 10, model_uv.dimensions(plain)
    send('ESC', x+40, y)
    yield .25
    assert model_uv.dimensions(plain)[0] == 8 and 'blockblend_bb' not in plain
    view.spaces.active.show_region_ui = False
    yield .4
    with override(view):
        bpy.ops.object.delete()
        for n, width in zip(names, widths):
            bpy.ops.mesh.primitive_cube_add(size=.5, location=(0, 0, .25))
            bpy.context.object.name = n
            bpy.context.object.scale.x = width/8
        for o in cubes():
            o.select_set(True)
        bpy.context.view_layer.objects.active = bpy.data.objects['Body']
        bpy.ops.blockblend.texture_template(density='2')
        assert not bpy.data.armatures
        bpy.ops.mesh.primitive_cube_add(size=3/16, location=(0, 0, .25))
        ordinary = bpy.context.object
        for o in cubes():
            o.select_set(True)
        bpy.context.view_layer.objects.active = bpy.data.objects['Body']
        space = view.spaces.active
        space.region_3d.view_location = (0, 0, .25)
        space.region_3d.view_distance = 2.8
        space.region_3d.view_perspective = 'ORTHO'
        space.region_3d.view_rotation = Quaternion((.7071068, .7071068, 0, 0))
        settings = bpy.context.tool_settings
        assert not settings.use_snap
        bpy.ops.blockblend.native_grid(absolute=True)
        assert settings.snap_elements == {'GRID'} and settings.use_snap
        bpy.ops.blockblend.native_grid()
        assert settings.snap_elements == {'INCREMENT'} and settings.use_snap_translate
        assert not settings.use_snap_scale and space.overlay.grid_scale == 1/16
        bpy.ops.ed.undo_push(message='Before S')
    yield .3
    x, y = center(view)
    x += 200
    initial = offsets()
    initial_atlas = atlas_state()
    assert None not in initial
    for end in ('ESC', 'LEFTMOUSE'):
        for key in ('MOUSEMOVE', 'S', 'X'):
            send(key, x, y)
            yield .12
        send('MOUSEMOVE', x+40, y)
        yield .2
        assert abs(ordinary.scale.x - 1.2) < .01, ordinary.scale.x
        expected = (5, 7, 10, 16)
        assert dimensions() == expected, dimensions()
        assert None not in offsets()
        assert atlas_state() == initial_atlas
        send(end, x+40, y)
        yield .2
        if end == 'ESC':
            assert dimensions() == widths and offsets() == initial
            assert atlas_state() == initial_atlas
        else:
            assert dimensions() == expected and None not in offsets()
            grown = atlas_state()
            # The fourth net moves into a different row, so the outer
            # dimensions happen to be the same, but the pixels must change.
            assert grown[1] != initial_atlas[1]
            assert offsets() == [(30, 32), (0, 32), (0, 16), (0, 0)], offsets()
    with override(view):
        bpy.ops.ed.undo()
    yield .2
    assert dimensions() == widths and offsets() == initial
    assert atlas_state() == initial_atlas
    with override(view):
        bpy.ops.ed.redo()
    yield .2
    assert dimensions() == expected and None not in offsets()
    assert atlas_state() == grown
    print('S X 1.2, Esc, undo and redo', dimensions())
    scene = bpy.context.scene
    scene.blockblend_snap_dimensions = False
    for key in ('MOUSEMOVE', 'S', 'X'):
        send(key, x, y)
        yield .12
    send('MOUSEMOVE', x+34, y)
    yield .15
    assert any(not n.is_integer() for n in dimensions()), dimensions()
    send('ESC', x+34, y)
    yield .16
    assert dimensions() == expected
    scene.blockblend_snap_dimensions = True
    with override(view):
        bpy.ops.object.select_all(action='DESELECT')
        o = bpy.data.objects['Body']
        o.select_set(True)
        bpy.context.view_layer.objects.active = o
        # Start in an empty area of the atlas so moving the UVs stays in bounds.
        o.blockblend_uv_offset = (10, 36)
        assert bpy.ops.blockblend.open_uv() == {'FINISHED'}
    yield .3
    uv_area = area('IMAGE_EDITOR')
    space = uv_area.spaces.active
    assert space.uv_editor.pixel_round_mode == 'CORNER'
    assert space.uv_editor.grid_shape_source == 'PIXEL'
    with override(uv_area):
        bpy.ops.ed.undo_push(message='Before UV G')
    yield .2
    x, y = center(uv_area)
    view2d = region(uv_area).view2d
    texels = (view2d.view_to_region(1, 1)[0]-view2d.view_to_region(0, 0)[0])/space.image.size[0]
    delta = round(texels * 5.15)
    for end in ('ESC', 'LEFTMOUSE'):
        for key in ('MOUSEMOVE', 'G'):
            send(key, x, y)
            yield .12
        send('MOUSEMOVE', x+delta, y-delta)
        yield .15
        send(end, x+delta, y-delta)
        yield .15
    with override(uv_area):
        bpy.ops.ed.undo()
    yield .15
    with override(uv_area):
        bpy.ops.ed.redo()
    yield .15
    with override(view):
        bpy.ops.object.mode_set(mode='OBJECT')
    yield .2
    obj = bpy.data.objects['Body']
    assert model_uv.current_offset(obj) == (12.5, 38.5), model_uv.current_offset(obj)
    scene = bpy.context.scene
    data = native_export.snapshot(scene, cubes())
    result = next(c for c in data['cubes'] if c['name'] == 'Body')
    assert result['box_uv'] == [12.5, 38.5], result
    with override(view):
        bpy.ops.blockblend.open_uv()
    yield .2
    assert len([a for a in bpy.context.screen.areas if a.type == 'IMAGE_EDITOR']) == 1
    with override(view):
        bpy.ops.object.mode_set(mode='OBJECT')
        bpy.ops.mesh.primitive_cube_add(size=.5)
        obj = bpy.context.object
        obj.name = 'Single'
        bpy.ops.blockblend.texture_template(scope='SELECTED', density='1')
        bpy.ops.blockblend.open_uv()
        bpy.ops.object.mode_set(mode='OBJECT')
        view.spaces.active.region_3d.view_location = (0, 0, 0)
        bpy.ops.ed.undo_push(message='Before single resize')
    yield .3

    def pinned_size():
        single = bpy.data.objects['Single']
        image = texture_canvas.face_image(single)
        editor = area('IMAGE_EDITOR').spaces.active
        assert editor.image == image and editor.use_image_pin
        return tuple(image.size)

    assert pinned_size() == (32, 16)
    x, y = center(view)
    x += 140
    for key in ('MOUSEMOVE', 'S', 'X', 'TWO', 'RET'):
        send(key, x, y)
        yield .14
    yield .15
    assert pinned_size() == (48, 16), (pinned_size(), model_uv.dimensions(bpy.data.objects['Single']))
    for operation, target in ((bpy.ops.ed.undo, (32, 16)), (bpy.ops.ed.redo, (48, 16))):
        with override(view):
            operation()
        yield .25
        assert pinned_size() == target
    scene = bpy.context.scene
    count = len(bpy.data.images), len(bpy.data.materials)
    for side in (12, 11, 10, 9, 8):
        bpy.data.objects['Single'].blockblend_pixel_size = (side, 8, 8)
        assert pinned_size() == (2*(side+8), 16)
    assert (len(bpy.data.images), len(bpy.data.materials)) == count
    print('PASS: native S, compact texture, pinned UV editor, undo/redo, temporary image use')
    with override(view):
        bpy.ops.mesh.primitive_cube_add(size=.5)
        obj = bpy.context.object
    yield .25
    x, y = center(view)
    for frame, loc in ((1, 0), (25, .5)):
        scene.frame_set(frame)
        obj.location.x = loc
        send('MOUSEMOVE', x, y)
        yield .12
        send('I', x, y)
        yield .25
        assert obj.animation_data and obj.animation_data.action
    with override(view):
        assert bpy.ops.blockblend.open_action_editor() == {'FINISHED'}
    yield .35
    assert any(a.type == 'DOPESHEET_EDITOR' and a.spaces.active.mode == 'ACTION'
               for a in bpy.context.screen.areas)
    payload = native_export.snapshot(scene, [obj], animations=True)
    assert payload['animations'][0]['name'] == obj.animation_data.action.name
    assert not bpy.data.armatures and 'blockblend_bb' not in obj
    print('PASS: native resize, mixed selection, grid, UV G, undo, redo, export, editor reuse, I')


steps = flow()


def tick():
    try:
        return next(steps)
    except StopIteration:
        bpy.ops.wm.quit_blender()
    except Exception:
        traceback.print_exc()
        bpy.ops.wm.quit_blender()


bpy.app.timers.register(tick, first_interval=.4, persistent=True)
