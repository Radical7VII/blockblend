"""Dependency discovery and piecewise-linear animation baking, without Blender."""

import math
import re
from bisect import bisect_right

from .coord import rotation_delta_near

PREVIEW_TRACK_PREFIX = "__blockblend_preview__"
REFINE_TOL = {"rotation": 0.25, "position": 0.02, "scale": 0.005}
RDP_TOL = {"rotation": 0.15, "position": 0.015, "scale": 0.003}
MIN_STEP = 0.25
JUMP_PROBE = 1e-4
BONE_PATH = re.compile(r'pose\.bones\["((?:[^"\\]|\\.)*)"\](?=[.\[])')


def bone_name(curve):
    match = BONE_PATH.match(getattr(curve, "data_path", ""))
    return re.sub(r'\\(["\\])', r'\1', match[1]) if match else None


def constant_boundaries(curves):
    frames = set()
    for fc in curves:
        points = key_points(fc)
        frames.update(right[0] for left, right in zip(points, points[1:])
                      if left[2] == "CONSTANT" and left[1] != right[1])
    return frames


def active(curve):
    return not getattr(curve, "mute", False) and getattr(curve, "is_valid", True)


def has_active_modifiers(fc):
    return any(not getattr(mod, "mute", False) for mod in getattr(fc, "modifiers", ()))


def action_curves(action, slot=None):
    legacy = getattr(action, "fcurves", None)
    if legacy is not None:
        return list(legacy)
    return [fc for layer in getattr(action, "layers", ())
            for strip in layer.strips
            for bag in getattr(strip, "channelbags", ())
            if slot is None or bag.slot_handle == slot.handle
            for fc in bag.fcurves]


def key_points(fc):
    return sorted((float(kp.co[0]), float(kp.co[1]),
                   getattr(kp, "interpolation", "LINEAR"))
                  for kp in getattr(fc, "keyframe_points", ()))


def active_nla_strips(arm, preview_prefix=PREVIEW_TRACK_PREFIX):
    ad = getattr(arm, "animation_data", None)
    if not getattr(ad, "use_nla", False):
        return []
    tracks = list(getattr(ad, "nla_tracks", ()))
    user_tracks = [track for track in tracks
                   if not track.name.startswith(preview_prefix)
                   and not getattr(track, "mute", False)]
    solo_tracks = [track for track in user_tracks if getattr(track, "is_solo", False)]
    return [strip for track in (solo_tracks or user_tracks)
            for strip in getattr(track, "strips", ())
            if not getattr(strip, "mute", False)]


def nla_sample_markers(strips):
    """Find scene-space anchors and step boundaries for ordinary NLA clips."""
    samples, jumps = set(), set()
    for strip in strips:
        first, last = float(strip.frame_start), float(strip.frame_end)
        jumps.update((first, last))
        curves = action_curves(getattr(strip, "action", None),
                               getattr(strip, "action_slot", None))
        if not curves or getattr(strip, "use_animated_time", False):
            samples.update(f for fc in getattr(strip, "fcurves", ())
                           for f, _, _ in key_points(fc) if first <= f <= last)
            continue
        start, end = strip.action_frame_start, strip.action_frame_end
        scale = strip.scale
        reverse = strip.use_reverse
        keyframes = {f for fc in curves if active(fc) for f, _, _ in key_points(fc)}
        discontinuities = constant_boundaries(fc for fc in curves if active(fc))
        for cycle in range(math.ceil(strip.repeat)):
            offset = first + cycle * (end - start) * scale
            for frame in keyframes:
                if start <= frame <= end:
                    f = offset + (end - frame if reverse else frame - start) * scale
                    if first <= f <= last:
                        samples.add(f)
                        if frame in discontinuities:
                            jumps.add(f)
            if cycle and first <= offset <= last:
                jumps.add(offset)
    return samples, jumps


def _pose_bones(arm):
    bones = getattr(getattr(arm, "pose", None), "bones", ())
    return bones.values() if isinstance(bones, dict) else bones


def synced_parent(bone, managed):
    parent = getattr(bone, "parent", None)
    while parent is not None and parent.name not in managed:
        parent = getattr(parent, "parent", None)
    return parent


def _constraints(pb, animated_paths):
    for con in getattr(pb, "constraints", ()):
        if getattr(con, "mute", False):
            continue
        if (getattr(con, "influence", 1.0) > 1e-6
                or (hasattr(con, "path_from_id")
                    and con.path_from_id("influence") in animated_paths)):
            yield con


