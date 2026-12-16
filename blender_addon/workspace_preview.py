"""Orthographic Bedrock previews, using straight RGBA textures with a top-left origin."""
from itertools import product
from math import cos, radians, sin

import numpy as np

from . import bedrock_uv, coord, polymesh
from .exporter_geo import _matrix

SIZE = 160
UNIT = np.array(list(product((0., 1.), repeat=3)))
FACES = (('east', 0, 1, 2), ('down', 0, 4, 1), ('north', 0, 2, 4),
         ('west', 7, 6, 5), ('up', 7, 3, 6), ('south', 7, 5, 3))
CORNERS = coord.face_corner_uv_map()
BITS = [(1-x, y, z) for x, y, z in UNIT.astype(int)]


def camera(yaw=25, elevation=14):
    """Orthographic front three-quarter view. World Y always projects straight up."""
    a, b = radians(yaw), radians(elevation)
    right = (cos(a), 0, -sin(a))
    up = (sin(a)*sin(b), cos(b), cos(a)*sin(b))
    toward_eye = (-sin(a)*cos(b), sin(b), -cos(a)*cos(b))
    return np.array((right, up, toward_eye))


def transform(part):
    # Conjugate jsonimport's Blender XZY rotation by its Y/Z basis swap.
    x, y, z = part.get('rotation') or [0]*3
    return _matrix(dict(rotation=(-x, y, -z), pivot=part.get('pivot') or [0]*3))


def geometry_parts(model, textured, resolution):
    bones = {b['name']: b for b in model['bones']}
    matrices = {}

    def world(name):
        if name not in matrices:
            bone = bones[name]
            parent = bone.get('parent')
            matrices[name] = np.eye(4)
            matrices[name] = (world(parent) if parent in bones else np.eye(4)) @ transform(bone)
        return matrices[name]

    for name, bone in bones.items():
        for cube in bone.get('cubes', []):
            size = np.asarray(cube['size'])
            pad = cube.get('inflate', bone.get('inflate', 0))
            points = cube['origin'] + UNIT * (size + 2 * pad) - pad
            matrix = world(name) @ transform(cube)
            faces = None
            if textured:
                faces = bedrock_uv.face_data(cube.get('uv', [0, 0]), size,
                                             cube.get('mirror', bone.get('mirror', False)))
            yield points @ matrix[:3, :3].T + matrix[:3, 3], faces, FACES
        if bone.get('poly_mesh'):
            mesh = polymesh.bedrock_to_element(bone['poly_mesh'], *resolution)
            vertices = list(mesh['vertices'])
            indices = {v: i for i, v in enumerate(vertices)}
            triangles, coords = [], {}
            for face in mesh['faces'].values():
                corners = face['vertices']
                for i in range(1, len(corners)-1):
                    keys = (corners[0], corners[i], corners[i+1])
                    idx = len(triangles)
                    triangles.append((idx, *(indices[k] for k in keys)))
                    coords[idx] = np.array([face['uv'][k] for k in keys])
            if triangles:
                points = np.array(list(mesh['vertices'].values())) * (-1, 1, 1)
                matrix = world(name)
                yield points @ matrix[:3, :3].T + matrix[:3, 3], coords if textured else None, triangles


def sample(texture, resolution, face, side, indices, s, t):
    if isinstance(side, int):
        a, b, c = face
    else:
        turns = int(face.get('rotation', 0)) // 90
        corners = [coord.rot_uv_corner(CORNERS[side][BITS[i]], turns) for i in indices]
        a, b, c = face['uv'] + np.array(corners) * face['uv_size']
    uv = a + s[:, None] * (b-a) + t[:, None] * (c-a)
    h, w = texture.shape[:2]
    x, y = np.floor(uv / resolution * (w, h)).astype(int).T
    return texture[y % h, x % w].copy()


