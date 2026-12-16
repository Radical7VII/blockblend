"""Blender --background [scene.blend] --python-exit-code 1 --python tools/blockblend_cli.py -- ..."""
import argparse
import base64
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import blender_addon
from blender_addon import animlib, asset_io, exporter_anim, exporter_geo, jsonimport


def arguments(argv):
    parser = argparse.ArgumentParser(prog='blockblend')
    commands = parser.add_subparsers(dest='command', required=True)
    for command in ('import-geo', 'import-anim', 'import-controllers', 'export-geo', 'export-anim',
                    'export-controllers', 'export-hitbox', 'export-bbmodel', 'export-png',
                    'compare-pose', 'roundtrip-check'):
        sub = commands.add_parser(command)
        if command in ('import-geo', 'roundtrip-check'):
            sub.add_argument('model', type=Path)
            sub.add_argument('--texture', type=Path)
        else:
            sub.add_argument('--armature')
        if command in ('import-anim', 'roundtrip-check'):
            sub.add_argument('animations', type=Path, nargs='+' if command == 'import-anim' else '*')
        if command == 'import-controllers':
            sub.add_argument('controllers', type=Path, nargs='+')
        if command == 'export-controllers':
            sub.add_argument('--controller', help='Export this controller and its nested controllers')
        if command == 'compare-pose':
            sub.add_argument('reference', type=Path, help='Blockbench .bbpose.json sample')
            sub.add_argument('--action', help='Blender action to compare, defaults to the sampled name')
        if command != 'roundtrip-check':
            sub.add_argument('-o', '--output', type=Path, required=True)
        if command in ('export-anim', 'export-hitbox'):
            mode = sub.add_mutually_exclusive_group()
            mode.add_argument('--group')
            mode.add_argument('--batch', action='store_true')
            sub.add_argument('--fps', type=int, default=30, help='Hitbox ticks per second')
            sub.add_argument('--scale', type=float, default=1.0, help='Hitbox model scale')
        if command == 'export-anim':
            sidecar = sub.add_mutually_exclusive_group()
            sidecar.add_argument('--with-hitbox', dest='with_hitbox', action='store_true', default=True)
            sidecar.add_argument('--no-hitbox', dest='with_hitbox', action='store_false')
            sub.add_argument('--hitbox-dir', type=Path)
            sub.add_argument('--keep-molang', action='store_true')
        if command in ('export-geo', 'export-bbmodel'):
            sub.add_argument('--identifier', default='')
    return parser.parse_args(argv)


