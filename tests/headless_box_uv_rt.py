"""Real Blender integration test for the native UV layer, atlas and signed edits."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blender_addon
from blender_addon import (asset_io, bedrock_uv, exporter_geo, jsonimport, model_uv, texture_canvas,
                           texture_template)

bpy.ops.wm.read_factory_settings(use_empty=True)
blender_addon.register()


def run(root):
    scene = bpy.context.scene
    arm, _ = jsonimport.import_geometry(scene, {
        'description': {'identifier': 'geometry.Pixel', 'texture_width': 32, 'texture_height': 32},
        'bones': [{'name': 'root', 'pivot': [0, 0, 0]}]})
    scene.blockblend_active_armature = arm
    assert bpy.ops.blockblend.add_cube(name='Body', size_x=8, size_y=8, size_z=8) == {'FINISHED'}
    body = bpy.context.object
    assert model_uv.current_offset(body) == (0, 0)
    assert bpy.ops.blockblend.add_cube(name='Tiny', size_x=.5) == {'FINISHED'}
    tiny = bpy.context.object
    tiny.blockblend_pixel_size = (.5, 3.4, 4)
    assert model_uv.dimensions(tiny) == (.5, 3, 4)
    assert bpy.ops.blockblend.texture_template(density='2', padding=True, sizing='POWER') == {'FINISHED'}
    image = texture_canvas.face_image(body)
    assert image.packed_file and texture_canvas.face_image(tiny) == image
    tex = model_uv.resolution(body)
    assert tuple(image.size) == tuple(2*v for v in tex)
    assert model_uv.current_offset(tiny) is None
    assert model_uv.current_offset(body) == (0, 0)
    assert texture_canvas.texture_node(body.active_material).interpolation == 'Closest'
    start = texture_canvas.read(image)
    rebuilt = texture_template.plan(arm, [body, tiny], density=2, padding=True, power=True)
    np.testing.assert_array_equal(rebuilt.pixels, start)
    # An unreferenced pixel drawn in the native image editor must survive APPEND.
    start[-1, -1] = [255, 72, 1, 255]
    texture_canvas.write(image, start)
    assert bpy.ops.blockblend.add_cube(name='Big', size_x=36) == {'FINISHED'}
    big = bpy.context.object
    assert bpy.ops.blockblend.texture_template(scope='APPEND', sizing='POWER') == {'FINISHED'}
    atlas = texture_canvas.face_image(big)
    assert atlas != image and texture_canvas.face_image(body) == atlas
    assert atlas.size[0] > image.size[0]
    pixels = texture_canvas.read(atlas)
    np.testing.assert_array_equal(pixels[:start.shape[0], :start.shape[1]][start[:, :, 3] > 0],
                                  start[start[:, :, 3] > 0])
    np.testing.assert_array_equal(texture_canvas.read(image), start)
    assert model_uv.current_offset(body) == (0, 0)
    assert model_uv.current_offset(big) is not None

    def snapshot():
        bpy.context.view_layer.update()
        return {cube['name']: cube for cube in exporter_geo.snapshot(scene, arm)['cubes']}

    # Rotating small boxes can turn 5 into 4.9999997 after decomposition.
    # Blockbench floors the result, so even a sub-micro-pixel error matters.
    # This fixture exercises manual UV motion over a fixed, already painted atlas.
    scene.blockblend_fit_atlas = False
    big.blockblend_pixel_size = (5, 2, 3)
    big.rotation_euler.y = np.deg2rad(-25)
    assert snapshot()[big.name]['size'] == [5, 2, 3]
    body.blockblend_uv_offset = (10, 50)
    body.blockblend_cube_mirror = True
    assert model_uv.current_offset(body) == (10, 50)
    scene.blockblend_grid_step = '0.5'
    body.blockblend_pixel_size = (9.3, 8, 8)
    assert model_uv.dimensions(body) == (9.5, 8, 8)
    assert model_uv.current_offset(body) == (9, 50)
    scene.blockblend_snap_dimensions = False
    body.blockblend_pixel_size = (9.25, 8, 8)
    assert model_uv.dimensions(body)[0] == 9.25
    body.blockblend_pixel_size = (8, 8, 8)
    body.blockblend_uv_offset = (10, 50)
    scene.blockblend_snap_dimensions = True
    # A one-texel movement of the complete UV net on a 2x atlas.
    layer = body.data.uv_layers.active
    for p in layer.data:
        p.uv.x += 1/atlas.size[0]
        p.uv.y -= 1/atlas.size[1]
    body.data.update()
    assert model_uv.current_offset(body) == (10.5, 50.5)
    cube = snapshot()[body.name]
    assert cube['box_uv'] == [10.5, 50.5] and cube['mirror']
    assert bedrock_uv.matches(cube['uv'], bedrock_uv.faces(cube['box_uv'], cube['size'], True))
    for kind in ('geo', 'bbmodel'):
        dest = root / ('test.' + kind)
        asset_io.export(scene, arm, kind, dest)
        data = json.loads(dest.read_text())
        if kind == 'bbmodel':
            item = next(e for e in data['elements'] if e['name'] == body.name)
            assert item['box_uv'] and item['uv_offset'] == [10.5, 50.5]
            assert data['textures'][0]['source'].startswith('data:image/png;base64,')
        else:
            cubes = data['minecraft:geometry'][0]['bones'][0]['cubes']
            assert any(c['uv'] == [10.5, 50.5] for c in cubes)
    # Single-face edits must survive an export and a later dimension change.
    for i in model_uv.faces(body)['north'].loops.values():
        layer.data[i].uv.x += 1/atlas.size[0]
    body.data.update()
    assert model_uv.current_offset(body) is None
    custom = snapshot()[body.name]
    assert 'box_uv' not in custom
    assert custom['uv']['north']['uv'][0] == cube['uv']['north']['uv'][0]+.5
    body.blockblend_pixel_size = (10, 8, 8)
    assert bedrock_uv.matches(snapshot()[body.name]['uv'], custom['uv'])
    # Native S keeps a non-unit object scale. Inflate must stay in model units.
    body.scale.x = 1.5
    body.blockblend_cube_inflate = .25
    bpy.context.view_layer.update()
    assert model_uv.dimensions(body) == (15, 8, 8)
    assert abs(body.dimensions.x*16-15.5) < .001, tuple(body.dimensions)
    body.blockblend_cube_inflate = 0
    assert model_uv.dimensions(body) == (15, 8, 8)
    tiny.blockblend_pixel_size = (0, 3, 4)
    zero = snapshot()[tiny.name]
    assert zero['size'] == [0, 3, 4] and len(zero['uv']) == 6
    tiny.blockblend_pixel_size = (-2, 3, 4)
    assert snapshot()[tiny.name]['size'] == [-2, 3, 4]
    assert bpy.ops.blockblend.mirror_selected() == {'FINISHED'}
    copy = bpy.context.object
    assert model_uv.current_offset(copy) == model_uv.current_offset(big)
    assert copy.name in texture_template.plan(arm, [body, tiny, big, copy], density=2).shared
    dest = str(root/'BoxUV.blend')
    bpy.ops.wm.save_as_mainfile(filepath=dest)
    bpy.ops.wm.open_mainfile(filepath=dest)
    reopened = bpy.data.objects['Body']
    assert model_uv.dimensions(reopened) == (15, 8, 8)
    np.testing.assert_array_equal(texture_canvas.read(texture_canvas.face_image(reopened)), pixels)


try:
    with TemporaryDirectory() as folder:
        run(Path(folder))
    print('PASS: signed dimensions, HD box UV, per-face edits, packed atlas and exports')
finally:
    blender_addon.unregister()
