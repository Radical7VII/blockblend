"""Blender-only cube markers and sparse, armature-relative animation samples."""
import math
from contextlib import contextmanager

import numpy as np

from . import coord

SUFFIX = '.hitbox.json'
KINDS = ('hitbox', 'trail')
ACTIVE = '["blockblend_active"]'


def is_marker(obj):
    return obj.type == 'EMPTY' and obj.get('blockblend_type') in KINDS


def key_active(obj, frame, active):
    """Boolean ID properties produce discrete (not interpolated) keys."""
    obj['blockblend_active'] = bool(active)
    if not obj.keyframe_insert(data_path=ACTIVE, frame=frame):
        raise RuntimeError(f'{obj.name}: 无法插入生效关键帧')
    obj.update_tag()


def create_marker(arm, kind, *, bone=None, action=None, name=None, location=(0, 0, 0),
                  rotation=(0, 0, 0), scale=(1, 1, 1), display_size=.25, trail_axis='AUTO',
                  active_frames=None, hit_group='', damage_mult=1., impact_mult=1.,
                  stop_ticks=2, vfx_tag=''):
    """Local Blender units from the bone head, XZY Euler radians, inclusive frame range."""
    import bpy
    from .serialize_mc import bone_tail_offset

    if kind not in KINDS or trail_axis not in ('AUTO', 'X', 'Y', 'Z'):
        raise ValueError('无效的标记类型或刀光轴')
    if arm.type != 'ARMATURE' or (bone and bone not in arm.data.bones):
        raise ValueError(f'无效的骨架或父骨骼: {bone}')
    if active_frames is not None:
        start, end = active_frames
        if end < start:
            raise ValueError('生效结束帧不能早于开始帧')
    scope = action['blockblend_id'] if action is not None else ''
    scene = bpy.context.scene
    obj = bpy.data.objects.new(name or ('Hitbox' if kind == 'hitbox' else 'Blade Trail'), None)
    scene.collection.objects.link(obj)
    obj['blockblend_type'] = kind
    obj['blockblend_action_id'] = scope
    obj['blockblend_active'] = True
    obj['blockblend_hit_group'] = hit_group
    obj['blockblend_damage_mult'] = float(damage_mult)
    obj['blockblend_impact_mult'] = float(impact_mult)
    obj['blockblend_stop_ticks'] = int(stop_ticks)
    obj['blockblend_vfx_tag'] = vfx_tag
    if kind == 'trail':
        obj['trail_axis'] = trail_axis
    obj.empty_display_type = 'CUBE'
    obj.empty_display_size = display_size
    obj.show_wire = True
    obj.color = (1, .18, .08, 1) if kind == 'hitbox' else (.05, .8, 1, 1)
    obj.parent = arm
    if bone:
        obj.parent_type = 'BONE'
        obj.parent_bone = bone
    obj.matrix_parent_inverse.identity()
    obj.location = location
    if bone:
        obj.location.y -= bone_tail_offset(arm, bone)
    obj.rotation_mode = 'XZY'
    obj.rotation_euler = rotation
    obj.scale = scale
    obj.matrix_parent_inverse.identity()
    # Native drivers follow both manual edits and playback, without a scene scan.
    for field in ('show_in_front', 'show_name'):
        driver = obj.driver_add(field).driver
        driver.type = 'AVERAGE'
        var = driver.variables.new()
        var.type = 'SINGLE_PROP'
        var.targets[0].id = obj
        var.targets[0].data_path = ACTIVE
    if active_frames is not None:
        key_active(obj, start - 1, False)
        key_active(obj, start, True)
        key_active(obj, end + 1, False)
        scene.frame_set(scene.frame_current, subframe=scene.frame_subframe)
    return obj


def _geometry(matrix, display_size, scale, trail_axis=None):
    # File convention (not the intermediate Blockbench X reflection). Columns
    # are signed local axes: preserve that sign for directed trail endpoints.
    m = np.asarray(matrix, dtype=float)[[0, 2, 1]]
    center = m[:, 3] * scale
    vectors = m[:, :3] * (display_size * scale)
    lengths = np.linalg.norm(vectors, axis=0)
    if trail_axis is not None:
        index = int(lengths.argmax()) if trail_axis == 'AUTO' else ('X', 'Y', 'Z').index(trail_axis)
        delta = vectors[:, index]
        return dict(base=(center - delta).round(6).tolist(), tip=(center + delta).round(6).tolist())

    # Reorder the local axes as well as the coordinates so an unrotated cube
    # has the identity basis. Polar orthogonalization also handles collapsed axes.
    axes = vectors[:, [0, 2, 1]].T
    extents = lengths[[0, 2, 1]]
    np.divide(axes, extents[:, None], out=axes, where=extents[:, None] != 0)
    if np.max(np.abs(axes @ axes.T - np.eye(3))) > 1e-6:
        u, _, vh = np.linalg.svd(axes)
        axes = u @ vh
    if np.linalg.det(axes) < 0:
        axes[2] *= -1
    return dict(center=center.round(4).tolist(), half_extents=extents.round(7).tolist(),
                axes=axes.round(7).tolist())


