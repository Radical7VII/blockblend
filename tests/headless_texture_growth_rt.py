"""Exercise automatic template sizing, old-blue repair, paint and file boundaries.

blender -b --factory-startup --python-exit-code 1 -P tests/headless_texture_growth_rt.py
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import hashlib
import json
import sys

import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blender_addon
from blender_addon import box_uv, model_uv as uv, texture_canvas as canvas, texture_template

SMALL, BIG = (8, 8, 8), (29, 25, 20)


def select(*objects):
    bpy.ops.object.select_all(action='DESELECT')
    for obj in objects:
        obj.select_set(True)
    bpy.context.view_layer.objects.active = objects[0]


def cube(size=SMALL):
    bpy.ops.mesh.primitive_cube_add(size=.5)
    obj = bpy.context.object
    obj.blockblend_pixel_size = size
    return obj


def build(*objects, **options):
    select(*objects)
    assert bpy.ops.blockblend.texture_template(**options) == {'FINISHED'}
    return canvas.face_image(objects[0])


def check(objects, expected, density=1):
    image = canvas.face_image(objects[0])
    assert image.packed_file and tuple(image.size) == expected, (list(image.size), expected)
    pixels = canvas.read(image)
    reference = np.zeros_like(pixels)
    occupied = np.zeros(pixels.shape[:2], dtype=bool)
    for obj in objects:
        assert canvas.face_image(obj) == image
        assert uv.resolution(obj) == tuple(v//density for v in expected)
        offset = uv.current_offset(obj)
        assert offset is not None, obj.name
        shape = uv.dimensions(obj)
        assert tuple(obj['blockblend_bb']['size']) == shape
        layout = box_uv.box_faces(shape, offset, bool(obj['blockblend_bb'].get('mirror')))
        for side, face in uv.faces(obj).items():
            ref = layout[side]
            for (u, v), coord in face.pixels(obj.data, expected).items():
                np.testing.assert_allclose(coord, (ref[2*u]*density, ref[1+2*v]*density), atol=1e-4)
            x, y, r, b = (round(n*density) for n in box_uv.bounds(ref))
            assert 0 <= x < r <= expected[0] and 0 <= y < b <= expected[1]
            assert not occupied[y:b, x:r].any()
            occupied[y:b, x:r] = True
            box_uv.paint_guide(reference, side, ref, density)
    np.testing.assert_array_equal(reference, pixels)
    return hashlib.sha256(pixels).hexdigest()


def duplicate_and_scale(root):
    a = cube()
    build(a)
    check([a], (32, 16))
    bpy.ops.object.duplicate()
    b = bpy.context.object
    b.location.x = 1.5
    b.rotation_euler = (-.1, .4, -.2)
    assert a.data != b.data and uv.current_offset(a) == uv.current_offset(b)
    # Only the copy selected. It must join the original atlas and keep its own space.
    build(b)
    check([a, b], (32, 32))
    # Starting from a shared pair and selecting both must also split them.
    b.blockblend_uv_offset = uv.current_offset(a)
    explicit = texture_template.plan(None, [a, b], reuse=True)
    assert len(explicit.shared) == 1
    build(a, b)
    check([a, b], (32, 32))
    b.blockblend_pixel_size = BIG
    assert check([a, b], (98, 61)) == 'da79794ae0b86e90087ccd6be30b80bf7883af58e6ea6677b178fe776e9ed573'
    b.blockblend_pixel_size = SMALL
    check([a, b], (32, 32))
    b.blockblend_pixel_size = BIG
    for mode, density, edge, digest in (
        ('POWER', 1, 128, '0c9011ee121fe8485f94704434997d25b2bbc911ad6c354706eeebc8a1faccbb'),
        ('POWER', 2, 256, '11b6e3298ab3fee48d0d09dbf2821b9b708a99dff3e0b1a337e44b747e3fbdea'),
        ('STEP16', 1, 112, '92a3f96147f55f98a45a684c8811e9c996d74d64860b9e78265c3379cf60d706'),
    ):
        build(a, b, sizing=mode, density=str(density))
        assert check([a, b], (edge, edge), density) == digest
    build(a, b, density='2', sizing='TIGHT')
    check([a, b], (196, 122), 2)
    b.blockblend_pixel_size = SMALL
    check([a, b], (64, 64), 2)
    b.blockblend_pixel_size = BIG
    check([a, b], (196, 122), 2)
    select(a, b)
    for kind, ext in [('bbmodel', 'bbmodel'), ('geo', 'geo.json')]:
        path = root / ('pair.'+ext)
        assert bpy.ops.blockblend.export_asset(kind=kind, filepath=str(path)) == {'FINISHED'}
        data = json.loads(path.read_text())
        if kind == 'bbmodel':
            assert data['resolution'] == {'width': 98, 'height': 61}
            tex, = data['textures']
            assert (tex['width'], tex['height']) == (196, 122)
            assert [c['uv_offset'] for c in data['elements']] == [[0, 45], [0, 0]]
        else:
            desc = data['minecraft:geometry'][0]['description']
            assert (desc['texture_width'], desc['texture_height']) == (98, 61)
    assert bpy.ops.blockblend.export_asset(kind='png', directory=str(root)) == {'FINISHED'}
    path, = root.glob('*.png')
    assert path.read_bytes() == canvas.face_image(a).packed_file.data
    name = str(root / 'pair.blend')
    names = a.name, b.name
    bpy.ops.wm.save_as_mainfile(filepath=name)
    bpy.ops.wm.open_mainfile(filepath=name)
    a, b = (bpy.data.objects[n] for n in names)
    check([a, b], (196, 122), 2)
    b.blockblend_pixel_size = SMALL
    check([a, b], (64, 64), 2)


def canvas_modes(root):
    obj = cube((3, 4, 2))
    preview = texture_template.plan(None, [obj], sizing='SQUARE', measure=True)
    assert preview.pixels is None and preview.size == (10, 10)
    image = build(obj, scope='SELECTED', square=True)
    assert canvas.settings(image)['sizing'] == 'SQUARE'
    check([obj], preview.size)
    assert not canvas.read(image)[6:].any()

    for density in (1, 2, 4, 8, 16, 32):
        image = build(obj, scope='SELECTED', power_of_two=True, density=str(density))
        assert canvas.settings(image)['sizing'] == 'POWER'
        check([obj], (16*density,)*2, density)

    build(obj, scope='SELECTED', sizing='SQUARE', density='32')
    check([obj], (320, 320), 32)
    name, file = obj.name, str(root / 'square.blend')
    bpy.ops.wm.save_as_mainfile(filepath=file)
    bpy.ops.wm.open_mainfile(filepath=file)
    obj = bpy.data.objects[name]
    assert canvas.settings(canvas.face_image(obj))['sizing'] == 'SQUARE'
    obj.blockblend_pixel_size = (5, 4, 2)
    check([obj], (448, 448), 32)
    select(obj)
    for kind in ('bbmodel', 'geo'):
        path = root / ('square.bbmodel' if kind == 'bbmodel' else 'square.geo.json')
        assert bpy.ops.blockblend.export_asset(kind=kind, filepath=str(path)) == {'FINISHED'}
        data = json.loads(path.read_text())
        if kind == 'bbmodel':
            assert data['resolution'] == {'width': 14, 'height': 14}
            tex, = data['textures']
            assert (tex['width'], tex['height']) == (448, 448)
        else:
            desc = data['minecraft:geometry'][0]['description']
            assert (desc['texture_width'], desc['texture_height']) == (14, 14)

    # Direct append must retain both options even without opening the dialog.
    bpy.ops.object.duplicate()
    copy = bpy.context.object
    image = build(copy)
    assert canvas.settings(image)['sizing'] == 'SQUARE'
    check([obj, copy], (448, 448), 32)
    obj.blockblend_pixel_size = (6, 5, 4)
    for options, expected in [({'step16': True}, 48), ({'power': False}, 48),
                              ({'power': True}, 64), ({'power_of_two': True}, 64)]:
        build(obj, scope='SELECTED', density='2', **options)
        check([obj], (expected,)*2, 2)


def blue_template():
    obj = cube()
    # Recreate the old faulty result: all the UVs sampled the north face,
    # and the handful of blue pixels occupy an oversized 256 x 256 image.
    rgba = np.zeros((256, 256, 4), dtype=np.uint8)
    for rect in box_uv.box_faces(SMALL).values():
        box_uv.paint_guide(rgba, 'north', rect)
    image = canvas.new_image('Old.png', rgba, (256, 256))
    canvas.bind(obj, canvas.new_material(image), (256, 256))
    uv.apply_box(obj, (0, 0))
    assert canvas.TEMPLATE not in image
    assert canvas.is_template(image, canvas.read(image))
    build(obj, scope='SELECTED')
    check([obj], (32, 16))
    np.testing.assert_array_equal(canvas.read(image), rgba)
    # Reusing a moved UV footprint on a clean guide must redraw all directions.
    bpy.context.scene.blockblend_fit_atlas = False
    obj.blockblend_pixel_size = (32, 32, 32)
    build(obj, scope='SELECTED')
    obj.blockblend_pixel_size = SMALL
    obj.blockblend_uv_offset = (32, 32)
    build(obj, scope='SELECTED')
    check([obj], (32, 16))
    bpy.context.scene.blockblend_fit_atlas = True
    obj.blockblend_pixel_size = (3, 3, 3)
    check([obj], (12, 6))
    # Same pixels on a user-supplied image are art, never a disposable guide.
    del image[canvas.RESOLUTION]
    canvas.bind(obj, canvas.new_material(image), (256, 256))
    assert not canvas.is_template(image, rgba)
    obj.blockblend_pixel_size = BIG
    assert canvas.face_image(obj) == image
    np.testing.assert_array_equal(canvas.read(image), rgba)


def paint():
    a, b = cube(), cube()
    image = build(a, b, scope='SELECTED', density='2')
    rgba = canvas.read(image)
    # Paint a custom texel on the second north face and in a transparent gap.
    rgba[51, 20] = [251, 11, 75, 255]
    rgba[1, 1] = [27, 85, 51, 255]
    canvas.write(image, rgba)
    image.pack()
    assert not canvas.is_template(image, canvas.read(image))
    a_offset = uv.current_offset(a)
    b.blockblend_pixel_size = (16, 8, 8)
    updated = canvas.face_image(b)
    assert updated != image and canvas.face_image(a) == updated
    assert uv.current_offset(a) == a_offset
    pixels = canvas.read(updated)
    np.testing.assert_array_equal(pixels[:32, :64], rgba[:32])
    np.testing.assert_array_equal(canvas.read(image), rgba)
    x, y = (int(v*2) for v in uv.current_offset(b))
    np.testing.assert_array_equal(pixels[y+19, x+24:x+26], [rgba[51, 20]]*2)
    assert np.count_nonzero((pixels == rgba[51, 20]).all(axis=2)) == 2
    # The other faces should still have 1-texel borders, not stretched old ones.
    for side, rect in box_uv.box_faces(uv.dimensions(b), uv.current_offset(b)).items():
        if side != 'north':
            assert canvas.template_face(updated, pixels, side, tuple(v*2 for v in rect)), side
    build(a, b, density='2', scope='SELECTED')
    rebuilt = canvas.read(canvas.face_image(a))
    assert np.count_nonzero((rebuilt == rgba[51, 20]).all(axis=2)) == 2
    np.testing.assert_array_equal(rebuilt[1, 1], rgba[1, 1])
    # A hand-edited face breaks the box relationship. Resizing must leave it alone.
    layer = b.data.uv_layers.active
    for i in uv.faces(b)['east'].loops.values():
        layer.data[i].uv.x += .05
    assert uv.current_offset(b) is None
    previous_uv = [tuple(p.uv) for p in layer.data]
    b.blockblend_pixel_size = BIG
    assert previous_uv == [tuple(p.uv) for p in layer.data]
    np.testing.assert_array_equal(rebuilt, canvas.read(canvas.face_image(b)))


def bounds_and_styles():
    obj = cube()
    for style in ('CLEAR', 'LINE', 'SOLID'):
        original = build(obj, scope='SELECTED', style=style, color=(1, .6, .4), density='2')
        obj.blockblend_pixel_size = (12, 8, 8)
        image = canvas.face_image(obj)
        assert tuple(image.size) == (80, 32) and image != original
        target = np.zeros((32, 80, 4), dtype=np.uint8)
        for side, rect in box_uv.box_faces((12, 8, 8)).items():
            box_uv.paint_guide(target, side, rect, 2, style, (255, 153, 102, 255))
        np.testing.assert_array_equal(canvas.read(image), target)
        obj.blockblend_pixel_size = SMALL
    old = build(obj, scope='SELECTED')
    raw = canvas.read(old)
    raw[8, 8] = [254, 11, 42, 255]
    canvas.write(old, raw)
    obj.blockblend_pixel_size = (4, 4, 4)
    resized = canvas.face_image(obj)
    # Preserve the painted face at original resolution, without retaining
    # an empty copy of all the old placeholder faces.
    np.testing.assert_array_equal(canvas.read(resized)[8:16, 8:16], raw[8:16, 8:16])
    assert tuple(resized.size) == (16, 16)
    loops = [tuple(p.uv) for p in obj.data.uv_layers.active.data]
    obj.blockblend_pixel_size = (2050, 8, 8)
    assert '已保留原 UV' in bpy.context.scene.blockblend_model_hint
    assert canvas.face_image(obj) == resized
    assert loops == [tuple(p.uv) for p in obj.data.uv_layers.active.data]
    assert uv.current_offset(obj) is None


bpy.ops.wm.read_factory_settings(use_empty=True)
blender_addon.register()
try:
    with TemporaryDirectory() as folder:
        duplicate_and_scale(Path(folder))
        canvas_modes(Path(folder))
    blue_template()
    paint()
    bounds_and_styles()
    print('PASS: canvas modes, six densities, UV growth and shrink, legacy blue repair, paint and roundtrip')
finally:
    blender_addon.unregister()
