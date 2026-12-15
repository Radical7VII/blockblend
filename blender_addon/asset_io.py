"""File operations shared by Blender operators and the headless CLI."""
import base64
from pathlib import Path

from . import animlib, exporter_anim, exporter_bbmodel, exporter_geo, loader

SUFFIXES = {'geo': '.geo.json', 'current': exporter_anim.SUFFIX,
            'group': exporter_anim.SUFFIX, 'bbmodel': '.bbmodel'}


def load_model(path, texture=None):
    geometry, error = loader.load_geometry_dict(path)
    if error:
        raise ValueError(error)
    if texture:
        png = Path(texture)
        data = png.read_bytes()
        if not data.startswith(b'\x89PNG\r\n\x1a\n'):
            raise ValueError('需要 PNG 贴图')
        model = geometry['minecraft:geometry'][0] if 'minecraft:geometry' in geometry else geometry
        model['_blockblend_textures'] = [{'name': png.name, 'source': base64.b64encode(data).decode('ascii')}]
        for bone in model['bones']:
            for cube in bone.get('cubes', []):
                cube['texture'] = png.name
    return geometry


def export(scene, arm, kind, path, *, group=None, numeric=True, identifier='', bounds=None, payload=None):
    import bpy
    from . import molang_preview
    if kind == 'png':
        return exporter_bbmodel.export_png(exporter_bbmodel.textures(arm), path)
    if payload is None:
        payload = exporter_geo.snapshot(scene, arm, animations=kind != 'geo')
    size = arm.get('blockblend_texture_size', [16, 16])
    if kind == 'geo':
        content = exporter_geo.geometry(payload, arm.name, identifier, bounds, size)
    elif kind == 'bbmodel':
        aliases = {}
        images = exporter_bbmodel.textures(arm, aliases)
        content = exporter_bbmodel.project(payload, arm.name, images, identifier, size, aliases=aliases)
    else:
        groups = {e['id']: a.get('export_group', 'default')
                  for e, a in animlib.action_entries(bpy.data, arm) if a is not None}
        current = animlib.active_id(arm)
        if kind == 'current' and not current:
            raise ValueError('请先选择一个动作')
        if kind == 'group' and not group:
            group = groups.get(current) or 'default'
        return exporter_anim.export(payload, path, groups, current=current if kind == 'current' else None,
                                    group=group if kind == 'group' else None, batch=kind == 'batch',
                                    numeric=numeric, variables=molang_preview._parameters(scene) if numeric else None)
    exporter_geo.write_json(path, content)
    return [Path(path)]
