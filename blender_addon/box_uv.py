"""Bedrock box nets and pixel-aligned texture templates. Coordinates start at top left.

Behavior reference: Blockbench 5.2.4, js/texturing/texture_generator.js (template
palette, order and sizing) and js/outliner/types/cube.js (face directions).
The packer uses row bitsets, with the same tie-breaking order as the editor.
"""
from dataclasses import dataclass
import math

import numpy as np

from . import bedrock_uv

PALETTE = {
    'up':    ('b4d4e1', 'ecf8fd'), 'down':  ('536174', '6e788c'),
    'east':  ('43e88d', '7bffa3'), 'north': ('5bbcf4', '7bd4ff'),
    'west':  ('f48686', 'ffa7a4'), 'south': ('f8dd72', 'fff899'),
}
MAX_PIXELS = 4096
SIDES = tuple(PALETTE)
# Blender stores the number of PNG pixels per UV unit. Blockbench labels
# the same presets in pixels per 16-unit block.
DENSITIES = (1, 2, 4, 8, 16, 32)
BLOCKBENCH_SIZES = ('POWER', 'STEP16')
SIZING_MODES = ('TIGHT', 'SQUARE', *BLOCKBENCH_SIZES)


def sizing_mode(sizing=None, power=None):
    """Accept legacy power=True/False scripts and explicit canvas policies."""
    if sizing is None:
        return 'TIGHT' if power is None else ('POWER' if power else 'STEP16')
    if sizing not in SIZING_MODES:
        raise ValueError('画布尺寸选项无效')
    return sizing


def bounds(rect):
    u, v, x, y = rect
    return min(u, x), min(v, y), max(u, x), max(v, y)


def extent(rect):
    return abs(rect[2] - rect[0]), abs(rect[3] - rect[1])


def intersects(a, b):
    x0, y0, x1, y1 = bounds(a)
    u0, v0, u1, v1 = bounds(b)
    return max(u0, x0) < min(u1, x1) and max(v0, y0) < min(v1, y1)


def tile_bounds(faces):
    rects = [bounds(r) for r in faces.values()]
    return tuple(fn(r[i] for r in rects) for i, fn in enumerate((min, min, max, max)))


def move(rect, dx, dy):
    u, v, x, y = rect
    return (u+dx, v+dy, x+dx, y+dy)


def box_faces(size, offset=(0, 0), mirror=False):
    return {k: tuple(v['uv']) for k, v in bedrock_uv.faces(offset, size, mirror).items()}


@dataclass
class Island:
    """A whole cube net, or one independent face for shapes unsafe to unwrap."""
    key: str
    faces: dict
    # A box with negative extents can start to the left of its UV offset.
    box: bool = True

    @property
    def rect(self):
        return tile_bounds(self.faces)


def islands(key, size, mirror=False, *, required=None, sides=SIDES):
    """Use per-face UVs if flooring a tiny cube would erase a face, the signed
    net folds onto itself, or the source needs more texels than a box allows.
    required stores minimum (width, height) along local face axes in UV units.
    """
    if not all(math.isfinite(n) for n in size):
        raise ValueError(f'{key} 的尺寸无效')
    nets = box_faces(size, mirror=mirror)
    faces = {s: nets[s] for s in sides}
    if not faces:
        raise ValueError(f'{key} 没有可绘制的面')
    if (all(min(extent(r)) > 0 for r in faces.values())
            and not any(intersects(a, b) for i, a in enumerate(faces.values())
                        for b in list(faces.values())[:i])
            and all(all(got >= want for got, want in
                        zip(extent(r), (required or {}).get(s, (1, 1)))) for s, r in faces.items())):
        return [Island(key, faces)]
    # A sub-pixel face gets a paintable area. Never silently shrink imported art.
    result = []
    for side, rect in faces.items():
        w, h = (max(1, int(a), math.ceil(b)) for a, b in
                zip(extent(rect), (required or {}).get(side, (1, 1))))
        result.append(Island(key, {side: (0, 0, w, h)}, False))
    return result


def _leftmost_free(rows, width):
    # A set bit in blocked means a rectangle starting there hits some used
    # pixel in this band. Expand the bits to the left in O(log width).
    blocked = 0
    for row in rows:
        blocked |= row
    expanded = 1
    while expanded < width:
        step = min(expanded, width-expanded)
        blocked |= blocked >> step
        expanded += step
    return (blocked ^ (blocked+1)).bit_length()-1


