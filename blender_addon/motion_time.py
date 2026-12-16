"""Retime a Bedrock action around the start of its Blender playback range."""
import math
import json

from . import anim_bake, animation_curves, animlib, coord, serialize_mc


def frame_range(scene, arm, entry, action):
    if action == animlib.current_action(arm) and scene.get('blockblend_range_owner') == entry['id']:
        return scene.frame_start, scene.frame_end
    if action.use_frame_range:
        return action.frame_start, action.frame_end
    return tuple(entry.get(key) if entry.get(key) is not None else getattr(scene, key)
                 for key in ('frame_start', 'frame_end'))


def _set_range(scene, arm, entry, action, start, end):
    first, last = round(start), math.ceil(end-1.e-6)
    if action.use_frame_range:
        action.frame_start = min(action.frame_end, start)
        action.frame_end, action.frame_start = end, start
    action['blockblend_frame_start'], action['blockblend_frame_end'] = first, last
    action['blockblend_timeline'] = True
    animlib.store(arm, [dict(e, frame_start=first, frame_end=last) if e['id'] == entry['id'] else e
                        for e in animlib.entries(arm)])
    if animlib.current_action(arm) == action:
        scene.frame_start, scene.frame_end = first, last
        scene['blockblend_display_range'] = [first, last]


def _handles(key, factor):
    for field in ('bezier_left_time', 'bezier_right_time'):
        if field in key:
            key[field] = [t/factor for t in key[field]]


def _keys(keys, factor):
    for key in keys:
        key['time'] = round(key['time']/factor, 6)
        _handles(key, factor)


def _table(table, factor):
    if not isinstance(table, dict):
        raise ValueError('动画事件的时间格式不支持变速')
    output = {animlib.kf_time_key(float(t)/factor): v for t, v in table.items()}
    if len(output) != len(table):
        raise ValueError('变速后会合并不同时间点，请使用较小的倍数')
    return output


def _prepare(action, arm, curves, fps, loop, factor):
    """Prepare JSON changes and validate source signatures before touching RNA."""
    data = animlib.kf_sidecar(action)
    unbound = json.loads(action.get('blockblend_unbound', '{}'))
    metadata = json.loads(action.get('blockblend_metadata', '{}'))
    fields = metadata.get('fields', {})
    for kind in ('timeline', 'sound_effects', 'particle_effects'):
        if kind in fields:
            fields[kind] = _table(fields[kind], factor)
    for channels in unbound.values():
        for keys in channels.values():
            _keys(keys, factor)
    # Only renew source signatures that still represent the user's current curves.
    # A stale signature must remain stale after retiming.
    valid = []
    by_channel = {}
    for fc in curves:
        match = serialize_mc._pose_dp_re.match(fc.data_path)
        if match and anim_bake.active(fc):
            key = anim_bake.bone_name(fc), serialize_mc._pose_channel_map[match.group(2)]
            by_channel.setdefault(key, []).append(fc)
    for bone, channels in data.get('source', {}).items():
        for channel, source in channels.items():
            current = by_channel.get((bone, channel))
            if not current or bone not in arm.pose.bones:
                continue
            args = (current, arm.pose.bones[bone], fps, loop, channel)
            expr = data.get('expr', {}).get(bone, {})
            if animation_curves.signature(*args, expr.get(channel, {})) == source['signature']:
                _keys(source['keys'], factor)
                valid.append((source, args, expr))
    for kind in ('expr', 'post'):
        for channels in data.get(kind, {}).values():
            for channel, table in channels.items():
                channels[channel] = _table(table, factor)
                for key in table.values():
                    _handles(key, factor)
    return metadata, unbound, data, valid


