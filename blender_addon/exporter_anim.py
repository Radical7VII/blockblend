"""Bedrock animation files ↔ BlockBlend channels ↔ native Blender Actions."""
import json
import math
import re
from pathlib import Path

from . import animation_curves, animlib, coord, jsonimport
from .exporter_geo import write_json

LOOPS = {'once': False, 'loop': True, 'hold': 'hold_on_last_frame'}
SUFFIX = '.animation.json'
CHANNELS = ('rotation', 'position', 'scale')


def _invert(value):
    if not isinstance(value, str):
        return 0 if value == 0 else -value
    if re.search(r'\breturn\s', value, re.I):
        return re.sub(r'\breturn\s+([^;]+)', lambda m: 'return ' + _invert_term(m[1]),
                      value, flags=re.I)
    head, separator, term = value.rstrip(';').rpartition(';')
    if re.match(r'^\s*(?:v|t|variable|temp)\.\w+\s*=(?!=)', term, re.I):
        return value
    # BB 5.2 treats any "=" in a bare final expression as assignment.
    # An explicit return makes its Bedrock loader negate comparisons too.
    if separator or '=' in term:
        return f'{head}{separator}return {_invert_term(term)};'
    return _invert_term(term)


def _invert_term(value):
    if value.startswith('-(') and value.endswith(')'):
        depth = 0
        for char in value[2:-1]:
            depth += (char == '(') - (char == ')')
            if depth < 0:
                break
        if depth == 0:
            return value[2:-1]
    return f'-({value})'


def _axes(channel, vector):
    result = list(vector) if isinstance(vector, (list, tuple)) else [vector] * 3
    if len(result) != 3:
        raise ValueError(f'{channel}: 需要三轴关键帧')
    if channel != 'scale':
        result[0] = _invert(result[0])
    if channel == 'rotation':
        result[1] = _invert(result[1])
    return result


def parse_track(channel, track):
    if not isinstance(track, dict) or 'post' in track or 'pre' in track:
        track = {'0': track}
    keys = []
    for time, item in sorted(track.items(), key=lambda pair: float(pair[0])):
        data = item if isinstance(item, dict) else {'post': item}
        pre = _axes(channel, data.get('pre', data.get('post')))
        post = _axes(channel, data.get('post', data.get('pre')))
        key = {'time': float(time), 'interpolation': data.get('lerp_mode', 'linear')}
        if keys and pre != post and keys[-1].get('value') == pre and 'post' not in keys[-1]:
            # Bedrock encodes a hold by repeating the previous value on entry.
            keys[-1]['interpolation'] = 'step'
            pre = post
        if any(isinstance(v, str) for v in pre + post):
            key['expr'] = dict(zip('xyz', pre))
        else:
            key['value'] = pre
        if pre != post:
            key['post'] = post
        keys.append(key)
    return keys


def parse_file(path):
    path = Path(path)
    animations = json.loads(path.read_text(encoding='utf-8-sig'))['animations']
    return parse_entries(path, animations)


def parse_entries(path, animations):
    group = path.name.removesuffix(SUFFIX) if path.name.endswith(SUFFIX) else path.stem
    result = []
    for name, raw in animations.items():
        bones = {bone: {ch: parse_track(ch, track) for ch, track in channels.items()
                        if ch in CHANNELS} for bone, channels in raw.get('bones', {}).items()}
        last = max((k['time'] for channels in bones.values() for keys in channels.values()
                    for k in keys), default=0)
        loop = {v: k for k, v in LOOPS.items()}[raw.get('loop', False)]
        fields = {k: v for k, v in raw.items() if k not in
                  ('bones', 'animation_length', 'loop', *animlib.ANIM_FIELDS)}
        bone_fields = {bone: {k: v for k, v in channels.items() if k not in CHANNELS}
                       for bone, channels in raw.get('bones', {}).items() if set(channels) - set(CHANNELS)}
        result.append(dict(name=name, bones=bones, loop=loop, export_group=group,
                           metadata=dict(fields=fields, bone_fields=bone_fields),
                           length=float(raw.get('animation_length', last)),
                           extra={k: raw[k] for k in animlib.ANIM_FIELDS if k in raw}))
    if not result:
        raise ValueError('文件不含动画')
    return result