def _ik_chain(pb, con):
    remaining = getattr(con, "chain_count", 0) or math.inf
    if not getattr(con, "use_tail", True):
        pb = getattr(pb, "parent", None)
    while pb is not None and remaining:
        yield pb.name
        pb = getattr(pb, "parent", None)
        remaining -= 1


def collect_ik_chain_bones(arm, bone_id_by_name, animated_paths=()):
    related = set()
    for pb in _pose_bones(arm):
        for con in _constraints(pb, animated_paths):
            if con.type != "IK":
                continue
            related.update(_ik_chain(pb, con))
            for target, subtarget in (("target", "subtarget"), ("pole_target", "pole_subtarget")):
                if getattr(con, target, None) == arm:
                    related.add(getattr(con, subtarget, ""))
    return related.intersection(bone_id_by_name)


def discover_dependencies(action, arm, managed, *, include_nla=True, slot=None):
    """Return managed bones whose full local transforms need evaluated sampling."""
    ad = getattr(arm, "animation_data", None)
    drivers = [fc for fc in getattr(ad, "drivers", ()) if active(fc)]
    strips = active_nla_strips(arm) if include_nla else []
    nla_curves = [fc for strip in strips
                  for fc in action_curves(getattr(strip, "action", None),
                                          getattr(strip, "action_slot", None))
                  if active(fc)]
    driven = {bone_name(fc) for fc in drivers + nla_curves}
    paths = {fc.data_path for fc in drivers + nla_curves + action_curves(action, slot)
             if active(fc)}
    extra = collect_ik_chain_bones(arm, managed, paths)
    for pb in _pose_bones(arm):
        if pb.name not in managed:
            continue
        parent = getattr(pb, "parent", None)
        while parent is not None and parent.name in managed:
            parent = getattr(parent, "parent", None)
        if pb.name in driven or any(_constraints(pb, paths)) or parent is not None:
            extra.add(pb.name)
    return extra


def collect_active_frame_span(action, arm, scene, preview_prefix=PREVIEW_TRACK_PREFIX,
                              *, include_nla=True, slot=None):
    curves = [fc for fc in action_curves(action, slot) if active(fc)]
    ad = getattr(arm, "animation_data", None)
    drivers = [fc for fc in getattr(ad, "drivers", ()) if active(fc)]
    frames = {f for fc in curves + drivers for f, _, _ in key_points(fc)}
    frames.update(float(point.co[0]) for fc in curves
                  for point in getattr(fc, "sampled_points", ()))
    for strip in active_nla_strips(arm, preview_prefix) if include_nla else ():
        frames.update((float(strip.frame_start), float(strip.frame_end)))
    if not frames and (drivers or any(has_active_modifiers(fc) for fc in curves)):
        if getattr(action, "use_frame_range", False):
            frames.update(action.frame_range)
        else:
            frames.update((float(scene.frame_start), float(scene.frame_end)))
    return (min(frames), max(frames)) if frames else None


def expanded_bake_frames(frames):
    frames = set(frames or ())
    if frames:
        frames.update(range(math.ceil(min(frames)), math.floor(max(frames)) + 1))
    return frames


def is_clean_direct_channel(interpolations, *, affected=False, modifiers=False,
                            rotation_mode="XZY", rest_rotation=(), non_euler=False,
                            max_jump=0.0):
    return (not affected and not modifiers and not non_euler
            and rotation_mode == "XZY" and all(abs(v) <= 1e-4 for v in rest_rotation)
            and max_jump <= math.pi
            and set(interpolations) in (set(), {"LINEAR"}, {"CONSTANT"}))


def continuous_rotation(value, previous=None, rest=()):
    if previous is None:
        return value if value is not None else [0.0, 0.0, 0.0]
    if value is None:
        return previous
    delta = rotation_delta_near(value, previous)
    for i, turn in enumerate(delta):
        if turn == -180 and value[i] > previous[i]:
            delta[i] = 180
    if rest:
        alternate = [value[0] + 180, 180 - value[1] - 2 * rest[1], value[2] + 180]
        other = rotation_delta_near(alternate, previous)
        if sum(v * v for v in other) < sum(v * v for v in delta):
            delta = other
    return [a + b for a, b in zip(previous, delta)]


def has_singular_scale(matrix, threshold=1e-5):
    # Matrix columns are the scaled basis axes in Blender's transform convention.
    axes = [tuple(float(matrix[row][col]) for row in range(3)) for col in range(3)]
    lengths = [math.hypot(*axis) for axis in axes]
    if min(lengths) < threshold:
        return True
    # Inherited shear can make columns collinear even when no column is short.
    a, b, c = ([v / length for v in axis] for axis, length in zip(axes, lengths))
    determinant = (a[0] * (b[1] * c[2] - b[2] * c[1])
                   + a[1] * (b[2] * c[0] - b[0] * c[2])
                   + a[2] * (b[0] * c[1] - b[1] * c[0]))
    return abs(determinant) < threshold