def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def verify(source, actual, animations, directory, project, texture):
    """Compare independently read files, not Blender's import metadata."""
    stats = dict(bones=0, cubes=0, locators=0, groups=len(animations), animations=0, keys=0)
    targets = set()
    errors = {}

    def compare(key, a, b, where):
        if isinstance(a, dict):
            assert a.keys() == b.keys(), (where, a.keys(), b.keys())
            for k in a:
                compare(key, a[k], b[k], where)
        elif isinstance(a, list):
            for v, w in zip(a, b, strict=True):
                compare(key, v, w, where)
        else:
            assert type(b) in (float, int), (where, b)
            diff = abs(a-b)
            assert diff < 1e-3, (where, key, a, b, diff)
            errors[key] = max(errors.get(key, 0), diff)

    assert actual['format_version'] == '1.12.0'
    expected = jsonimport._geometry(source)
    output = jsonimport._geometry(actual)
    for field in ('texture_width', 'texture_height'):
        assert expected['description'][field] == output['description'][field]
    by_name = {bone['name']: bone for bone in output['bones']}
    assert len(expected['bones']) == len(output['bones']) == len(by_name)
    for bone in expected['bones']:
        name = bone['name']
        other = by_name[name]
        stats['bones'] += 1
        assert bone.get('parent') == other.get('parent'), name
        for field in ('pivot', 'rotation'):
            compare('bone_' + field, bone.get(field, [0]*3), other[field], name)
        assert bone.get('locators', {}).keys() == other.get('locators', {}).keys(), name
        for loc, point in bone.get('locators', {}).items():
            got = other['locators'][loc]
            point = point if isinstance(point, dict) else {'offset': point}
            got = got if isinstance(got, dict) else {'offset': got}
            for field in ('offset', 'rotation'):
                compare('locator_' + field, point.get(field, [0]*3), got.get(field, [0]*3), loc)
            stats['locators'] += 1
        for cube, got in zip(bone.get('cubes', []), other.get('cubes', []), strict=True):
            stats['cubes'] += 1
            for field in ('origin', 'size', 'pivot', 'rotation', 'uv'):
                compare(field, cube.get(field, [0]*3), got[field], name)
            compare('inflate', cube.get('inflate', bone.get('inflate', 0)), got['inflate'], name)
            assert got['mirror'] == cube.get('mirror', bone.get('mirror', False))
    assert {p.name for p in animations} == {p.name for p in directory.glob('*.animation.json')}
    for file in animations:
        result = read(directory / file.name)
        assert result['format_version'] == '1.8.0'
        expected = read(file)['animations']
        assert expected.keys() == result['animations'].keys(), file.name
        for name, anim in expected.items():
            output = result['animations'][name]
            assert set(output) == {'loop', 'animation_length', 'bones'}
            assert anim.get('loop', False) == output['loop'], name
            compare('length', anim['animation_length'], output['animation_length'], name)
            stats['animations'] += 1
            assert anim['bones'].keys() == output['bones'].keys(), name
            for bone, channels in anim['bones'].items():
                targets.add(bone)
                target = output['bones'][bone]
                assert channels.keys() == target.keys(), (name, bone)
                for ch, track in channels.items():
                    if not isinstance(track, dict):
                        track = {'0': track if isinstance(track, list) else [track]*3}
                    pairs = zip(sorted(track, key=float), sorted(target[ch], key=float), strict=True)
                    for t, u in pairs:
                        value = target[ch][u]
                        assert isinstance(value, list) and len(value) == 3, (name, bone, ch, u)
                        compare('time', float(t), float(u), name)
                        compare(ch + '_value', track[t], value, (name, bone, t))
                        stats['keys'] += 1
    assert project['meta']['format_version'] == '5.0'
    ids = {g['uuid'] for g in project['groups']}
    elements = {el['uuid'] for el in project['elements']}
    stats['unbound_bones'] = sorted(targets - by_name.keys())
    assert {g['name'] for g in project['groups']} == by_name.keys()
    assert len(ids) == len(project['groups']) and len(elements) == len(project['elements'])
    assert sum(el['type'] == 'locator' for el in project['elements']) == stats['locators']
    assert sum(el['type'] == 'cube' for el in project['elements']) == stats['cubes']
    pending = list(project['outliner'])
    seen = set()
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            pending.extend(item['children'])
            item = item['uuid']
            assert item in ids
        else:
            assert item in elements
        assert item not in seen
        seen.add(item)
    assert seen == ids | elements
    assert len(project['animations']) == stats['animations']
    for animation in project['animations']:
        for uid, track in animation['animators'].items():
            assert uid in ids or track['name'] in stats['unbound_bones'] or uid == 'effects'
    if texture:
        encoded = project['textures'][0]['source'].split(',', 1)[1]
        assert base64.b64decode(encoded, validate=True) == texture.read_bytes()
        assert (directory / texture.name).read_bytes() == texture.read_bytes()
    print('ROUNDTRIP OK', json.dumps(dict(stats, max_errors=errors), sort_keys=True))


