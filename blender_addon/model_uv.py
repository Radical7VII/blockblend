"""Box UV and signed cube editing in Blender object mode."""
from dataclasses import dataclass
import math

from . import bedrock_uv, box_uv, coord, cube_render, modeling, serialize_mc

TABLE = coord.face_corner_uv_map()
SIDES = {frozenset(corners): side for side, corners in TABLE.items()}
AXES = (0, 2, 1)
ORDER = 'blockblend_axis_order'


def is_cube(obj, arm=None):
    """Accept a native cuboid without assigning data during panel draw or selection."""
    if not obj or getattr(obj, 'type', None) != 'MESH' or (arm and obj.parent != arm):
        return False
    meta = obj.get('blockblend_bb')
    if meta and not meta.get('native'):
        return meta.get('type') != 'mesh'
    if (getattr(obj.data, 'shape_keys', None) or len(obj.data.vertices) != 8 or len(obj.data.polygons) != 6
            or any(m.show_viewport and m.type not in {'WEIGHTED_NORMAL', 'NORMAL_EDIT'}
                   for m in getattr(obj, 'modifiers', ()))):
        return False
    try:
        # An animated scale of zero at the playhead doesn't change topology.
        return len(faces(obj, (1, 1, 1))) == 6
    except ValueError:
        return False


def armature(obj):
    if obj and getattr(obj, 'type', None) == 'ARMATURE':
        return obj
    parent = getattr(obj, 'parent', None)
    return parent if parent and parent.type == 'ARMATURE' else None


def is_loose(obj):
    """Plain native boxes stay independent from any imported rig in the scene."""
    return (is_cube(obj) and armature(obj) is None
            and ('blockblend_bb' not in obj or obj['blockblend_bb'].get('native', False)))


def ensure_metadata(obj):
    """Only an explicit model edit needs persistent Bedrock properties."""
    if not obj.get('blockblend_bb'):
        assert_editable(obj)
        if not is_cube(obj):
            raise ValueError(f'{obj.name} 需要规则的六面立方体')
        modeling.assign_cube_id(obj, dict(native=True, size=list(dimensions(obj)),
            mirror=False, inflate=0.0, uv_convention='blockbench'))
    return obj['blockblend_bb']


def assert_editable(obj):
    if (obj.mode != 'OBJECT' or not getattr(obj, 'is_editable', True)
            or not getattr(obj.data, 'is_editable', True)):
        raise ValueError(f'请在物体模式下选择可编辑方块，{obj.name} 当前不可编辑')
    if obj.data.shape_keys:
        raise ValueError(f'{obj.name} 带形态键，无法作为规则方块编辑')


def resolution(obj):
    meta = obj.get('blockblend_bb', {})
    size = serialize_mc._mc_texture_size(obj, meta.get('texture_size'), meta.get('texture'))
    if size:
        return tuple(size)
    arm = armature(obj)
    if arm and arm.get('blockblend_texture_size'):
        return tuple(arm['blockblend_texture_size'])
    x, y, z = map(abs, dimensions(obj))
    edge = 1 << (math.ceil(max(16, 2*(x+z), z+y))-1).bit_length()
    return edge, edge


def dimensions(obj):
    return dimensions_at_scale(obj, obj.scale)


def dimensions_at_scale(obj, scale):
    meta = obj.get('blockblend_bb', {})
    inflate = serialize_mc.get_cube_inflate(obj)
    signs = cube_render.signs(meta.get('size', (1, 1, 1)), inflate)
    size = serialize_mc._size_origin_from_verts([v.co for v in obj.data.vertices],
                                               scale, [0]*3, signs, inflate)[0]
    return tuple(round(bedrock_uv.grid_value(v), 5) for v in size)


@dataclass
class Face:
    side: str
    index: int
    # Map a logical corner of the Blockbench face to its Blender loop.
    loops: dict

    def pixels(self, mesh, size):
        layer = mesh.uv_layers.active
        if layer is None:
            return {}
        return {corner: coord.bl_uv_to_bb(*layer.data[i].uv, *size)
                for corner, i in self.loops.items()}

    def rect(self, mesh, size):
        corners = self.pixels(mesh, size)
        return box_uv.tile_bounds({key: (*p, *p) for key, p in corners.items()}) if corners else None


