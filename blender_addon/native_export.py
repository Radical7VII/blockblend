"""File export from unmodified Blender objects, current Actions and pose bones.

All generated groups and IDs live in the file payload. Sampling runs against the
actual dependency graph, so there is no need to duplicate objects, switch Actions,
apply transforms, or create an armature just to animate a box.
"""
import math
from pathlib import Path

from . import (anim_bake, coord, exporter_anim, exporter_bbmodel, exporter_geo,
               model_uv, serialize_mc, serializer)

KINDS = {'geo', 'bbmodel', 'current', 'png'}
_TRANSFORMS = {'location', 'rotation_euler', 'rotation_quaternion', 'rotation_axis_angle',
               'scale', 'delta_location', 'delta_rotation_euler', 'delta_rotation_quaternion',
               'delta_scale'}


def target(context):
    """Prefer the object being edited, even with an imported model in this file."""
    obj = getattr(context, 'active_object', None)
    arm = model_uv.armature(obj)
    if arm is not None:
        return arm if arm.get('blockblend_bb_bones') is None else None
    if getattr(obj, 'type', None) == 'MESH':
        meta = obj.get('blockblend_bb')
        if not meta or meta.get('native'):
            return obj
    return None


def selected(context):
    selection = set(context.selected_objects)
    return [o for o in context.scene.objects if o in selection and model_uv.is_loose(o)]


def bind_rig(scene, arm):
    """Attach the Bedrock action library only on an explicit rig feature edit."""
    if arm.get('blockblend_bb_bones') is not None:
        return
    import bpy
    from . import animlib
    if arm.mode not in {'OBJECT', 'POSE'} or not arm.data.bones:
        raise ValueError('请在物体或姿态模式下选择含骨骼的骨架')
    action = getattr(arm.animation_data, 'action', None)
    if not arm.is_editable or not arm.data.is_editable or (action and not action.is_editable):
        raise ValueError('请使用可编辑的骨架和动作')
    # Leave the original meshes, parenting, rotation modes, slot and pose intact.
    bones = serialize_mc._sync_bone_identity(arm, {})
    _, _, pivots, rotations, _ = serialize_mc._collect_bone_rest(arm, bones, True)
    for name, meta in bones.items():
        meta.update(pivot=pivots[name], rotation=rotations[name])
    arm['blockblend_bb_bones'] = bones
    arm['blockblend_native_rig'] = True
    animlib.ensure_entries(arm)
    animlib.reconcile_native_actions(bpy.data, arm, scene)
    scene.blockblend_active_armature = arm


def _motion(obj):
    """Scene-time anchors for the object's active slot, parents and NLA strips."""
    frames, jumps, actions = set(), set(), []
    owners = [obj]
    while owners[-1].parent:
        owners.append(owners[-1].parent)
    for owner in owners:
        ad = owner.animation_data
        if not ad:
            continue
        action = ad.action
        if action:
            curves = [fc for fc in anim_bake.action_curves(action, ad.action_slot)
                      if fc.data_path in _TRANSFORMS and anim_bake.active(fc)]
            points = {f for fc in curves for f, _, _ in anim_bake.key_points(fc)}
            points.update(float(p.co[0]) for fc in curves for p in fc.sampled_points)
            if points:
                actions.append(action)
                if action.use_frame_range:
                    points = {f for f in points if f <= action.frame_end}
                    points.add(float(action.frame_end))
                frames.update(points)
                jumps.update(anim_bake.constant_boundaries(curves))
        strips = anim_bake.active_nla_strips(owner)
        if strips:
            samples, steps = anim_bake.nla_sample_markers(strips)
            frames.update(samples)
            jumps.update(steps)
    return frames, jumps, actions


def _transform(obj):
    matrix = obj.matrix_world
    if (not obj.parent and not obj.constraints and
            tuple(obj.delta_rotation_euler) == (0, 0, 0) and
            tuple(obj.delta_rotation_quaternion) == (1, 0, 0, 0)):
        # Decomposing a reflected matrix in Blender can flip all three scale
        # signs and add a 180° rotation. Use the actual keyed channels instead.
        if obj.rotation_mode == 'QUATERNION':
            rotation = obj.rotation_quaternion
        elif obj.rotation_mode == 'AXIS_ANGLE':
            from mathutils import Quaternion
            angle, *axis = obj.rotation_axis_angle
            rotation = Quaternion(axis, angle)
        else:
            rotation = obj.rotation_euler.to_quaternion()
        pivot = coord.pivot_from_translation(matrix.translation, 16)
        rot = coord.rotation_from_blender_euler(rotation.to_euler('XZY'))
        return pivot, rot, tuple(a*b for a, b in zip(obj.scale, obj.delta_scale))
    axes = [v.normalized() for v in matrix.to_3x3().col]
    if any(abs(axes[i].dot(axes[j])) > 1e-5 for i in range(3) for j in range(i)):
        raise ValueError(f'{obj.name} 含剪切变形，无法用基岩版方块表示')
    return serialize_mc._root_relative_transform(obj, None, True, [0, 0, 0])


def _frame(scene, frame):
    whole = math.floor(frame)
    scene.frame_set(whole, subframe=frame-whole)