class AnimationImport:
    """Append-only transaction: an offline file must never reconcile away another group."""
    def __init__(self, scene, arm, animations):
        import bpy
        from .native_export import bind_rig
        bind_rig(scene, arm)
        self.data = bpy.data
        self.scene, self.armature = scene, arm
        self.fps = coord.effective_fps(scene)
        self.total_units = sum(1 + len(a['bones']) for a in animations)
        self.units_done = 0
        self.done = False
        self.created = []
        self.warnings = []
        self.previous = animlib.entries(arm)
        self.ad = arm.animation_data_create()
        self.original = self.ad.action, self.ad.action_slot
        self.pose = [(pb, pb.rotation_mode, pb.matrix_basis.copy()) for pb in arm.pose.bones]
        self.work = self._import(animations)

    def _restore(self):
        self.ad.action = self.original[0]
        if self.original[1] is not None:
            self.ad.action_slot = self.original[1]
        for pb, mode, matrix in self.pose:
            if not self.done:
                pb.rotation_mode = mode
            pb.matrix_basis = matrix

    def cancel(self):
        self._restore()
        animlib.store(self.armature, self.previous)
        for action in self.created:
            self.data.actions.remove(action)

    def step(self, count):
        for _ in range(count):
            if next(self.work, None) is None:
                break
            self.units_done += 1

    def _import(self, animations):
        for anim in animations:
            action = self.data.actions.new(anim['name'])
            self.created.append(action)
            action['export_group'] = anim['export_group']
            action['blockblend_timeline'] = True
            metadata = dict(anim.get('metadata') or {})
            if action.name != anim['name']:
                metadata.update(original=anim['name'], assigned=action.name)
            action['blockblend_metadata'] = json.dumps(metadata, ensure_ascii=False)
            if metadata.get('fields') and hasattr(action, 'pose_markers'):
                from . import action_ui
                action_ui.sync_event_markers(self.scene, self.armature, action)
            # Enclose the final subframe, even if it is a fraction past the
            # nearest integer. Never crop an imported end pose on first edit.
            last = math.ceil(coord.time_to_frame(anim['length'], self.fps))
            animlib.add_entry(self.data, self.armature, action, loop=anim['loop'],
                              frame_start=1, frame_end=max(1, last),
                              extra=anim['extra'])
            yield True
            sidecar = {}
            unbound = {}
            for bone, channels in anim['bones'].items():
                if bone in self.armature.pose.bones:
                    jsonimport._anim_write_bone(self.scene, self.armature, action, bone,
                                                channels, self.fps, self.warnings, sidecar)
                else:
                    # Modular clips can also target bones on a different variant.
                    unbound[bone] = channels
                yield True
            if unbound:
                action['blockblend_unbound'] = json.dumps(unbound, ensure_ascii=False)
            animlib.kf_sidecar_store(action, sidecar)
        self.done = True
        self._restore()
        if not self.original[0]:
            animlib.activate(self.scene, self.armature, self.created[0]['blockblend_id'])
        self.scene.frame_set(self.scene.frame_current, subframe=self.scene.frame_subframe)


def _bake_expressions(anim, variables, context=None):
    """Use the bundled preview evaluator, preserving original off-grid key times."""
    tracks = {bid: {ch: keys for ch, keys in channels.items() if any('expr' in k for k in keys)}
              for bid, channels in anim['bones'].items()}
    tracks = {bid: ch for bid, ch in tracks.items() if ch}
    if not tracks:
        return anim['bones']
    fps = anim['fps']
    times = {k['time'] for channels in tracks.values() for keys in channels.values() for k in keys}
    times.update(i / fps for i in range(math.ceil(anim['length'] * fps)))
    times.add(anim['length'])
    from .controller_preview import Session, action_graph
    # Bake expression values on the source clock. Controller weights and
    # delays are playback controls, not part of an individual key's value.
    fields = anim.get('metadata', {}).get('fields', {})
    clips = {'clip': dict(bones=tracks, length=anim['length'], loop=anim['loop'],
                          metadata={'fields': {'timeline': fields.get('timeline', {})}})}
    session = Session(dict(context or {}, root='Action', timeline=True,
                           graphs=action_graph(clips), animations=clips))
    bones = {bid: dict(channels) for bid, channels in anim['bones'].items()}
    for bid, channels in tracks.items():
        for ch in channels:
            bones[bid][ch] = []
    try:
        for t in sorted(times):
            values = session.step(time=t, variables=variables)['values']
            for bid, channels in values.items():
                for ch, value in channels.items():
                    bones[bid][ch].append({'time': t, 'value': value})
    finally:
        session.close()
    return bones


