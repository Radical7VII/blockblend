import json

import pytest

from blender_addon import workspace, workspace_assets


def test_motion_save_keeps_existing_rest_tracks_and_skips_redundant_new_ones():
    rest = {'0.0': [0, 0, 0], '0.45': [0, 0, 0]}
    scale = {'0.0': [1, 1, 1], '0.45': [1, 1, 1]}
    turn = {'0.0': [0, 0, 0], '0.12': [20, 0, 0], '0.45': [0, 0, 0]}
    raw = dict(animation_length=.45, bones={'body': dict(position=rest)})
    base = dict(raw, animation_length=round(11/24, 8))
    changed = dict(base, bones={
        'body': dict(position=rest, rotation=turn, scale=scale),
        'head': dict(position=rest, scale=scale, rotation={'0.0': [0.000002, 0, 0]}),
        'arm': dict(rotation={'0.0': ['q.anim_time', 0, 0]}),
        'leg': dict(rotation={'0.0': {'pre': [0, 0, 0], 'post': [0, 0, 0]}}),
    })
    result = workspace_assets.merge_clip(raw, base, changed)
    assert result['animation_length'] == round(11/24, 8)
    assert result['bones'] == dict(body=dict(position=rest, rotation=turn),
                                   arm=changed['bones']['arm'], leg=changed['bones']['leg'])


def test_scan_and_conflict(tmp_path):
    path = tmp_path / '资源包' / 'model.json'
    path.parent.mkdir()
    model = {'description': {'identifier': 'geometry.one'}, 'bones': [{'name': 'body'}]}
    doc = {'minecraft:geometry': [model, model]}
    path.write_text(json.dumps(doc), encoding='utf-8-sig')
    (tmp_path / 'bad.json').write_text('{"minecraft:geometry":')
    (tmp_path / 'other.json').write_text('{"animations":{}}')
    assert workspace.scan(tmp_path) == ([
        ('资源包/model.json', i, 'geometry.one') for i in (0, 1)], 1)
    with pytest.raises(ValueError):
        workspace.source(path.parent, '../other.json')
    before = model['bones']
    after = [dict(name='body', pivot=[1, 2, 3])]
    digest = workspace.fingerprint(model)
    workspace.save(path, 1, 'geometry.one', digest, before, after)
    raw = path.read_bytes()
    assert raw.startswith(b'\xef\xbb\xbf')
    with pytest.raises(ValueError, match='已被修改'):
        workspace.save(path, 1, 'geometry.one', digest, before, after)
    assert path.read_bytes() == raw
    workspace.save(path, 0, 'geometry.one', digest, before, after)
    assert all(m['bones'] == after for m in json.loads(path.read_bytes())['minecraft:geometry'])


def test_cube_identity_after_delete_and_add():
    old = [dict(name='head', custom=1, cubes=[dict(custom='a'), dict(custom='b')])]
    before = [dict(name='head', cubes=[dict(_uid=i, size=[1]*3) for i in (1, 2)])]
    after = [dict(name='head', cubes=[dict(_uid=i, size=[2]*3) for i in (2, 3)])]
    assert workspace.merge_bones(old, before, after) == [
        dict(name='head', custom=1, cubes=[dict(custom='b', size=[2]*3), dict(size=[2]*3)])]


def test_asset_matching_is_scoped_to_pack_and_alias(tmp_path):
    pack = tmp_path / 'rp'
    for folder in ('entity', 'textures', 'animations', 'models'):
        (pack / folder).mkdir(parents=True)
    for name in ('skin', 'other'):
        (pack / 'textures' / (name + '.png')).touch()
    desc = dict(geometry=dict(default='geometry.other', special='geometry.one'),
                textures=dict(default='textures/other', special='textures/skin'),
                animations=dict(walk='animation.walk', ctrl='controller.animation.logic'))
    (pack / 'entity/robot.json').write_text(json.dumps({'minecraft:client_entity': {'description': desc}}))
    doc = json.dumps({'animations': {'animation.walk': {}, 'animation.else': {}}})
    (pack / 'animations/a.json').write_text(doc)
    model = pack / 'models/demo.json'
    assert workspace_assets.pack_root(tmp_path, model) == pack
    catalog = workspace_assets.Catalog(tmp_path, pack)
    result = catalog.resolve(model, 'geometry.one')
    assert result == dict(images=['rp/textures/skin.png'],
                          clips={'animation.walk': 'rp/animations/a.json'}, notes=[])
    (pack / 'animations/b.json').write_text(doc)
    result = workspace_assets.Catalog(tmp_path, pack).resolve(model, 'geometry.one')
    assert not result['clips'] and result['notes']


def test_changed_animation_does_not_overwrite_siblings(tmp_path):
    path = tmp_path / 'shared.json'
    clip = dict(bones=dict(root=dict(position=[0, 1, 0], scale=1)), custom=4)
    path.write_text(json.dumps(dict(animations={'walk': clip, 'other': {'external': True}})))
    before = dict(bones=dict(root=dict(position=[0, 1, 0], scale=[1]*3)))
    after = dict(bones=dict(root=dict(position=[3, 1, 0], scale=[1]*3)))
    binding = dict(id='xyz', name='walk', path=path.name, base=before, digest=workspace.fingerprint(clip))
    changes = []
    workspace_assets.stage_clips(tmp_path, [binding.copy()], {'xyz': after}, changes)
    workspace.commit(changes)
    result = json.loads(path.read_bytes())['animations']
    assert result['other'] == {'external': True}
    assert result['walk'] == dict(bones=dict(root=dict(position=[3, 1, 0], scale=1)), custom=4)
    with pytest.raises(ValueError, match='walk'):
        workspace_assets.stage_clips(tmp_path, [binding], {'xyz': after}, [])


def test_commit_restores_earlier_files_on_write_failure(tmp_path, monkeypatch):
    paths = [tmp_path / name for name in ('skin.png', 'walk.json')]
    for path in paths:
        path.write_bytes(b'original')
    replace = workspace.atomic_write

    def reject_second(path, content, expected=None):
        if path == paths[1]:
            raise OSError('read only')
        replace(path, content, expected)

    monkeypatch.setattr(workspace, 'atomic_write', reject_second)
    with pytest.raises(OSError):
        workspace.commit([(path, b'original', b'edited') for path in paths])
    assert all(path.read_bytes() == b'original' for path in paths)
