"""Blockbench 5 project archive and lossless extraction of PNG textures."""
import base64
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID, uuid4, uuid5, NAMESPACE_URL

from . import animlib, exporter_geo
from .exporter_anim import key_value


def _uuid(uid):
    try:
        return str(UUID(uid))
    except ValueError:
        return str(uuid5(NAMESPACE_URL, 'blockblend:' + uid))


def _png(image):
    import bpy
    if not image.is_dirty and (image.packed_file or image.filepath):
        if image.packed_file:
            data = image.packed_file.data
        else:
            data = Path(bpy.path.abspath(image.filepath, library=image.library)).read_bytes()
        if data.startswith(b'\x89PNG\r\n\x1a\n'):
            return data
    # Convert edited/generated/non-PNG images without changing their source path.
    with TemporaryDirectory() as folder:
        path = Path(folder) / 'texture.png'
        original = image.file_format
        try:
            image.file_format = 'PNG'
            image.save(filepath=str(path), save_copy=True)
        finally:
            image.file_format = original
        return path.read_bytes()


def textures(arm, aliases=None):
    result = {}
    for obj in arm.children:
        if obj.type == 'MESH' and obj.get('blockblend_bb'):
            for mat in obj.data.materials:
                tree = getattr(mat, 'node_tree', None)
                for node in getattr(tree, 'nodes', ()):
                    image = getattr(node, 'image', None)
                    if image and image.name not in result:
                        result[image.name] = (_png(image), *image.size)
                    if image:
                        if aliases is not None:
                            aliases[mat.name] = image.name
                        break
    return result


def export_png(images, directory):
    if not images:
        raise ValueError('未找到与模型关联的图像纹理')
    folder = Path(directory)
    folder.mkdir(parents=True, exist_ok=True)
    files = []
    for name, (data, _, _) in images.items():
        stem = Path(name.replace('\\', '/')).name
        path = folder / (stem if stem.lower().endswith('.png') else stem + '.png')
        if path in files or ':' in stem:
            raise ValueError(f'无效或重复的贴图名: {name}')
        path.write_bytes(data)
        files.append(path)
    return files


def _animation(anim, groups):
    animators = {}
    for bid, channels in anim['bones'].items():
        group = groups[bid]
        frames = []
        for channel, keys in channels.items():
            for key in keys:
                values = [key_value(key)]
                if 'post' in key:
                    values.append(key['post'])
                frames.append(dict(uuid=str(uuid4()), channel=channel, time=key['time'],
                                   interpolation=key.get('interpolation', 'linear'),
                                   data_points=[dict(zip('xyz', map(str, v))) for v in values]))
        animators[group['uuid']] = dict(name=group['name'], type='bone', keyframes=frames)
    return dict(uuid=_uuid(anim['id']), name=anim['name'], loop=anim['loop'],
                length=anim['length'], snapping=round(anim['fps']), animators=animators,
                **{k: anim[k] for k in animlib.ANIM_FIELDS if k in anim})


def project(payload, name, images, identifier='', texture_size=(16, 16), *, aliases=None):
    width, height = exporter_geo.resolution(payload, texture_size)
    textures, indices = [], {}
    for tex, (data, w, h) in images.items():
        indices[tex] = len(textures)
        textures.append(dict(name=tex, uuid=_uuid(tex), id=str(indices[tex]),
                             width=w, height=h, uv_width=width, uv_height=height,
                             source='data:image/png;base64,' + base64.b64encode(data).decode('ascii')))
    for alias, image in (aliases or {}).items():
        if image in indices:
            indices[alias] = indices[image]
    bones = [b for b in payload['bones'] if b['id'] != 'bb_root']
    groups = {b['id']: dict(uuid=_uuid(b['id']), name=b['name'], origin=b['pivot'],
                            rotation=b['rotation'], mirror_uv=b.get('mirror', False),
                            visibility=b.get('visibility', True)) for b in bones}
    tree = {bid: dict(uuid=g['uuid'], children=[]) for bid, g in groups.items()}
    roots, elements = [], []
    for b in bones:
        parent = tree.get(b.get('parent'))
        node = tree[b['id']]
        (parent['children'] if parent else roots).append(node)
        for loc in b.get('locators', []):
            uid = _uuid(loc['id'])
            node['children'].append(uid)
            elements.append({'type': 'locator', 'uuid': uid, 'name': loc['name'],
                             'position': loc['position'], 'rotation': loc['rotation'],
                             'ignore_inherited_scale': loc.get('ignore_inherited_scale', False)})
    for c in payload['cubes']:
        uid = _uuid(c['id'])
        tree[c['bone']]['children'].append(uid)
        texture = indices.get(c.get('texture'))
        faces = {side: dict(uv=f['uv'], rotation=f.get('rotation', 0),
                            texture=indices.get(f.get('texture'), texture) if f.get('enabled', True) else None)
                 for side, f in (c.get('uv') or {}).items()}
        elements.append({'uuid': uid, 'type': 'cube', 'name': c['name'], 'from': c['origin'],
                         'to': [a+b for a, b in zip(c['origin'], c['size'])], 'origin': c['pivot'],
                         'rotation': c['rotation'], 'inflate': c.get('inflate', 0),
                         'visibility': c.get('visibility', True), 'mirror_uv': c.get('mirror', False),
                         'box_uv': 'box_uv' in c, 'uv_offset': c.get('box_uv', [0, 0]),
                         'autouv': 0, 'faces': faces})
    for mesh in payload.get('meshes', []):
        uid = _uuid(mesh['id'])
        tree[mesh['bone']]['children'].append(uid)
        faces = {key: dict(face, texture=indices.get(face.get('texture')))
                 for key, face in mesh['faces'].items()}
        elements.append(dict(type='mesh', uuid=uid, name=mesh['name'], origin=mesh['pivot'],
                             rotation=mesh['rotation'], vertices=mesh['vertices'], faces=faces,
                             shading=mesh.get('shading', 'flat'), seams=mesh.get('seams', {}),
                             visibility=mesh.get('visibility', True)))
    # Give variant-only tracks a real animator target, not a dangling UUID.
    for anim in payload['animations']:
        for bid, bone_name in anim.get('unbound_names', {}).items():
            if bid not in groups:
                groups[bid] = dict(uuid=_uuid(bid), name=bone_name, export=False, origin=[0, 0, 0])
                roots.append(dict(uuid=_uuid(bid), children=[]))
    return dict(meta=dict(format_version='5.0', model_format='bedrock', box_uv=False),
                name=name, model_identifier=(identifier or name).removeprefix('geometry.'),
                resolution=dict(width=width, height=height), textures=textures,
                groups=list(groups.values()), elements=elements, outliner=roots,
                animations=[_animation(anim, groups) for anim in payload['animations']])