def _sample(anim, scene_fps, fps, scale, evaluate):
    frames = {}
    for tick in range(math.floor(anim['length'] * fps + 1e-8) + 1):
        frame = coord.time_to_frame(tick / fps, scene_fps)
        for obj, matrix in evaluate(frame):
            if not obj.get('blockblend_active', True):
                continue
            trail = obj['blockblend_type'] == 'trail'
            axis = obj.get('trail_axis', 'AUTO') if trail else None
            item = _geometry(matrix, obj.empty_display_size, scale, axis)
            item.update(name=obj.name, hit_group=obj.get('blockblend_hit_group') or anim['name'],
                        damage_mult=obj.get('blockblend_damage_mult', 1.),
                        impact_mult=obj.get('blockblend_impact_mult', 1.),
                        stop_ticks=obj.get('blockblend_stop_ticks', 2),
                        vfx_tag=obj.get('blockblend_vfx_tag', ''))
            row = frames.setdefault(str(tick), {'hitboxes': [], 'trails': []})
            row['trails' if trail else 'hitboxes'].append(item)
    return frames


@contextmanager
def _sampling(scene, arm):
    import bpy
    from . import serialize_mc, watcher
    ad = arm.animation_data_create()
    original, slot, nla = ad.action, ad.action_slot, ad.use_nla
    position = arm.data.pose_position
    frame, subframe = scene.frame_current, scene.frame_subframe
    channels = ('location', 'rotation_euler', 'rotation_quaternion', 'rotation_axis_angle', 'scale')
    pose = [(pb, [tuple(getattr(pb, key)) for key in channels]) for pb in arm.pose.bones]

    def bind(action):
        serialize_mc._set_action_for_sampling(ad, action)
        if ad.action != action:
            raise ValueError(f'无法切换动作: {action.name}')
        ad.use_nla = nla and action == original
        for pb, _ in pose:
            pb.matrix_basis = identity

    from mathutils import Matrix
    identity = Matrix.Identity(4)
    watcher.suspend()
    try:
        arm.data.pose_position = 'POSE'
        yield bind
    finally:
        try:
            ad.action = original
            ad.action_slot = slot
            ad.use_nla = nla
            arm.data.pose_position = position
            scene.frame_set(frame, subframe=subframe)
            for pb, values in pose:
                for key, value in zip(channels, values):
                    setattr(pb, key, value)
            bpy.context.view_layer.update()
        finally:
            watcher.resume()


def bake(scene, arm, actions, animations, markers, *, fps=30, scale=1.):
    """Build a sparse sidecar for exactly the Actions selected by the file exporter."""
    if not isinstance(fps, int) or fps <= 0 or not math.isfinite(scale) or scale <= 0:
        raise ValueError('Hitbox 采样率须为正整数，缩放须为有限正数')
    if not markers:
        return None
    import bpy
    scene_fps = coord.effective_fps(scene)
    clips = {}

    def evaluate(frame):
        whole = math.floor(frame)
        scene.frame_set(whole, subframe=frame - whole)
        bpy.context.view_layer.update()
        graph = bpy.context.evaluated_depsgraph_get()
        inverse = arm.evaluated_get(graph).matrix_world.inverted()
        for marker in selected:
            obj = marker.evaluated_get(graph)
            yield obj, inverse @ obj.matrix_world

    with _sampling(scene, arm) as bind:
        for anim in animations:
            selected = [m for m in markers if not m.get('blockblend_action_id')
                        or m['blockblend_action_id'] == anim['id']]
            if not selected:
                continue
            bind(actions[anim['id']])
            frames = _sample(anim, scene_fps, fps, scale, evaluate)
            if frames:
                clips[anim['name']] = dict(animation_length=anim['length'], frames=frames)
    if clips:
        return dict(format_version='1.0', fps=fps, units='blocks', scale_applied=float(scale),
                    animations=clips)