class Packer:
    """Occupancy shared by new and appended templates, one bit per UV unit."""
    def __init__(self, limit=MAX_PIXELS, padding=False):
        self.rows = []
        self.width = self.height = 0
        self.limit = limit
        self.pad = int(padding)

    def reserve(self, rect):
        x, y, u, v = bounds(rect)
        x, y = max(0, math.floor(x)), max(0, math.floor(y))
        u, v = math.ceil(u), math.ceil(v)
        if u <= x or v <= y:
            return
        if max(u, v) > self.limit:
            raise ValueError('贴图超出尺寸限制，请降低像素密度或分批展开')
        self.width, self.height = max(self.width, u), max(self.height, v)
        bits = ((1 << (u-x+self.pad))-1) << x
        if len(self.rows) < v + self.pad:
            self.rows.extend([0] * (v+self.pad - len(self.rows)))
        for i in range(y, v+self.pad):
            self.rows[i] |= bits

    def fits(self, rect):
        """Test a preferred placement against the same padding used by place()."""
        x, y, u, v = bounds(rect)
        x, y, u, v = math.floor(x), math.floor(y), math.ceil(u), math.ceil(v)
        if min(x, y) < 0 or max(u, v) > self.limit or x >= u or y >= v:
            return False
        bits = ((1 << (u-x+self.pad))-1) << x
        return not any(row & bits for row in self.rows[y:v+self.pad])

    def place(self, w, h):
        w, h = int(w), int(h)
        if min(w, h) <= 0 or max(w, h) > self.limit:
            raise ValueError('UV 尺寸无效或超出贴图限制，请降低像素密度')
        best = None
        for y in range(min(self.limit-h, len(self.rows))+1):
            if best and y > best[0]:
                break
            x = _leftmost_free(self.rows[y:y+h+self.pad], w+self.pad)
            if x+w > self.limit:
                continue
            # For each expanding square, inspect (space,line) before (line,space).
            order = (max(x, y), min(x, y), int(x > y))
            if best is None or order < best:
                best, pos = order, (x, y)
        if best is None:
            raise ValueError('贴图无法容纳所有方块，请降低像素密度或减少选区')
        x, y = pos
        self.reserve((x, y, x+w, y+h))
        return pos


def arrange(parts, *, density=1, sizing=None, power=None, padding=False, reserved=(), minimum=(0, 0),
            preferred=None):
    """Pack once in UV units, then size the canvas without stretching any face."""
    sizing = sizing_mode(sizing, power)
    if density not in DENSITIES:
        raise ValueError('像素密度无效')
    allocator = Packer(MAX_PIXELS // density, padding)
    for rect in reserved:
        allocator.reserve(rect)

    def priority(item):
        w, h = extent(item.rect)
        return (0, -w-h) if item.box else (1, -w*h)

    mapping, offsets = {}, {}
    for part in sorted(parts, key=priority):
        rect = part.rect
        pos = preferred.get(part.key) if preferred and part.box else None
        if pos is not None and allocator.fits(move(rect, *pos)):
            dx, dy = pos
            allocator.reserve(move(rect, dx, dy))
        else:
            x, y = allocator.place(*extent(rect))
            dx, dy = int(x-rect[0]), int(y-rect[1])
        mapping.setdefault(part.key, {}).update(
            {k: move(r, dx, dy) for k, r in part.faces.items()})
        if part.box:
            offsets[part.key] = (dx, dy)
    size = (max(1, allocator.width, minimum[0]), max(1, allocator.height, minimum[1]))
    if sizing == 'SQUARE':
        size = (max(size),)*2
    elif sizing in BLOCKBENCH_SIZES:
        # Blockbench rounds in physical pixels, then derives the UV grid.
        n = max(size) * density
        edge = 1 << (n-1).bit_length() if sizing == 'POWER' else (n+15)//16*16
        size = (max(16, edge)//density,)*2
    if max(size)*density > MAX_PIXELS:
        raise ValueError('生成的贴图大于 4096 px，请降低像素密度')
    return size, mapping, offsets


def pack(parts, *, power=True, **options):
    """Original square template API used by the Blockbench reference tests."""
    size, mapping, offsets = arrange(parts, power=power, **options)
    return size[0], mapping, offsets


def paint_guide(canvas, side, rect, density=1, style='GUIDE', solid=(255, 255, 255, 255)):
    x, y, u, v = (round(c*density) for c in bounds(rect))
    slab = canvas[y:v, x:u]
    if style == 'SOLID':
        slab[:] = solid
    elif style == 'CLEAR':
        slab[:] = 0
    else:
        border, fill = PALETTE[side]
        slab[:] = (*bytes.fromhex(border), 255)
        if u-x > 2 and v-y > 2:
            slab[1:-1, 1:-1] = (*bytes.fromhex(fill), 255) if style == 'GUIDE' else 0


def transfer(canvas, target, source, corners, density=1):
    """Resample source by corresponding face corners, including rotations and flips.

    corners are absolute source pixel edges for the unrotated local corners
    (0,0), (1,0), (0,1). Handle top/down signed UVs via the destination signs.
    """
    x, y, u, v = (round(c*density) for c in bounds(target))
    w, h = u-x, v-y
    if not w or not h:
        return
    origin, right, down = np.asarray(corners, dtype=float)
    a = (np.arange(w) + .5)/w
    b = (np.arange(h) + .5)/h
    if target[0] > target[2]:
        a = 1-a
    if target[1] > target[3]:
        b = 1-b
    # Work in bands to bound peak memory on high-resolution texture packs.
    for first in range(0, h, 128):
        end = min(first+128, h)
        def index(axis, length):
            coords = (origin[axis] + a*(right-origin)[axis] +
                      b[first:end, None]*(down-origin)[axis])
            idx = np.floor(coords + 1e-6).astype(np.int32)
            return idx.clip(0, length-1), (idx >= 0) & (idx < length)
        ix, inside_x = index(0, source.shape[1])
        iy, inside_y = index(1, source.shape[0])
        band = canvas[y+first:y+end, x:u]
        band[:] = source[iy, ix]
        # Canvas drawImage clips the source. Clamping its outermost texel
        # instead would smear one edge color over the entire missing area.
        band[~(inside_x & inside_y)] = 0

