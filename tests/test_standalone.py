import base64
import json
from types import SimpleNamespace

import pytest

from blender_addon import (bedrock_uv, exporter_anim as anim, exporter_bbmodel as bb,
                           exporter_geo as geo, loader, serialize_mc, serializer)


@pytest.fixture
def model():
    return {'bones': [dict(id='a', name='root', pivot=[0]*3, rotation=[0]*3),
                      dict(id='b', name='arm', pivot=[-4, 2, 1], rotation=[0]*3,
                           parent='a', mirror=True, locators=[dict(name='tip', id='tip',
                           position=[-7, 9, 4], rotation=[10, -15, 12])])],
            'cubes': [dict(id='c', name='part', bone='b', origin=[-8, 3, 1], size=[4, 8, 2],
                           rotation=[0]*3, pivot=[-6, 4, 2], inflate=.5, mirror=True,
                           texture_size=[64, 32], texture='paint', box_uv=[2, 3],
                           uv=bedrock_uv.faces([2, 3], [4, 8, 2], True))],
            'animations': []}


def test_geo_bounds_mirror_and_locator(model):
    result = geo.geometry(model, 'rig')
    assert result['format_version'] == '1.12.0'
    out = result['minecraft:geometry'][0]
    assert out['description'] == dict(identifier='geometry.rig', texture_width=64,
        texture_height=32, visible_bounds_width=5/16, visible_bounds_height=9/16,
        visible_bounds_offset=[6/16, 7/16, 2/16])
    bone = out['bones'][1]
    assert bone['parent'] == 'root' and bone['mirror'] and bone['pivot'] == [4, 2, 1]
    assert bone['locators']['tip'] == {'offset': [7, 9, 4], 'rotation': [-10, 15, 12]}
    assert bone['cubes'][0] == dict(origin=[4, 3, 1], pivot=[6, 4, 2], rotation=[0]*3,
                                    size=[4, 8, 2], uv=[2, 3], inflate=.5, mirror=True)
    model['bones'][0]['rotation'][2] = 90
    w, h, center = geo.visible_bounds(model)
    assert [w, h, *center] == pytest.approx([9/16, 5/16, 7/16, -6/16, 2/16])
    desc = geo.geometry(model, 'rig', 'geometry.test', (8, 9, [1, 2, 3]))['minecraft:geometry'][0]['description']
    assert desc['identifier'] == 'geometry.test' and desc['visible_bounds_offset'] == [1, 2, 3]


def test_uv_axes_and_mirrored_box(model):
    cube = model['cubes'][0]
    assert cube['uv']['east']['uv'] == [10, 5, 8, 13]
    assert cube['uv']['up']['uv'] == [4, 5, 8, 3]
    del cube['box_uv']
    cube['uv'] = {'up': {'uv': [5, 8, 3, 4]}, 'north': {'uv': [4, 3, 8, 7], 'rotation': 180}}
    actual = geo.geometry(model, 'rig')['minecraft:geometry'][0]['bones'][1]['cubes'][0]['uv']
    assert actual == {'up': {'uv': [3, 4], 'uv_size': [2, 4]},
                      'north': {'uv': [8, 7], 'uv_size': [-4, -4]}}
    assert bedrock_uv.matches(cube['uv'], bedrock_uv.faces(actual, cube['size']))


def test_locator_changes_owner_fingerprint(model):
    base = serializer.object_fingerprints(model)
    model['bones'][1]['locators'][0]['position'][0] = 2
    changed, _ = serializer.to_incremental(model, base)
    assert [b['name'] for b in changed['bones']] == ['arm']
    assert changed['cubes'] == []
    mesh = SimpleNamespace(materials=[SimpleNamespace(node_tree=SimpleNamespace(nodes=[
        SimpleNamespace(image=SimpleNamespace(name='edited.png'))]))])
    assert serialize_mc.texture_image(mesh).name == 'edited.png'


@pytest.mark.parametrize('loop', [True, False, 'hold_on_last_frame'])
def test_grouped_subframes_and_steps(model, tmp_path, loop):
    path = tmp_path / 'motion.animation.json'
    track = {'0.0': [1, 2, 3], '0.375': [1, 2, 3],
             '0.625': {'pre': [1, 2, 3], 'post': [4, 5, 6]},
             '0.9': {'pre': [5, 5, 5], 'post': [2, 2, 2]}}
    original = dict(loop=loop, animation_length=.9, bones={'arm': {'rotation': track}})
    path.write_text(json.dumps({'animations': {'a': original}}))
    a, = anim.parse_file(path)
    assert a['export_group'] == 'motion'
    channels = a['bones']['arm']
    assert channels['rotation'][1]['interpolation'] == 'step'
    assert channels['rotation'][1]['value'] == [-1, -2, 3]
    first = dict(a, id='one', bones={'b': channels})
    model['animations'] = [first, dict(first, name='b', id='two')]
    groups = {'one': 'motion', 'two': 'other'}
    files = anim.export(model, tmp_path/'out', groups, batch=True, numeric=False)
    assert {p.name for p in files} == {'motion.animation.json', 'other.animation.json'}
    assert json.loads(files[0].read_text())['animations'] == {'a': original}
    for options in ({'current': 'two'}, {'group': 'other'}):
        out = tmp_path/'one.json'
        anim.export(model, out, groups, **options)
        result = json.loads(out.read_text())['animations']
        assert list(result) == ['b'] and result['b']['loop'] == loop
        assert result['b']['bones']['arm']['rotation'] == {
            '0.0': [1, 2, 3], '0.375': [1, 2, 3], '0.624': [1, 2, 3],
            '0.625': [4, 5, 6], '0.8999': [5, 5, 5], '0.9': [2, 2, 2]}
    with pytest.raises(ValueError):
        anim.export(model, tmp_path, {'one': '../bad'}, batch=True)