def _clip(scene, motion, rest, active):
    fps = coord.effective_fps(scene)
    frames = {1.0}
    jumps = set()
    actions = []
    for obj in sorted(motion, key=lambda o: o != active):
        points, steps, clips = motion[obj]
        frames.update(f for f in points if f >= 1)
        jumps.update(steps)
        actions.extend(clips)
    action = actions[0] if actions else None
    name = action.name if action else scene.name
    samples = {}

    def sample(frame):
        if frame not in samples:
            _frame(scene, frame)
            result = samples[frame] = {}
            for obj, (pivot, rotation, scale) in rest.items():
                pos, rot, scl = _transform(obj)
                result[obj] = {
                    'position': [a-b for a, b in zip(pos, pivot)],
                    'rotation': coord.rotation_delta_near(rot, rotation),
                    'scale': [scl[i]/scale[i] for i in model_uv.AXES],
                }
        return samples[frame]

    bones = {}
    for obj, (_, rotation, _) in rest.items():
        channels = {}
        for channel in ('position', 'rotation', 'scale'):
            points = anim_bake.bake_channel(
                lambda f: sample(f)[obj][channel], [], frames, channel, affected=True,
                jump_frames=jumps, rest_rotation=rotation, file_export=True, file_fps=fps)
            default = 1.0 if channel == 'scale' else 0.0
            if not any(abs(x-default) > 1e-6 for v, post, _ in points.values()
                       for xyz in (v, post) if xyz is not None for x in xyz):
                continue
            keys = []
            for frame, (value, post, interp) in sorted(points.items()):
                key = dict(time=round(coord.frame_to_time(frame, fps), 7),
                           value=[round(v, 7) for v in value], interpolation=interp)
                if post is not None:
                    key['post'] = [round(v, 7) for v in post]
                keys.append(key)
            channels[channel] = keys
        if channels:
            bones[serialize_mc._stable_id(obj.name, 'b')] = channels
    return dict(id=serialize_mc._stable_id(name, 'a'), name=name,
                length=coord.animation_length(max(frames), fps), fps=fps,
                loop=serialize_mc._anim_loop(action), bones=bones)


def snapshot(scene, objects, *, animations=False, active=None):
    """One static root plus a file-only group per animated object."""
    import bpy
    if not objects:
        raise ValueError('请选中要导出的规则立方体')
    serializer.clear_uv_cache()
    serialize_mc.clear_size_cache()
    for obj in objects:
        if obj.mode == 'EDIT':
            obj.update_from_editmode()
        if not model_uv.is_loose(obj):
            raise ValueError(f'{obj.name} 需要规则的六面立方体')
    bpy.context.view_layer.update()
    motion = {obj: data for obj in objects if (data := _motion(obj))[0]}
    original = scene.frame_current, scene.frame_subframe
    # Frame evaluation can replace an animator's unkeyed edits on keyed axes.
    channels = {obj: {path: tuple(getattr(obj, path)) for path in _TRANSFORMS}
                for obj in motion if obj.is_editable}
    try:
        # Geometry and animation exports must use exactly the same rest pose.
        if motion:
            _frame(scene, 1.0)
        size = serialize_mc.native_texture_size(objects)
        bones, cubes, clips, rest = [], [], [], {}
        if len(motion) < len(objects):
            name = 'root'
            while any(obj.name == name for obj in motion):
                name += '_'
            bones.append(dict(id='file_root', name=name, pivot=[0]*3, rotation=[0]*3))
        for obj in objects:
            pivot, rotation, scale = _transform(obj)
            bone = 'file_root'
            if obj in motion:
                bone = serialize_mc._stable_id(obj.name, 'b')
                bones.append(dict(id=bone, name=obj.name, pivot=pivot, rotation=rotation))
                scale = tuple(x if abs(x) > 1e-8 else 1.0 for x in scale)
                rest[obj] = pivot, rotation, scale
                rotation = [0]*3
            meta = serialize_mc.native_cube_metadata(obj, size)
            cubes.append(serialize_mc.cube_snapshot(obj, meta, pivot, rotation, scale,
                                                    bone, standalone=True))
        if animations and motion:
            clips.append(_clip(scene, motion, rest, active))
        return dict(protocol='blockblend', version=3, source='blender', scene_id=scene.name,
                    scale=16.0, bones=bones, cubes=cubes, meshes=[], animations=clips)
    finally:
        if motion:
            scene.frame_set(original[0], subframe=original[1])
            for obj, values in channels.items():
                for path, value in values.items():
                    if tuple(getattr(obj, path)) != value:
                        setattr(obj, path, value)
            bpy.context.view_layer.update()


def export(context, subject, kind, path, *, identifier='', bounds=None):
    scene = context.scene
    rig = subject.type == 'ARMATURE'
    objects = [o for o in subject.children if o.type == 'MESH'] if rig else selected(context)
    if not rig and subject not in objects:
        raise ValueError('请选择规则的六面立方体，检查形态键、修改器和网格形状')
    if kind == 'png':
        return exporter_bbmodel.export_png(exporter_bbmodel.textures_for(objects), path)
    animated = kind in {'current', 'bbmodel'}
    payload = (exporter_geo.snapshot(scene, subject, animations=animated) if rig else
               snapshot(scene, objects, animations=animated, active=subject))
    if kind == 'current':
        if not payload['animations']:
            raise ValueError('未找到动画，请给物体变换或姿态骨骼插入关键帧')
        return exporter_anim.export(payload, path, {}, numeric=False)
    if kind == 'geo':
        content = exporter_geo.geometry(payload, subject.name, identifier, bounds)
    elif kind == 'bbmodel':
        aliases = {}
        images = exporter_bbmodel.textures_for(objects, aliases)
        content = exporter_bbmodel.project(payload, subject.name, images, identifier, aliases=aliases)
    else:
        raise ValueError(f'不支持的导出类型 {kind}')
    exporter_geo.write_json(path, content)
    return [Path(path)]