def _native_scale(context, arm, action, curves, start, factor):
    """Use the same native time transform as S without leaving UI settings behind."""
    import bpy
    if (not context.screen or not curves or context.active_object != arm
            or animlib.current_action(arm) != action or len(getattr(action, 'slots', ())) > 1
            or start != int(start) or getattr(arm.animation_data, 'use_tweak_mode', False)):
        return
    area = next((a for a in context.screen.areas if a.type == 'DOPESHEET_EDITOR'
                 and a.spaces.active.mode == 'ACTION' and getattr(a.spaces.active, 'action', action) == action), None)
    if area is None:
        return
    region = next((r for r in area.regions if r.type == 'WINDOW'), None)
    if not region:
        return
    scene = context.scene
    settings = scene.tool_settings
    sheet = area.spaces.active.dopesheet
    previous = [(obj, attr, getattr(obj, attr)) for obj, attr in (
        (sheet, 'show_only_selected'), (settings, 'use_snap_anim'),
        (settings, 'use_proportional_action')) if hasattr(obj, attr)]
    selections = [[(k.select_control_point, k.select_left_handle, k.select_right_handle)
                   for k in fc.keyframe_points] for fc in curves]
    try:
        for obj, attr, value in previous:
            setattr(obj, attr, False)
        scene.frame_set(int(start))
        for fc in curves:
            for key in fc.keyframe_points:
                key.select_control_point = True
        with context.temp_override(area=area, region=region):
            if bpy.ops.transform.transform.poll():
                bpy.ops.transform.transform(mode='TIME_SCALE', value=(1/factor, 0, 0, 0), snap=False)
    finally:
        for obj, attr, value in previous:
            setattr(obj, attr, value)
        for fc, state in zip(curves, selections):
            for key, selected in zip(fc.keyframe_points, state):
                key.select_control_point, key.select_left_handle, key.select_right_handle = selected


def retime(context, arm, entry, action, factor):
    from . import molang_preview
    if factor == 1:
        return
    scene = context.scene
    fps = coord.effective_fps(scene)
    start, original_end = frame_range(scene, arm, entry, action)
    end = start + (original_end-start)/factor
    if not start <= end <= 1048574:
        raise ValueError('变速后超出了 Blender 可用帧范围')
    curves = list(serialize_mc._anim_fcurves(action, arm))
    if any(fc.sampled_points for fc in curves):
        raise ValueError('请先在曲线编辑器中将采样点转换为关键帧')
    if any(fc.lock for fc in curves):
        raise ValueError('存在已锁定的通道，请先解锁再整体变速')
    metadata, unbound, data, valid = _prepare(action, arm, curves, fps, entry['loop'], factor)

    def frame(x):
        return start + (x-start)/factor

    cursor = scene.frame_current_final
    points = [[(key.handle_left.x, key.co.x, key.handle_right.x) for key in fc.keyframe_points]
              for fc in curves]
    if any((b[1]-a[1])/factor < .0001 for track in points for a, b in zip(track, track[1:])):
        raise ValueError('变速后关键帧太近，请使用较小的倍数')
    with molang_preview.pause():
        _native_scale(context, arm, action, curves, start, factor)
        # The editor filters out hidden channels. Inactive rows and workspaces
        # without an Action Editor also need the same transform on native curves.
        for fc, track in zip(curves, points):
            for key, (left, x, right) in zip(fc.keyframe_points, track):
                if abs(key.co.x - frame(x)) > 1.e-5 or x == start:
                    key.co.x = frame(x)
                    key.handle_left.x, key.handle_right.x = frame(left), frame(right)
            fc.update()
        for source, args, expr in valid:
            source['signature'] = animation_curves.signature(*args, expr.get(args[-1], {}))
        for marker in action.pose_markers:
            marker.frame = round(frame(marker.frame))
        animlib.kf_sidecar_store(action, data)
        for key, value in (('blockblend_unbound', unbound), ('blockblend_metadata', metadata)):
            if value:
                action[key] = json.dumps(value, ensure_ascii=False)
        if hasattr(action, 'pose_markers') and (metadata.get('fields') or 'blockblend_event_markers' in action):
            from . import action_ui
            action_ui.sync_event_markers(scene, arm, action)
        _set_range(scene, arm, entry, action, start, end)
        active = animlib.current_action(arm) == action
        if not active and 'blockblend_cursor' in action:
            action['blockblend_cursor'] = frame(action['blockblend_cursor'])
        if active:
            cursor = min(end, max(start, frame(cursor)))
            scene.frame_set(math.floor(cursor), subframe=cursor-math.floor(cursor))
    if active:
        molang_preview.sync_for_arm(scene, arm)