def composite(fragments):
    """Sort per pixel, not per cube. Cutouts reveal farther surfaces."""
    output = np.zeros((SIZE * SIZE, 4), dtype=np.float32)
    if fragments:
        pixels, depth, colors = (np.concatenate(values) for values in zip(*fragments))
        order = np.lexsort((-depth, pixels))
        ids = pixels[order]
        starts = np.flatnonzero(np.r_[True, ids[1:] != ids[:-1]])
        ends = np.r_[starts[1:], len(ids)]
        while starts.size:
            index = ids[starts]
            front = output[index]
            back = colors[order[starts]]
            weight = (1 - front[:, 3]) * back[:, 3]
            front[:, :3] += weight[:, None] * back[:, :3]
            front[:, 3] += weight
            output[index] = front
            starts += 1
            keep = (starts < ends) & (front[:, 3] < .99999)
            starts, ends = starts[keep], ends[keep]
        output[:, :3] /= np.maximum(output[:, 3:], 1.e-8)
    return output.reshape(SIZE, SIZE, 4)


def render(model, texture=None):
    desc = model.get('description', {})
    resolution = np.array([desc.get('texture_width') or 16, desc.get('texture_height') or 16])
    geometry = list(geometry_parts(model, texture is not None, resolution))
    if not geometry:
        return None
    view = camera()
    points = np.concatenate([part[0] for part in geometry]) @ view.T
    lo, hi = points.min(0), points.max(0)
    scale = (SIZE - 14) / max(*(hi - lo)[:2], 0.01)
    points = (points - (hi + lo) / 2) * scale + SIZE / 2
    yy, xx = np.mgrid[0:SIZE, 0:SIZE] + 0.5
    fragments = []
    offset = 0
    for vertices, faces, surfaces in geometry:
        part = points[offset:offset+len(vertices)]
        offset += len(vertices)
        for side, a, b, c in surfaces:
            if faces is not None and side not in faces:
                continue
            origin = part[a]
            u, v = part[b] - origin, part[c] - origin
            det = u[0]*v[1] - u[1]*v[0]
            if abs(det) < 0.001:
                continue
            corners = np.array([origin, part[b], part[c], origin if isinstance(side, int) else origin + u + v])
            x, y = np.maximum(corners.min(0)[:2].astype(int), 0)
            w, h = np.minimum(corners.max(0)[:2].astype(int) + 1, SIZE)
            region = np.s_[y:h, x:w]
            dx, dy = xx[region] - origin[0], yy[region] - origin[1]
            s, t = (dx*v[1] - dy*v[0])/det, (dy*u[0] - dx*u[1])/det
            inside = (s >= 0) & (s < 1) & (t >= 0) & (t < 1)
            if isinstance(side, int):
                inside &= s + t <= 1
            j, i = np.nonzero(inside)
            if not len(i):
                continue
            s, t = s[j, i], t[j, i]
            z = origin[2] + s*u[2] + t*v[2]
            normal = np.cross(u, v) / det
            light = max(0, normal @ [-0.4, 0.75, 0.5] / np.linalg.norm(normal))
            if faces is not None:
                rgba = sample(texture, resolution, faces[side], side, (a, b, c), s, t)
                rgba[:, :3] *= 0.7 + 0.3 * light
            else:
                value = 0.34 + 0.6 * light
                rgba = np.tile([value * .68, value * .86, value, 1.], (len(i), 1))
            keep = rgba[:, 3] > 0
            if keep.any():
                fragments.append((((j+y)*SIZE + i+x)[keep], z[keep], rgba[keep]))
    return composite(fragments)


def read_texture(path):
    """Use Blender's PNG decoder outside draw handlers, without retaining an Image."""
    import bpy
    image = bpy.data.images.load(str(path), check_existing=False)
    try:
        width, height = image.size
        if not width or not height:
            raise ValueError('无法读取 PNG')
        pixels = np.empty(width * height * 4, dtype=np.float32)
        image.pixels.foreach_get(pixels)
        rgba = pixels.reshape(height, width, 4)
        rgb = rgba[:, :, :3]
        np.clip(rgb, 0, 1, out=rgb)
        rgb[:] = np.where(rgb <= .0031308, rgb * 12.92, 1.055 * rgb ** (1/2.4) - .055)
        return rgba[::-1]
    finally:
        bpy.data.images.remove(image)