def corner_bits(obj, scale=None):
    """Resolve by shape, not polygon order. Negative scales, signed extents,
    off-center pivots, flipped normals and mirrored mesh copies are supported.
    """
    mesh = obj.data
    if len(mesh.vertices) != 8 or not 1 <= len(mesh.polygons) <= 6:
        raise ValueError(f'{obj.name} 需要八个角的方块网格')
    meta = obj.get('blockblend_bb', {})
    signs = cube_render.signs(meta.get('size', (1, 1, 1)), serialize_mc.get_cube_inflate(obj))
    order = obj.get(ORDER, signs)
    if scale is None:
        scale = obj.scale
    coords = [tuple(v.co) for v in mesh.vertices]
    lo, hi = [tuple(fn(c[i] for c in coords) for i in range(3)) for fn in (min, max)]
    result = []
    for vi, co in enumerate(coords):
        bits = []
        for index, axis in enumerate(AXES):
            if abs(scale[axis]) < 1e-8:
                raise ValueError(f'{obj.name} 有零缩放，请先恢复缩放')
            if hi[axis]-lo[axis] < 1e-8:
                high = bool(vi & (4 >> axis)) == (order[index] > 0)
            else:
                if min(hi[axis]-co[axis], co[axis]-lo[axis]) > 1e-6:
                    raise ValueError(f'{obj.name} 已编辑为非规则方块')
                high = (hi[axis]-co[axis] < co[axis]-lo[axis]) == (signs[index] > 0)
            # Blender local X points to negative Blockbench X.
            bits.append(int(high ^ (index == 0) ^ (scale[axis] < 0)))
        result.append(tuple(bits))
    if len(set(result)) != 8:
        raise ValueError(f'{obj.name} 的八个角无法唯一对应')
    return result


def faces(obj, scale=None):
    bits = corner_bits(obj, scale)
    result = {}
    for p in obj.data.polygons:
        side = SIDES.get(frozenset(bits[vi] for vi in p.vertices))
        if side is None or side in result or len(p.vertices) != 4:
            raise ValueError(f'{obj.name} 中存在不规则面，无法展开箱型 UV')
        result[side] = Face(side, p.index, {TABLE[side][bits[vi]]: li
                             for vi, li in zip(p.vertices, p.loop_indices)})
    return result


def write_loops(layer, refs, mapping, size):
    w, h = size
    for side, face in refs.items():
        rect = mapping[side]
        for (u, v), loop in face.loops.items():
            layer.data[loop].uv = (rect[u*2]/w, 1-rect[1+v*2]/h)


def write_uv(obj, mapping, size, *, offset=None, mirror=None):
    """Write the actual active UV layer and compatible Blockbench metadata."""
    assert_editable(obj)
    w, h = size
    if min(w, h) <= 0:
        raise ValueError('贴图尺寸必须为正数')
    if obj.data.users > 1:
        obj.data = obj.data.copy()
    mesh = obj.data
    refs = faces(obj)
    if set(refs) - mapping.keys():
        raise ValueError('贴图缺少方块的可见面')
    layer = mesh.uv_layers.active or mesh.uv_layers.new(name='UVMap')
    layer.active_render = True
    write_loops(layer, refs, mapping, size)
    meta = ensure_metadata(obj)
    meta['size'] = list(dimensions(obj))
    meta['uv_convention'] = 'blockbench'
    meta['texture_size'] = list(size)
    meta['uv'] = {s: list(r) for s, r in mapping.items() if s in refs}
    if mirror is not None:
        meta['mirror'] = bool(mirror)
    if offset is None or len(refs) != 6:
        if 'box_uv' in meta:
            del meta['box_uv']
    else:
        meta['box_uv'] = list(offset)
    if len(refs) != 6:
        meta['uv_faces'] = {s: dict(uv=list(mapping.get(s, [0]*4)), enabled=s in refs,
                                     rotation=0) for s in TABLE}
    elif 'uv_faces' in meta:
        del meta['uv_faces']
    mesh.update()
    serialize_mc.clear_size_cache()


