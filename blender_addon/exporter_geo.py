"""Standalone Bedrock geometry from the same rest-space snapshot as preview."""
import json
from itertools import product
from math import cos, radians, sin
from pathlib import Path

import numpy as np

from . import bedrock_uv, loader, serialize_mc, serializer


def snapshot(scene, arm, animations=False):
    # No depsgraph invalidation when preview is off. Never reuse a previous export.
    serializer.clear_uv_cache()
    serialize_mc.clear_size_cache()
    payload = serialize_mc.serialize_mc_scene(scene, arm=arm, standalone=True,
                                              include_animations=animations)
    if animations and arm.get('blockblend_bb_bones') is not None:
        import bpy
        from . import animlib
        actions = {e['id']: a for e, a in animlib.action_entries(bpy.data, arm)}
        ids = {b['name']: b['id'] for b in payload['bones']}
        detached = False
        for i, anim in enumerate(payload['animations']):
            action = actions.get(anim['id'])
            if not action or not (action.get('blockblend_unbound') or action.get('blockblend_metadata')):
                continue
            # A single active Action can be shared with the live preview cache.
            # Variant-only channels belong to files, never the next /sync.
            if not detached:
                payload['animations'] = list(payload['animations'])
                detached = True
            anim = payload['animations'][i] = dict(anim, bones=dict(anim['bones']))
            meta = anim['metadata'] = json.loads(action.get('blockblend_metadata', '{}'))
            if meta.get('assigned') == action.name:
                anim['name'] = meta['original']
            for name, channels in json.loads(action.get('blockblend_unbound', '{}')).items():
                uid = ids.get(name)
                if not uid:
                    uid = 'unbound:' + name
                    anim.setdefault('unbound_names', {})[uid] = name
                anim['bones'].setdefault(uid, channels)
    # A root-level element needs an actual Bedrock owner in a file, not the
    # protocol-only bb_root. Leave the preview snapshot untouched.
    roots = [item for items in (payload['cubes'], payload.get('meshes', []))
             for item in items if item['bone'] == 'bb_root']
    if roots:
        names = {b['name'] for b in payload['bones']}
        name = 'root'
        while name in names:
            name += '_'
        payload['bones'].append(dict(id='file_root', name=name, pivot=[0]*3, rotation=[0]*3))
        for item in roots:
            item['bone'] = 'file_root'
    return payload


def write_json(path, data):
    path = Path(path)
    content = json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content + '\n', encoding='utf-8')


def resolution(payload, fallback=(16, 16)):
    for items in (payload['cubes'], payload.get('meshes', [])):
        for element in items:
            if element.get('texture_size'):
                return element['texture_size']
    return fallback


def _matrix(part):
    # BB internal ZYX, rotating around a model-space pivot, not the parent's origin.
    x, y, z = map(radians, part['rotation'])
    a, b, c, d, e, f = cos(x), sin(x), cos(y), sin(y), cos(z), sin(z)
    m = np.eye(4)
    m[:3, :3] = ((c*e, b*d*e-a*f, a*d*e+b*f),
                 (c*f, b*d*f+a*e, a*d*f-b*e), (-d, b*c, a*c))
    pivot = np.array(part['pivot'])
    m[:3, 3] = pivot - m[:3, :3] @ pivot
    return m


def visible_bounds(payload):
    transforms = {None: np.eye(4), 'bb_root': np.eye(4)}
    bones = {b['id']: b for b in payload['bones']}

    def world(uid):
        if uid not in transforms:
            bone = bones[uid]
            transforms[uid] = world(bone.get('parent')) @ _matrix(bone)
        return transforms[uid]

    lo, hi = np.full(3, np.inf), np.full(3, -np.inf)
    corners = np.array(list(product((0, 1), repeat=3)))
    for cube in payload['cubes']:
        m = world(cube['bone']) @ _matrix(cube)
        pad = cube.get('inflate', 0)
        size = np.array(cube['size'])
        padding = np.where(size < 0, -pad, pad)
        pts = corners * (size + 2*padding) + cube['origin'] - padding
        pts = pts @ m[:3, :3].T + m[:3, 3]
        lo, hi = np.minimum(lo, pts.min(0)), np.maximum(hi, pts.max(0))
    for mesh in payload.get('meshes', []):
        if mesh['vertices']:
            m = world(mesh['bone']) @ _matrix(mesh)
            pts = np.array(list(mesh['vertices'].values())) + mesh['pivot']
            pts = pts @ m[:3, :3].T + m[:3, 3]
            lo, hi = np.minimum(lo, pts.min(0)), np.maximum(hi, pts.max(0))
    if not np.isfinite(lo[0]):
        return 1, 1, [0, 0, 0]
    w, h, d = (hi - lo) / 16
    return float(max(w, d)), float(h), loader._flip_pivot(((lo + hi) / 32).tolist())


def geometry(payload, arm_name, identifier='', bounds=None, texture_size=(16, 16)):
    width, height = resolution(payload, texture_size)
    w, h, offset = bounds or visible_bounds(payload)
    desc = dict(identifier=identifier or 'geometry.' + arm_name,
                texture_width=width, texture_height=height,
                visible_bounds_width=w, visible_bounds_height=h,
                visible_bounds_offset=list(offset))
    bones = {}
    for b in payload['bones']:
        if b['id'] == 'bb_root':
            continue
        bone = dict(name=b['name'], pivot=loader._flip_pivot(b['pivot']),
                    rotation=loader._flip_rotation(b['rotation']))
        bones[b['id']] = bone
        if b.get('mirror'):
            bone['mirror'] = True
        for loc in b.get('locators', []):
            point = loader._flip_pivot(loc['position'])
            if any(loc['rotation']) or loc.get('ignore_inherited_scale'):
                point = dict(offset=point, rotation=loader._flip_rotation(loc['rotation']))
                if loc.get('ignore_inherited_scale'):
                    point['ignore_inherited_scale'] = True
            bone.setdefault('locators', {})[loc['name']] = point
    for b in payload['bones']:
        if b.get('parent') in bones:
            bones[b['id']]['parent'] = bones[b['parent']]['name']
    for c in payload['cubes']:
        uv = c.get('box_uv')
        if uv is None:
            if not c.get('uv'):
                raise ValueError(f"{c['name']}：需要六面方块网格和有效 UV")
            uv = bedrock_uv.bedrock_faces(c['uv'])
        cube = dict(origin=loader._flip_origin(c['origin'], c['size']), size=c['size'],
                    pivot=loader._flip_pivot(c['pivot']), rotation=loader._flip_rotation(c['rotation']),
                    inflate=c.get('inflate', 0), mirror=c.get('mirror', False), uv=uv)
        bones[c['bone']].setdefault('cubes', []).append(cube)
    if payload.get('meshes'):
        from .polymesh import elements_to_bedrock
        for bid, group in loader._group_meshes(payload['meshes']).items():
            bones[bid]['poly_mesh'] = elements_to_bedrock(group, width, height)
    return {'format_version': '1.12.0', 'minecraft:geometry': [
        {'description': desc, 'bones': list(bones.values())}]}