def _error(f, value, f0, v0, f1, v1, rotation, position):
    weight = (f - f0) / (f1 - f0)
    error = [abs(x - (a + (b - a) * weight)) for x, a, b in zip(value, v0, v1)]
    if rotation:
        # The sum of Euler axis errors bounds the angular difference.
        return sum(error)
    return math.hypot(*error) if position else max(error)


def _distance(left, right):
    return max(abs(a - b) for a, b in zip(left, right))


def constant_jump(evaluate, frame, post, tolerance, *, rotation=False):
    pre = evaluate(frame - JUMP_PROBE)
    if pre is None:
        return None
    if rotation:
        pre = continuous_rotation(pre, post)
    return pre if _distance(pre, post) > tolerance else None


def adaptive_sample(frames, evaluate, tolerance, min_step=MIN_STEP, *, rotation=False,
                    position=False, previous=None, rest_rotation=()):
    """Refine integer/anchor intervals using midpoint and quarter-point error probes."""
    frames = sorted(set(frames))
    if not frames:
        return {}

    def value(f, reference):
        raw = evaluate(f)
        return continuous_rotation(raw, reference, rest_rotation) if rotation else raw

    samples = {frames[0]: value(frames[0], previous)}

    def refine(left, v0, right):
        v1 = value(right, v0)
        step = right - left
        if step >= 2 * min_step * (1 - 1e-9):
            middle = (left + right) / 2
            probes = (middle, (left + middle) / 2, (middle + right) / 2)
            if (rotation and any(abs(a - b) > 120 for a, b in zip(v0, v1))) or any(
                _error(f, value(f, v0), left, v0, right, v1, rotation, position) > tolerance for f in probes
            ):
                vm = refine(left, v0, middle)
                return refine(middle, vm, right)
        samples[right] = v1
        return v1

    for left, right in zip(frames, frames[1:]):
        refine(left, samples[left], right)
    return samples


def rdp_simplify(samples, tolerance, pinned=(), *, rotation=False, position=False):
    """Bound error at every sample using time-parametrized linear interpolation."""
    frames = sorted(samples)
    if len(frames) < 3:
        return dict(samples)
    keep = {0, len(frames) - 1}
    keep.update(i for i, f in enumerate(frames) if f in pinned)
    anchors = sorted(keep)
    pending = list(zip(anchors, anchors[1:]))
    while pending:
        lo, hi = pending.pop()
        if hi <= lo + 1:
            continue
        a, b = frames[lo], frames[hi]
        error, split = max(
            (_error(frames[i], samples[frames[i]], a, samples[a], b, samples[b],
                    rotation, position), i)
            for i in range(lo + 1, hi)
        )
        if error > tolerance or (rotation and _distance(samples[a], samples[b]) > 180):
            keep.add(split)
            pending.extend(((lo, split), (split, hi)))
    return {frames[i]: samples[frames[i]] for i in sorted(keep)}


