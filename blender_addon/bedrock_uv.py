"""Convert Bedrock UVs at the file boundary; use v0.2.0's BB corner projection."""


def face_data(uv, size, mirror=False):
    """Rectangles for jsonimport._apply_bb_cube_uv, including signed face sizes."""
    if not isinstance(uv, dict):
        from .jsonimport import _bb_default_uv_for
        result = _bb_default_uv_for([round(v, 4) for v in size], mirror)
        for face in result.values():
            face['uv'][0] += uv[0]
            face['uv'][1] += uv[1]
        return result
    result = {}
    for side, face in uv.items():
        u, v = face['uv']
        if 'uv_size' in face:
            w, h = face['uv_size']
        else:
            w = size[2] if side in ('east', 'west') else size[0]
            h = size[2] if side in ('up', 'down') else size[1]
        if side in ('up', 'down'):
            u, v, w, h = u+w, v+h, -w, -h
        result[side] = dict(uv=[u, v], uv_size=[w, h], rotation=face.get('uv_rotation', 0))
    return result


def faces(uv, size, mirror=False):
    result = {}
    for side, face in face_data(uv, size, mirror).items():
        u, v = face['uv']
        w, h = face['uv_size']
        result[side] = dict(uv=[u, v, u+w, v+h], rotation=face.get('rotation', 0))
    return result


def bedrock_faces(mapping):
    result = {}
    for side, face in mapping.items():
        if face.get('enabled') is False:
            continue
        x, y, u, v = face['uv']
        rotation = face.get('rotation', 0) % 360
        if (side in ('up', 'down')) != (rotation == 180):
            x, y, u, v = u, v, x, y
        result[side] = {'uv': [x, y], 'uv_size': [u - x, v - y]}
        if rotation in (90, 270):
            result[side]['uv_rotation'] = rotation
    return result


def matches(mapping, reference):
    """Compare actual corners: a normalized 180° turn may reverse both axes."""
    if not mapping or mapping.keys() != reference.keys():
        return False
    for side, face in mapping.items():
        other = reference[side]
        turns = (face.get('rotation', 0) - other.get('rotation', 0)) % 360
        if turns not in (0, 180):
            return False
        rect = face['uv']
        if turns:
            rect = rect[2:] + rect[:2]
        if any(abs(a-b) > 0.0001 for a, b in zip(rect, other['uv'])):
            return False
    return True