def test_molang_modes(model):
    keys = anim.parse_track('position', ['query.anim_time * 8', 0, 2])
    a = dict(id='anim', name='bob', loop='once', length=.5, fps=4,
             blend_weight='query.life_time', bones={'b': {'position': keys}})
    kept = anim.animation_file(model, [a], numeric=False)['animations']['bob']
    assert kept['blend_weight'] == 'query.life_time'
    assert kept['bones']['arm']['position']['0.0'] == ['query.anim_time * 8', 0, 2]
    numeric = anim.animation_file(model, [a])['animations']['bob']
    assert 'blend_weight' not in numeric
    assert list(numeric['bones']['arm']['position'].values()) == [[0, 0, 2], [2, 0, 2], [4, 0, 2]]


def test_whole_second_timecodes_survive_project_reimport():
    keys = [dict(time=t, value=[0, 0, 0], interpolation='catmullrom') for t in (0, 1)]
    result = anim._timeline('rotation', keys, False)
    assert list(result) == ['0.0', '1.0']
    assert anim._timeline('rotation', anim.parse_track('rotation', result), False) == result


def test_bb5_hierarchy_embedded_texture_track_and_locator(model):
    model['animations'] = [dict(id='walk', name='walk', length=1, fps=24, loop='loop',
        bones={'b': {'scale': anim.parse_track('scale', 1.5)}})]
    png = b'\x89PNG\r\n\x1a\n'
    result = bb.project(model, 'rig', {'paint': (png, 64, 32)})
    assert base64.b64decode(result['textures'][0]['source'].split(',')[1]) == png
    assert result['elements'][1]['faces']['east']['texture'] == 0
    uid = result['groups'][1]['uuid']
    assert result['outliner'][0]['children'][0]['uuid'] == uid
    keys = result['animations'][0]['animators'][uid]['keyframes']
    assert keys[0]['data_points'] == [dict(x='1.5', y='1.5', z='1.5')]
    root, arm = loader._bbmodel_to_geometry(result)['bones']
    assert arm['parent'] == root['name'] == 'root'
    assert arm['locators']['tip']['offset'] == [7, 9, 4]
    assert arm['cubes'][0]['uv'] == [2, 3]


def test_signed_box_uv_round_down_and_avoid_double_rotation(model):
    size = [-3.45, -4, -4]
    faces = bedrock_uv.faces([24, 20], size)
    assert faces['north']['uv'] == [20, 16, 16, 12]
    assert faces['up']['uv'] == [16, 16, 20, 20]
    assert bedrock_uv.faces([24, 20], size, True)['west']['uv'] == [20, 16, 24, 12]
    cube = model['cubes'][0]
    cube.update(size=size, uv=faces, box_uv=[24, 20], mirror=False)
    faces['north'].update(uv=[16, 12, 20, 16], rotation=180)
    project = bb.project(model, 'test', {})
    element = next(e for e in project['elements'] if e['type'] == 'cube')
    assert element['box_uv'] and element['faces']['north']['rotation'] == 0
    assert element['faces']['north']['uv'] == [20, 16, 16, 12]


def test_bbmodel_emits_canonical_box_faces_with_fractional_offset(model):
    cube = model['cubes'][0]
    offset = [4.5, 7.5]
    cube.update(box_uv=offset, texture_size=[80, 80],
                uv=bedrock_uv.faces(offset, cube['size'], True))
    up = cube['uv']['up']
    up.update(uv=up['uv'][2:] + up['uv'][:2], rotation=180, texture='alt')
    cube['uv']['north']['uv'][0] -= .000002
    project = bb.project(model, 'test', {'alt': (b'', 160, 160)})
    item = next(e for e in project['elements'] if e['type'] == 'cube')
    assert item['faces']['up']['texture'] == 0
    for side, face in bedrock_uv.faces(offset, cube['size'], True).items():
        assert item['faces'][side]['uv'] == face['uv']
        assert item['faces'][side]['rotation'] == 0


def test_bbmodel_distinguishes_deleted_faces_from_unpainted_ones(model):
    cube = model['cubes'][0]
    del cube['box_uv']
    cube['uv']['east']['enabled'] = False
    project = bb.project(model, 'test', {})
    element = next(e for e in project['elements'] if e['type'] == 'cube')
    assert element['faces']['east']['texture'] is None
    assert element['faces']['west']['texture'] is False
    raw = loader._bbmodel_to_geometry(project)
    restored = next(c for b in raw['bones'] for c in b.get('cubes', []))
    assert 'east' not in restored['uv'] and 'west' in restored['uv']
