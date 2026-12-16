"""Convert Blockbench 5 project tracks to the offline Action import format."""
import math
import re
from pathlib import PurePosixPath
from uuid import uuid4

from . import animlib

EFFECTS = {'timeline': 'timeline', 'sound': 'sound_effects', 'particle': 'particle_effects'}
KEY_FIELDS = ('bezier_linked', 'bezier_left_time', 'bezier_right_time',
              'bezier_left_value', 'bezier_right_value', 'color', 'uniform')


def _value(raw, default):
    if raw is None or raw == '':
        return default
    try:
        number = float(raw)
    except ValueError:
        return raw
    return number if math.isfinite(number) else str(raw)


def _point(point, scale):
    return [_value(point.get(axis), 1 if scale else 0) for axis in 'xyz']


def _legacy_axis(value):
    # Project 4.x -> 5.0 migration, including processMolangReturn's
    # assignment detection (also matches comparisons containing '=').
    if not isinstance(value, str):
        return -value
    if 'return ' in value:
        return re.sub(r'return ([^;]+)', r'return -(\1)', value)
    head, sep, expr = value.rstrip(';').rpartition(';')
    return value if '=' in expr else f'{head}{sep}-({expr})'


def _key(frame, legacy=False):
    points = frame['data_points']
    scale = frame['channel'] == 'scale'
    value = _point(points[0], scale)
    key = dict(time=float(frame.get('time', 0)), interpolation=frame.get('interpolation', 'linear'))
    if key['interpolation'] not in ('linear', 'step', 'catmullrom', 'bezier'):
        raise ValueError(f"未知插值方式：{key['interpolation']}")
    if len(points) > 1:
        key['post'] = _point(points[1], scale)
    if any(isinstance(x, str) for x in value + key.get('post', [])):
        key['expr'] = dict(zip('xyz', value))
    else:
        key['value'] = value
    key.update({field: frame[field] for field in KEY_FIELDS if field in frame})
    if legacy and not scale:
        for i in range(2 if frame['channel'] == 'rotation' else 1):
            axis = 'xyz'[i] if 'expr' in key else i
            vec = key.get('expr', value)
            vec[axis] = _legacy_axis(vec[axis])
            for field in ('post', 'bezier_left_value', 'bezier_right_value'):
                if field in key:
                    key[field] = list(key[field])
                    key[field][i] = _legacy_axis(key[field][i])
    return key


def parse_animations(data):
    version = str(data.get('meta', {}).get('format_version', '5')).split('.')[0]
    legacy = version.isdigit() and int(version) < 5
    groups = {g['uuid']: g['name'] for g in data.get('groups', [])}
    # Before project format 5, the outliner carried the group names itself.
    pending = list(data.get('outliner') or [])
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            if node.get('uuid') and node.get('name'):
                groups.setdefault(node['uuid'], node['name'])
            pending.extend(node.get('children') or [])
    clips = []
    for raw in data.get('animations', []):
        bones, options, effects, unbound = {}, {}, {}, {}
        for uid, animator in raw.get('animators', {}).items():
            if uid == 'effects':
                effects = read_effects(animator.get('keyframes', []))
                continue
            name = groups.get(uid) or animator.get('name')
            if not name or animator.get('type', 'bone') != 'bone':
                continue
            if uid not in groups:
                unbound[name] = uid
            tracks = {}
            for frame in animator.get('keyframes', []):
                channel = frame['channel']
                if channel in ('rotation', 'position', 'scale'):
                    tracks.setdefault(channel, []).append(_key(frame, legacy))
            for keys in tracks.values():
                keys.sort(key=lambda k: k['time'])
            if tracks:
                bones[name] = tracks
            if animator.get('rotation_global'):
                options[name] = {'relative_to': {'rotation': 'entity'}}
        if raw.get('override'):
            effects['override_previous_animation'] = True
        filename = PurePosixPath(raw.get('path', '').replace('\\', '/')).name
        group = raw.get('group_name') or filename.removesuffix('.animation.json') or 'default'
        last = max((k['time'] for tracks in bones.values() for keys in tracks.values()
                    for k in keys), default=0)
        clips.append(dict(name=raw['name'], project_id=raw.get('uuid'), loop=raw.get('loop', 'once'),
                          length=float(raw.get('length', last)), bones=bones, export_group=group,
                          extra={k: raw[k] for k in animlib.ANIM_FIELDS if raw.get(k)},
                          metadata=dict(fields=effects, bone_fields=options, unbound_ids=unbound,
                                        snapping=raw.get('snapping'))))
    return clips


def read_effects(frames):
    result = {}
    for frame in frames:
        channel = frame['channel']
        if channel not in EFFECTS:
            continue
        values = []
        for point in frame['data_points']:
            if channel == 'timeline':
                values.extend(point.get('script', '').splitlines())
            else:
                item = {k: point[k] for k in ('effect', 'locator') if point.get(k)}
                if point.get('script'):
                    item['pre_effect_script'] = point['script']
                if point.get('bind_to_actor') is False:
                    item['bind_to_actor'] = False
                values.append(item)
        if values:
            result.setdefault(EFFECTS[channel], {})[str(float(frame['time']))] = (
                values[0] if len(values) == 1 else values)
    return result


def write_effects(fields):
    result = []
    for channel, field in EFFECTS.items():
        for time, raw in fields.get(field, {}).items():
            values = raw if isinstance(raw, list) else [raw]
            if channel == 'timeline':
                # EffectAnimator.displayFrame reads only data_points[0].
                points = [dict(script='\n'.join(values))]
            else:
                points = []
                for value in values:
                    item = dict(value)
                    if 'pre_effect_script' in item:
                        item['script'] = item.pop('pre_effect_script')
                    points.append(item)
            result.append(dict(channel=channel, time=float(time), data_points=points,
                               uuid=str(uuid4())))
    return result