def main(args):
    if args.command in ('import-geo', 'roundtrip-check'):
        bpy.ops.wm.read_factory_settings(use_empty=True)
    if not hasattr(bpy.types.Scene, 'blockblend_enabled'):
        blender_addon.register()
    scene = bpy.context.scene
    scene.blockblend_enabled = False
    if hasattr(args, 'model'):
        source = asset_io.load_model(args.model, args.texture)
        arm, stats = jsonimport.import_geometry(scene, source)
        print('MODEL', stats)
    elif args.armature:
        arm = scene.objects[args.armature]
    else:
        from blender_addon.ui import _mcblend_arm
        arm = _mcblend_arm(scene)
    if not arm or arm.type != 'ARMATURE':
        raise ValueError('Select a BlockBlend armature or pass --armature NAME')
    files = []
    for item in getattr(args, 'animations', []):
        files.extend(sorted(item.glob('*.animation.json')) if item.is_dir() else [item])
    if getattr(args, 'animations', None) and not files:
        raise ValueError('No .animation.json files found')
    for file in files:
        job = exporter_anim.AnimationImport(scene, arm, exporter_anim.parse_file(file))
        while not job.done:
            job.step(64)
        if job.warnings:
            raise ValueError(job.warnings)
        print('ACTIONS', file.name, len(job.created))
    if args.command == 'import-controllers':
        from blender_addon import controller_nodes, controllers
        for file in args.controllers:
            document = controllers.loads(file.read_text(encoding='utf-8-sig'))
            trees = controller_nodes.import_document(arm, document)
            print('CONTROLLERS', file.name, len(trees))
    if args.command.startswith('import-'):
        args.output.parent.mkdir(parents=True, exist_ok=True)
        bpy.ops.wm.save_as_mainfile(filepath=str(args.output.resolve()))
    elif args.command == 'export-controllers':
        from blender_addon import controller_nodes
        trees = controller_nodes.trees(arm)
        if args.controller:
            trees = [t for t in trees if t.identifier == args.controller]
        if not trees:
            raise ValueError('No matching controllers on this armature')
        if args.controller:
            trees = controller_nodes.hierarchy(trees[0])
        document, _ = controller_nodes.export_document(trees)
        exporter_geo.write_json(args.output, document)
        print('EXPORTED', args.output, len(trees))
    elif args.command == 'compare-pose':
        from blockblend_compare import compare
        report = compare(scene, arm, read(args.reference), args.action)
        exporter_geo.write_json(args.output, report)
        print('POSE', len(report['frames']), report['maxima'])
    elif args.command == 'roundtrip-check':
        with TemporaryDirectory(prefix='blockblend-') as folder:
            out = Path(folder)
            payload = exporter_geo.snapshot(scene, arm, animations=True)
            for kind, path in [('geo', out/'output.geo.json'), ('bbmodel', out/'output.bbmodel')]:
                asset_io.export(scene, arm, kind, path, payload=payload)
            if args.texture:
                asset_io.export(scene, arm, 'png', out)
            if files:
                assert len(animlib.action_entries(bpy.data, arm)) == sum(len(read(f)['animations']) for f in files)
                asset_io.export(scene, arm, 'batch', out, payload=payload)
            verify(source, read(out/'output.geo.json'), files, out, read(out/'output.bbmodel'), args.texture)
    else:
        kind = args.command.removeprefix('export-')
        if kind == 'anim':
            kind = 'batch' if args.batch else 'group' if args.group else 'current'
        print('EXPORTED', asset_io.export(scene, arm, kind, args.output,
                                         identifier=getattr(args, 'identifier', ''),
                                         group=getattr(args, 'group', None),
                                         with_hitbox=getattr(args, 'with_hitbox', True),
                                         hitbox_dir=getattr(args, 'hitbox_dir', None),
                                         batch=getattr(args, 'batch', False),
                                         fps=getattr(args, 'fps', 30), scale=getattr(args, 'scale', 1.0),
                                         numeric=not getattr(args, 'keep_molang', False)))


if __name__ == '__main__':
    main(arguments(sys.argv[sys.argv.index('--') + 1:]))
