"""Blockbench spline segments and editable Blender handles.

Blockbench 5.2.4 Keyframe.getCatmullromLerp uses THREE.SplineCurve
(uniform tangents even for unevenly spaced keys). Blender handles are
absolute in frame/value space. Keep these calculations in seconds/BB axes.
"""
from bisect import bisect_left
from hashlib import sha256
import math

from .anim_bake import REFINE_TOL

EPSILON = 1/1200


def mode(left, right):
    a, b = left.get('interpolation', 'linear'), right.get('interpolation', 'linear')
    if a == 'step':
        return a
    for kind in ('catmullrom', 'bezier'):
        if kind in (a, b):
            return kind
    return 'linear'


def _out(key):
    return key.get('post', key['value'])


def controls(keys, i, loop):
    """Two (time vector, value vector) control points for one cubic segment."""
    a, b = keys[i:i+2]
    start, end = a['time'], b['time']
    span = end - start
    p, q = _out(a), b['value']
    if mode(a, b) == 'catmullrom':
        wrap = loop == 'loop' and len(keys) >= 3
        prev = keys[i-1] if i else keys[-2] if wrap else None
        following = keys[i+2] if i+2 < len(keys) else keys[1] if wrap else None
        l = _out(prev) if prev and 'post' not in a else p
        r = following['value'] if following and 'post' not in b else q
        return (([start + span/3]*3, [x+(y-z)/6 for x, y, z in zip(p, q, l)]),
                ([end - span/3]*3, [x-(y-z)/6 for x, y, z in zip(q, r, p)]))

    def handle(key, values, side, sign):
        if key.get('interpolation') != 'bezier':
            return [key['time']]*3, values
        dt = key.get('bezier_' + side + '_time', [.1*sign]*3)
        dv = key.get('bezier_' + side + '_value', [0]*3)
        return ([key['time'] + sign*min(span, max(0, sign*t)) for t in dt],
                [v+d for v, d in zip(values, dv)])
    return handle(a, p, 'right', 1), handle(b, q, 'left', -1)


def _cubic(a, b, c, d, t):
    u = 1-t
    return u*u*u*a + 3*u*t*(u*b + t*c) + t*t*t*d


def segment(keys, i, loop):
    a, b = keys[i:i+2]
    start, end = a['time'], b['time']
    p, q = _out(a), b['value']
    kind = mode(a, b)
    if kind == 'step':
        return lambda t: p if t < end else q
    if kind == 'linear':
        return lambda t: [x+(y-x)*(t-start)/(end-start) for x, y in zip(p, q)]
    (lt, lv), (rt, rv) = controls(keys, i, loop)
    if kind == 'catmullrom':
        return lambda t: [_cubic(x, l, r, y, (t-start)/(end-start))
                          for x, l, r, y in zip(p, lv, rv, q)]
    # Match the reference's 200 subdivisions, including steep handles.
    samples = [[(_cubic(start, lt[j], rt[j], end, k/200),
                 _cubic(p[j], lv[j], rv[j], q[j], k/200)) for k in range(201)]
               for j in range(3)]

    def evaluate(t):
        result = []
        for axis in samples:
            pos = min(200, max(1, bisect_left(axis, (t,))))
            x, v = axis[pos-1]
            y, w = axis[pos]
            result.append(v + (w-v)*min(1, max(0, (t-x)/(y-x))) if x < y else v)
        return result
    return evaluate


def linearize(keys, channel, loop, *, max_span=None, fps=None):
    """Adaptively sample unsupported segments. Retain exact source key times."""
    result = []
    tolerance = REFINE_TOL[channel] / (32 if fps else 4)
    for i, key in enumerate(keys):
        result.append(dict(key, interpolation='step' if key.get('interpolation') == 'step' else 'linear'))
        if i+1 == len(keys):
            continue
        other = keys[i+1]
        kind = mode(key, other)
        if kind == 'step' or (not max_span and kind == 'linear'):
            continue
        sample = segment(keys, i, loop)

        def refine(t, p, u, q, depth):
            if depth >= 14 or u-t < .0002:
                return
            split = max_span and max(abs(x-y) for x, y in zip(p, q)) > max_span
            for f in (.5, .25, .75):
                actual = sample(t + (u-t)*f)
                if split or any(abs(x+(y-x)*f-v) > tolerance for x, y, v in zip(p, q, actual)):
                    mid = (t+u)/2
                    value = sample(mid)
                    refine(t, p, mid, value, depth+1)
                    result.append(dict(time=round(mid, 8), value=value, interpolation='linear'))
                    refine(mid, value, u, q, depth+1)
                    break

        t, p = key['time'], _out(key)
        if fps and fps > 0:
            # Preserve the same frame grid the animator actually inspected.
            # Avoid creating nearly coincident keys at the original ends.
            for frame in range(math.ceil((t+EPSILON)*fps), math.ceil((other['time']-EPSILON)*fps)):
                u = frame / fps
                q = sample(u)
                refine(t, p, u, q, 0)
                result.append(dict(time=round(u, 8), value=q, interpolation='linear'))
                t, p = u, q
        refine(t, p, other['time'], other['value'], 0)
    return result