def key_value(key):
    return [key['expr'][axis] for axis in 'xyz'] if 'expr' in key else key['value']


def _timeline(channel, keys, numeric):
    result = {}
    held = None
    for key in keys:
        value = _axes(channel, key_value(key))
        pre = held if held is not None else value
        post = _axes(channel, key['post']) if 'post' in key else value
        entry = post
        if pre != post:
            if numeric:
                # A vector-only timeline cannot encode two values at one time.
                # Approach the jump from the left without replacing an authored key.
                if result:
                    previous = float(next(reversed(result)))
                    t = key['time']
                    # BoneAnimator.interpolate prefers a previous key less
                    # than 1/1200 s away, even exactly on the new key. Step
                    # must already display the new value at t, a true pair
                    # still displays pre at t and switches immediately after.
                    lead = .001 if held is not None else .0001
                    before = max((previous + t) / 2, round(t - lead, 7))
                    if previous < before < t:
                        result[str(before)] = pre
            else:
                entry = {'pre': pre, 'post': post}
        if not numeric and key.get('interpolation') == 'catmullrom':
            entry = {'pre': pre, 'post': post, 'lerp_mode': 'catmullrom'}
        # Keyframe.getTimecodeString represents whole seconds as "1.0".
        # Source tracks can have integer times before the first file reload.
        result[str(float(key['time']))] = entry
        held = post if key.get('interpolation') == 'step' else None
    return result


def animation_file(payload, animations, numeric=True, variables=None, *, context=None):
    names = {b['id']: b['name'] for b in payload['bones']}
    result = {}
    for anim in animations:
        names.update(anim.get('unbound_names', {}))
        tracks = _bake_expressions(anim, variables or {}, context) if numeric else anim['bones']
        bones = {}
        for bid, channels in tracks.items():
            bone = bones[names[bid]] = {}
            for ch, keys in channels.items():
                if not keys:
                    continue
                kinds = {k.get('interpolation') for k in keys}
                if 'bezier' in kinds or (numeric and 'catmullrom' in kinds):
                    if any('expr' in k for k in keys):
                        raise ValueError("基岩版无法直接保存含表达式的贝塞尔曲线，请使用纯数值烘焙")
                    keys = animation_curves.linearize(keys, ch, anim['loop'], fps=anim.get('fps'))
                bone[ch] = _timeline(ch, keys, numeric)
        meta = anim.get('metadata', {})
        for bone, fields in meta.get('bone_fields', {}).items():
            bones.setdefault(bone, {}).update(fields)
        entry = dict(meta.get('fields', {}), loop=LOOPS[anim['loop']],
                     animation_length=anim['length'], bones=bones)
        if not numeric:
            entry.update({k: anim[k] for k in animlib.ANIM_FIELDS if k in anim})
        if anim['name'] in result:
            raise ValueError(f"同一文件存在重名动画：{anim['name']}")
        result[anim['name']] = entry
    if not result:
        raise ValueError('没有符合导出条件的动画')
    return {'format_version': '1.8.0', 'animations': result}


def grouped(payload, path, groups, *, current=None, group=None, batch=False, suffix=SUFFIX):
    sets = {}
    for anim in payload['animations']:
        name = groups.get(anim['id']) or 'default'
        if current is not None and anim['id'] != current or group is not None and name != group:
            continue
        if batch and (name in ('.', '..') or any(c in name for c in '/\\:*?"<>|')):
            raise ValueError(f'无效的导出分组名: {name}')
        target = Path(path) / (name + suffix) if batch else Path(path)
        sets.setdefault(target, []).append(anim)
    if not sets:
        raise ValueError('未找到当前动作或指定分组')
    return sets


def export(payload, path, groups, *, current=None, group=None, batch=False, numeric=True,
           variables=None, sidecar=None, context=None):
    sets = grouped(payload, path, groups, current=current, group=group, batch=batch)
    files = []
    for target, animations in sets.items():
        content = animation_file(payload, animations, numeric, variables, context=context)
        extra = sidecar(target, animations) if sidecar else None
        write_json(target, content)
        files.append(target)
        if extra:
            write_json(*extra)
            files.append(extra[0])
    return files
