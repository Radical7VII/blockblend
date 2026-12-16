"""Real Blender test for signed Bedrock cubes, front-only shells and linked textures."""
import base64
from itertools import product
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

import bpy
from mathutils import Vector

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blender_addon
from blender_addon import (asset_io, bedrock_uv, cube_render, jsonimport, live_apply, loader,
                           preview_material)

bpy.ops.wm.read_factory_settings(use_empty=True)
blender_addon.register()


def sample(root):
    png = root/'signed.png'
    image = bpy.data.images.new('sample', width=64, height=64, alpha=True)
    image.generated_color = (.5, .25, .1, 1)
    image.file_format = 'PNG'
    image.save(filepath=str(png), save_copy=True)
    bpy.data.images.remove(image)
    source = 'data:image/png;base64,' + base64.b64encode(png.read_bytes()).decode('ascii')
    texture = dict(name='signed.png', width=64, height=64, render_sides='front', source=source)
    cases = [(s, 0) for s in product((5, -5), repeat=3)]
    cases.extend([((-4, -4, -4), -.5), ((7, 7, 7), -1), ((11, 11, 1), -3), ((-1, 4, 4), 1)])
    sides = ('north', 'east', 'west', 'south', 'up', 'down')
    faces = {side: dict(uv=[8*i, 2, 8*i+7, 10], rotation=90*(i % 4), texture=0)
             for i, side in enumerate(sides)}
    elements = []
    for i, (size, inflate) in enumerate(cases):
        corner = [i * 20, 0, 0]
        cube = dict(name=f'axis_{i}', uuid=str(uuid4()), type='cube', faces=faces, box_uv=False,
                    inflate=inflate, to=[a+b for a, b in zip(corner, size)])
        cube['from'] = corner
        elements.append(cube)
    group = dict(name='root', uuid=str(uuid4()), children=[e['uuid'] for e in elements])
    return dict(meta=dict(format_version='5.0', model_format='bedrock'), name='signed',
                resolution=dict(width=64, height=64), elements=elements, textures=[texture],
                outliner=[group])


def run(root):
    project = sample(root)
    scene = bpy.context.scene
    arm, _ = jsonimport.import_geometry(scene, loader._bbmodel_to_geometry(project))
    scene.blockblend_active_armature = arm
    bpy.context.view_layer.update()
    cubes = {obj.name: obj for obj in arm.children if obj.type == 'MESH'}
    assert len(cubes) == 12
    obj = cubes['axis_8']
    bpy.context.view_layer.objects.active = obj
    mat = obj.active_material
    assert mat[cube_render.SIDES] == 'front'
    original = scene.view_settings.view_transform
    assert bpy.ops.blockblend.model_lighting(enable=True) == {'FINISHED'}
    assert scene.view_settings.view_transform == 'Standard'

    def verify(mode):
        bpy.context.view_layer.update()
        assert mat.use_backface_culling == (mode == 'front')
        assert bool(mat.node_tree.nodes.get(cube_render.ALPHA)) == (mode == 'front')
        for o in cubes.values():
            center = sum((v.co for v in o.data.vertices), Vector())/8
            s = o['blockblend_bb']
            odd = sum(d+2*s['inflate'] < 0 for d in s['size']) % 2
            inward = bool(odd and mode == 'front')
            assert bool(o.get(cube_render.INWARD)) == inward
            assert all(((p.center-center).dot(p.normal) < 0) == inward for p in o.data.polygons), o.name
            normals = o.data.attributes[preview_material.ATTRIBUTE].data
            assert len({tuple(n.vector) for n in normals}) == 6
        path = root/'result.bbmodel'
        asset_io.export(scene, arm, 'bbmodel', path)
        export = json.loads(path.read_text())
        assert export['textures'][0]['render_sides'] == mode
        expected = {e['uuid']: e for e in project['elements']}
        for got in export['elements']:
            raw = expected.pop(got['uuid'])
            for key in ('from', 'to', 'inflate'):
                assert got[key] == raw[key], (got['name'], key, raw[key], got[key])
            assert bedrock_uv.matches(got['faces'], raw['faces']), got
        assert not expected

    verify('front')
    for mode in ('double', 'front', 'double'):
        assert bpy.ops.blockblend.texture_sides(mode=mode) == {'FINISHED'}
        verify(mode)
        for o in (obj, cubes['axis_10'], cubes['axis_11']):
            start = o.blockblend_cube_inflate
            # Stop exactly on a degenerate axis while dragging through zero.
            zero = -o['blockblend_bb']['size'][0]/2
            for value in [zero, zero+1, zero, zero-1, start]:
                o.blockblend_cube_inflate = value
        verify(mode)
    assert live_apply.apply_textures_inplace(bpy.data, project['textures']) == 1
    verify('front')
    assert bpy.ops.blockblend.model_lighting(enable=False) == {'FINISHED'}
    assert scene.view_settings.view_transform == original
    assert not any(node.get('blockblend_preview') for node in mat.node_tree.nodes)
    # A disabled face on a mirrored axis must leave a real opening on the
    # opposite side, without losing the eight corners used for size edits.
    other = sample(root)
    other['elements'][4]['faces']['east']['texture'] = None
    second, _ = jsonimport.import_geometry(scene, loader._bbmodel_to_geometry(other))
    bpy.context.view_layer.update()
    cut = next(o for o in second.children if o['blockblend_bb']['id'] == other['elements'][4]['uuid'])
    assert len(cut.data.vertices) == 8 and len(cut.data.polygons) == 5
    assert all(p.normal.x > -.9 for p in cut.data.polygons)
    dest = root/'cut.bbmodel'
    asset_io.export(scene, second, 'bbmodel', dest)
    encoded = next(c for c in json.loads(dest.read_text())['elements']
                   if c['uuid'] == other['elements'][4]['uuid'])
    assert encoded['faces']['east']['texture'] is None
    assert encoded['faces']['west']['texture'] == 0
    print('SIGNED CUBES + UV + MATERIAL SWITCH + LIVE SIDES OK')


try:
    with TemporaryDirectory() as folder:
        run(Path(folder))
finally:
    blender_addon.unregister()