def bake_channel(evaluate, curves, frames, channel, *, affected=False,
                 modifiers=False, rotation_mode="XZY", rest_rotation=(),
                 non_euler=False, subframes=True, loop_end=None,
                 jump_frames=(), sample_frames=(), linear_extrapolation=(),
                 authored_euler=False, file_export=False, file_fps=None):
    """Return frame -> (incoming value, optional outgoing value, interpolation)."""
    rotation = channel == "rotation"
    position = channel == "position"
    rotation_rest = () if authored_euler else rest_rotation or (0.0, 0.0, 0.0)
    tolerance = REFINE_TOL[channel]
    rdp_tolerance = RDP_TOL[channel]
    # Reserve error budget for RDP and the wire format's time/value rounding.
    probe_tol = min(tolerance, {"rotation": 0.035, "position": 0.003,
                                "scale": 0.001}[channel])
    if file_export:
        # A small angular simplification error at the root becomes visibly
        # larger at the tip of a long chain. Keep sampled frames effectively
        # exact in files, without inflating the live sync stream.
        rdp_tolerance = {"rotation": .0001, "position": .00001, "scale": .000005}[channel]
        probe_tol = {"rotation": .01, "position": .001, "scale": .00025}[channel]
    ordered = sorted(frames)
    if not ordered:
        return {}
    output = {}
    previous = None
    baked_any = affected or modifiers

    def intervals():
        yield from zip(ordered, ordered[1:])
        if baked_any and loop_end is not None and loop_end > ordered[-1] + 1e-6:
            yield ordered[-1], loop_end

    for left, right in intervals():
        interps = set()
        jump_at_right = right in jump_frames
        last_interps = set()
        max_jump = 0.0
        for i_curve, points in enumerate(curves):
            i = bisect_right(points, (left, math.inf))
            before = points[i - 1] if i else None
            after = points[i] if i < len(points) else None
            if not before or not after:
                if len(points) > 1 and i_curve in linear_extrapolation:
                    interps.add("LINEAR")
                continue
            interps.add(before[2])
            if after[0] == right:
                last_interps.add(after[2])
                jump_at_right |= before[2] == "CONSTANT"
            if rotation and before[2] != "CONSTANT":
                max_jump = max(max_jump, abs(after[1] - before[1]))
        direct = is_clean_direct_channel(
            interps, affected=affected, modifiers=modifiers,
            rotation_mode=rotation_mode, rest_rotation=rest_rotation,
            non_euler=non_euler, max_jump=max_jump)
        if direct:
            raw = evaluate(left)
            value = continuous_rotation(raw, previous, rotation_rest) if rotation else raw
            incoming, post, _ = output.get(left, (value, None, None))
            output[left] = (incoming, post, "step" if interps == {"CONSTANT"} else "linear")
            raw = evaluate(right)
            previous = continuous_rotation(raw, value, rotation_rest) if rotation else raw
            output[right] = (previous, None, "step" if last_interps == {"CONSTANT"} else "linear")
            continue

        baked_any = True
        anchors = {left, right}
        if loop_end is not None and left < loop_end < right:
            anchors.add(loop_end)
        seeds = expanded_bake_frames(anchors)
        seeds.update(f for f in sample_frames if left < f < right)
        if rotation and max_jump > 2 * math.pi / 3 * (right - left):
            count = math.ceil(max_jump / (math.pi / 2))
            seeds.update(left + (right - left) * i / count for i in range(1, count))
        post = evaluate(right)
        pre = None
        if subframes and jump_at_right and post is not None:
            if file_fps:
                # Blender can round a probe 0.0001 frames before the final
                # key to that key. Extrapolate the incoming limit instead.
                gap = min(.001, (right-left)/4)
                p, q = evaluate(right-gap), evaluate(right-2*gap)
                if p is not None and q is not None:
                    if rotation:
                        p = continuous_rotation(p, post)
                        q = continuous_rotation(q, p)
                    limit = [2*a-b for a, b in zip(p, q)]
                    if _distance(limit, post) > probe_tol:
                        pre = limit
            else:
                pre = constant_jump(evaluate, right, post, probe_tol, rotation=rotation)

        def segment_eval(f):
            return pre if f == right and pre is not None else evaluate(f)

        samples = adaptive_sample(seeds, segment_eval, probe_tol,
                                  MIN_STEP if subframes else math.inf,
                                  rotation=rotation, position=position, previous=previous,
                                  rest_rotation=rotation_rest)
        if subframes:
            samples = rdp_simplify(samples, rdp_tolerance, anchors,
                                   rotation=rotation, position=position)
        for f, value in samples.items():
            incoming, outgoing, _ = output.get(f, (value, None, None))
            output[f] = (incoming, outgoing, "linear")
        previous = samples[right]
        if pre is not None:
            post = continuous_rotation(post, previous, rotation_rest) if rotation else post
            if file_fps:
                # BB displays the first point of a pre/post key at its exact
                # time. Blender CONSTANT switches on that key. Use an outgoing
                # step, retaining motion on the other axes up to the switch.
                last = max(f for f in samples if f < right)
                if _distance(samples[last], previous) > probe_tol:
                    # BB prefers a previous key within 1/1200 s. Stay outside
                    # that window even on a mixed continuous/stepped track.
                    last = max((last+right)/2, right-file_fps*.001)
                    value = evaluate(last)
                    if rotation:
                        value = continuous_rotation(value, previous, rotation_rest)
                    output[last] = (value, None, 'step')
                else:
                    value, outgoing, _ = output[last]
                    output[last] = (value, outgoing, 'step')
                output[right] = (post, None, 'linear')
            else:
                output[right] = (previous, post, "linear")
            previous = post
    if file_fps:
        output = dict(sorted(output.items()))
    if not output and ordered:
        f = ordered[0]
        raw = evaluate(f)
        output[f] = (continuous_rotation(raw) if rotation else raw, None, "linear")
    return output