def box_map(obj, offset=None, mirror=None, *, check=True):
    meta = obj.get('blockblend_bb', {})
    if offset is None:
        offset = meta.get('box_uv')
    if mirror is None:
        mirror = bool(meta.get('mirror', False))
    parts = box_uv.islands(obj.name, dimensions(obj), mirror)
    if check and not parts[0].box:
        raise ValueError(f'{obj.name} 展开会折叠或重叠，请用贴图模板保留逐面 UV')
    net = box_uv.box_faces(dimensions(obj), mirror=mirror)
    if offset is None:
        x, y, _, _ = box_uv.tile_bounds(net)
        offset = (-x, -y)
    return {s: box_uv.move(r, *offset) for s, r in net.items()}, tuple(offset), mirror


def apply_box(obj, offset=None, mirror=None, *, check=True):
    net, offset, mirror = box_map(obj, offset, mirror, check=check)
    write_uv(obj, net, resolution(obj), offset=offset, mirror=mirror)


def current_offset(obj, size=None, *, refs=None):
    """Read the actual UV layer after native G/undo. Never revive a split face."""
    if not obj or obj.get('blockblend_bb', {}).get('box_uv') is None:
        return None
    if not obj.data.uv_layers.active:
        return None
    try:
        if refs is None:
            refs = faces(obj)
        if len(refs) != 6:
            return None
        net = box_uv.box_faces(size or dimensions(obj), mirror=obj['blockblend_bb'].get('mirror'))
        tex = resolution(obj)
        result = None
        for side, face in refs.items():
            rect = net[side]
            for (u, v), (x, y) in face.pixels(obj.data, tex).items():
                du, dv = x-rect[u*2], y-rect[1+v*2]
                if result is None:
                    result = (round(du, 5), round(dv, 5))
                elif max(abs(du-result[0]), abs(dv-result[1])) > 1e-4:
                    return None
        return result
    except ValueError:
        return None


def resized_offset(offset, old, new, texture_size):
    # Bidirectional Cube.resize adjusts U for width and depth, V for depth.
    # Retain a previously in-bounds footprint if it still fits the image.
    dx = math.ceil(old[0]-new[0]-1e-6)
    dz = math.ceil(old[2]-new[2]-1e-6)
    result = [offset[0]+dx+dz, offset[1]+dz]
    before = box_uv.tile_bounds(box_uv.box_faces(old, offset))
    after = box_uv.tile_bounds(box_uv.box_faces(new))
    for i, limit in enumerate(texture_size):
        if before[i] >= 0 and before[i+2] <= limit:
            hi = limit - after[i+2]
            result[i] = max(-after[i], min(hi, result[i])) if hi >= -after[i] else offset[i]
    return tuple(result)


def resize(obj, size):
    """Edit signed dimensions about the box center, preserving its bone pivot."""
    assert_editable(obj)
    if not all(math.isfinite(n) for n in size):
        raise ValueError('尺寸包含无效值')
    logical = corner_bits(obj)
    old = dimensions(obj)
    offset = current_offset(obj, old)
    is_box = offset is not None
    if is_box and not box_uv.islands(obj.name, size)[0].box:
        raise ValueError('该尺寸会令箱型 UV 折叠，请先转为逐面 UV')
    meta = ensure_metadata(obj)
    if obj.data.users > 1:
        obj.data = obj.data.copy()
    mesh = obj.data
    inflate = serialize_mc.get_cube_inflate(obj)
    old_signs = cube_render.signs(meta['size'], inflate)
    new_signs = cube_render.signs(size, inflate)
    center = [(min(v.co[i] for v in mesh.vertices)+max(v.co[i] for v in mesh.vertices))*.5
              for i in range(3)]
    if ORDER not in obj:
        obj[ORDER] = list(old_signs)
    for vertex, bits in zip(mesh.vertices, logical):
        for i, axis in enumerate(AXES):
            direction = (1 if bits[i] else -1) * (-1 if i == 0 else 1)
            vertex.co[axis] = center[axis]+direction*(size[i]+2*inflate)/(32*obj.scale[axis])
    meta['size'] = list(size)
    mesh.update()
    flip = sum(a != b for a, b in zip(old_signs, new_signs)) % 2
    cube_render.update_winding(obj, actual_inward=bool(obj.get(cube_render.INWARD)) ^ bool(flip))
    if is_box:
        apply_box(obj, resized_offset(offset, old, size, resolution(obj)))
        if tuple(old) != tuple(size):
            import bpy
            from . import texture_template
            texture_template.reflow(bpy.context.scene, {obj: (old, offset)})
    serialize_mc.clear_size_cache()