def native_keys(keys, channel, loop, rotated):
    """Prepare numeric import keys, including an outgoing point for a discontinuity."""
    if any('expr' in k for k in keys):
        return keys
    if channel == 'rotation' and rotated:
        # Rest removal is a matrix product, not a linear map of Euler values.
        keys = linearize(keys, channel, loop, max_span=3)
    elif rotated and channel == 'position' and any(k.get('interpolation') == 'bezier' for k in keys):
        keys = linearize(keys, channel, loop)
    result = []
    for i, key in enumerate(keys):
        current = dict(key)
        result.append(current)
        if 'post' in key:
            current['interpolation'] = 'step'
            gap = keys[i+1]['time']-key['time'] if i+1 < len(keys) else 1
            current = dict(value=key['post'], time=key['time'] + min(EPSILON, gap/2),
                           interpolation=key.get('interpolation', 'linear'))
            result.append(current)
        if i+1 < len(keys):
            kind = mode(key, keys[i+1])
            current['interpolation'] = kind
            if kind in ('bezier', 'catmullrom'):
                current['_handles'] = controls(keys, i, loop)
    return result


def signature(curves, pb, fps, loop, channel, expressions):
    """Guard source reuse against edits, retiming, rest changes and expression edits."""
    matrix = pb.bone.matrix_local
    parent = pb.bone.parent
    local = parent.matrix_local.inverted() @ matrix if parent else matrix
    items = [fps, loop, tuple(tuple(row) for row in local), expressions]
    if channel == 'rotation':
        items.append(pb.rotation_mode)
    for fc in sorted(curves, key=lambda c: c.array_index):
        items.append((fc.data_path, fc.array_index, fc.extrapolation, fc.mute))
        for key in fc.keyframe_points:
            items.append((tuple(key.co), key.interpolation, tuple(key.handle_left),
                          tuple(key.handle_right)))
    return sha256(repr(items).encode()).hexdigest()


def authored_bezier(curves, pb, fps, channel, *, start=1):
    """Export three aligned F-Curves as editable BB handles when representable.

    BB stores deltas per axis. An animated constraint, rotation-space
    conversion, mismatched time grids or overlapping handles requires baking.
    """
    from math import degrees
    if len(curves) != 3 or {fc.array_index for fc in curves} != {0, 1, 2}:
        return None
    if channel == 'rotation' and pb.rotation_mode != 'XZY':
        return None
    if channel != 'scale':
        parent = pb.bone.parent
        matrix = pb.bone.matrix_local
        local = parent.matrix_local.inverted() @ matrix if parent else matrix
        if any(abs(local[r][c]-int(r == c)) > 1e-6 for r in range(3) for c in range(3)):
            return None
    ordered = sorted(curves, key=lambda fc: (0, 2, 1)[fc.array_index])
    if any(fc.extrapolation != 'CONSTANT' for fc in ordered):
        return None
    if len({len(fc.keyframe_points) for fc in ordered}) != 1 or len(ordered[0].keyframe_points) < 2:
        return None
    factors = {'rotation': [-degrees(1), degrees(1), degrees(1)],
               'position': [-16, 16, 16], 'scale': [1]*3}[channel]
    result = []
    for points in zip(*(fc.keyframe_points for fc in ordered)):
        frame = points[0].co.x
        if frame < start or any(p.co.x != frame or p.interpolation != 'BEZIER' for p in points):
            return None
        key = dict(time=(frame-start)/fps, interpolation='bezier', bezier_linked=False,
                   value=[p.co.y*f for p, f in zip(points, factors)])
        for side in ('left', 'right'):
            handles = [getattr(p, 'handle_' + side) for p in points]
            key['bezier_' + side + '_time'] = [(h.x-frame)/fps for h in handles]
            key['bezier_' + side + '_value'] = [(h.y-p.co.y)*f for h, p, f in zip(handles, points, factors)]
        if result:
            prev = result[-1]
            gap = key['time'] - prev['time']
            if any(r < 0 or l > 0 or r-l > gap+1e-6
                   for r, l in zip(prev['bezier_right_time'], key['bezier_left_time'])):
                return None
        result.append(key)
    return result
