"""Transient state-machine playback. No Action, keyframe, NLA or timeline writes."""
import math
import json
import re

from . import animlib, coord, exporter_geo, molang_preview


_BUILTINS = {'state_time', 'anim_time', 'life_time', 'delta_time', 'time_stamp',
             'any_animation_finished', 'all_animations_finished', 'model_scale', 'distance_from_camera'}


def test_queries(tree):
    """Stable shortcut order for external queries used by edges and weights."""
    from .controller_nodes import STATE, hierarchy
    names = set()
    try:
        groups = hierarchy(tree)
    except ValueError:
        groups = [tree]
    for node in (node for group in groups for node in group.nodes):
        if node.bl_idname != STATE:
            continue
        for text in [out.condition for out in node.outputs] + [slot.weight for slot in node.clips] + [node.extra]:
            for m in re.finditer(r'\b(?:q|query)\.(\w+)\b(?!\s*\()', text.lower()):
                if m[1] not in _BUILTINS:
                    names.add(m[1])
    return sorted(names)[:9]


def timeline_events(table, previous, current):
    """Visit crossed events once, including the ends of a wrapped loop."""
    if not table or previous == current:
        return []
    keys = sorted((float(t), script) for t, script in table.items())
    ranges = [(previous, current)] if current >= previous else [
        (previous, math.inf), (-math.inf, current)]
    return [line for start, end in ranges for stamp, value in keys if start < stamp <= end
            for line in (value if isinstance(value, list) else [value]) if isinstance(line, str)]


def _graphs(groups, *, strict):
    """Use the same aliases and transition order as the exported JSON."""
    from .controller_nodes import STATE, export_document
    graphs = export_document(groups)[0]['animation_controllers']
    actions = {}
    for group in groups:
        name = group.identifier.strip()
        for node in group.nodes:
            if node.bl_idname != STATE:
                continue
            slots = graphs[name]['states'][node.name]['slots'] = []
            for slot in node.clips:
                if slot.nested and slot.controller:
                    slots.append(dict(controller=slot.controller.identifier.strip(), weight=slot.weight))
                elif not slot.nested and slot.action:
                    uid = slot.action['blockblend_id']
                    slots.append(dict(action=uid, weight=slot.weight))
                    actions[uid] = slot.action
                elif strict:
                    raise ValueError(f"{name} / {node.name} 的 {slot.alias} 尚未绑定")
    return graphs, actions


def advance(tree, scene, time, reset=False, *, select=True):
    """Run the playback engine one step at a time, without touching the pose."""
    from .controller_nodes import hierarchy, STATE
    arm = tree.rig
    if not arm:
        raise ValueError("请先绑定骨架")
    groups = hierarchy(tree)
    graphs, actions = _graphs(groups, strict=False)
    fps = coord.effective_fps(scene)
    clips = {}
    for uid, action in actions.items():
        entry = animlib.entry_for_id(arm, uid) or {}
        end = (entry.get('frame_end') or action.get('blockblend_frame_end') or
               scene.frame_end)
        if scene.get('blockblend_range_owner') == uid:
            end = scene.frame_end
        length = action.get('blockblend_length')
        if action.use_frame_range:
            length = coord.animation_length(action.frame_end, fps)
        elif length is None or end != 1 + round(length * fps):
            length = coord.animation_length(end, fps)
        clips[uid] = dict(bones={}, length=length, loop=entry.get('loop', 'once'),
                          metadata=json.loads(action.get('blockblend_metadata', '{}')),
                          **{k: entry[k] for k in animlib.ANIM_FIELDS if k in entry})
    previous = tree.preview
    reset = reset or not previous or time < tree.preview_start - 1e-6
    request = dict(session='step:' + tree.name, time=time, reset=reset, preview=True,
                   variables=molang_preview._parameters(scene, arm), forceStep=True,
                   program=program(arm, graphs, clips, tree.identifier.strip()), camera=camera(arm))
    result = molang_preview._evaluate(request)
    by_name = {g.identifier.strip(): g for g in groups}
    for group in groups:
        group.preview = ''
    for item in result['states']:
        group = by_name[item['graph']]
        node = group.nodes[item['state']]
        group.preview_start = item['start']
        group.preview = node.uid
        if select:
            group.nodes.active = node
            for state in group.nodes:
                if state.bl_idname == STATE:
                    state.select = state == node
    return tree.nodes[result['states'][0]['state']], not reset and tree.preview != previous


def action_graph(actions):
    """The Action editor and controller editor use the same clip clocks."""
    return {'Action': dict(initial_state='play', states={'play': dict(
        slots=[dict(action=uid) for uid in actions])})}


def entity_context(arm):
    pivots = {name.lower(): list(data.get('pivot', (0, 0, 0))) for name, data in
              arm.get('blockblend_bb_bones', {}).items()}
    return dict(pivots=pivots, scripts=json.loads(arm.get('blockblend_entity_scripts', '{}')),
                ysmSpring=getattr(arm, 'blockblend_ysm_spring', False))


def program(arm, graphs, animations, root, timeline=False):
    return dict(root=root, graphs=graphs, animations=animations, timeline=timeline,
                **entity_context(arm))


def camera(arm):
    import bpy
    from mathutils import Vector
    area = next((a for a in getattr(bpy.context.screen, 'areas', ())
                 if a.type == 'VIEW_3D'), None)
    if not area:
        return {}
    region = area.spaces.active.region_3d
    model = arm.matrix_world.inverted_safe()
    view = model @ region.view_matrix.inverted_safe()
    position = view.translation
    direction = view.to_quaternion() @ Vector((0, 0, -1))

    def angles(vec, sign=1):
        x, y, z = coord.to_bb_vec(vec)
        return [sign*math.degrees(math.atan2(y, math.hypot(x, z))),
                180-math.degrees(math.atan2(x, z))]
    return dict(distance=position.length, rotation=angles(direction, -1),
                toCamera=angles(position))


class Session:
    """Only transmit the full graph at startup or if the worker restarted."""
    def __init__(self, description, *, particles=False):
        from uuid import uuid4
        self.program = description
        self.key = ('particles:' if particles else 'preview:') + str(uuid4())
        self.kind = 'particles' if particles else 'preview'
        self.running = False

    def step(self, **params):
        request = {self.kind: True, 'session': self.key, **params}
        if not self.running:
            request['program'] = self.program
        result = molang_preview._evaluate(request)
        if result.get('needs_program'):
            result = molang_preview._evaluate(dict(request, program=self.program))
        self.running = True
        return result

    def close(self):
        if self.running and molang_preview._process is not None:
            try:
                molang_preview._evaluate(dict(session=self.key, dispose=True))
            except (RuntimeError, OSError):
                pass
        self.running = False


class Playback:
    """A transient Blender view of a nested controller hierarchy or one Action."""
    def __init__(self, tree, scene, *, action=None, arm=None, effects=None):
        from .controller_nodes import hierarchy, STATE
        self.tree, self.scene = tree, scene
        arm = self.arm = tree.rig if tree else arm
        if not arm or arm.name not in scene.objects or arm.mode == 'EDIT':
            raise ValueError("请绑定当前场景中的骨架，并退出编辑模式")
        groups = hierarchy(tree) if tree else []
        self.groups = {g.identifier.strip(): g for g in groups}
        self.initial, self.colors, self.active = {}, {}, set()
        if tree:
            graphs, used = _graphs(groups, strict=True)
            root = tree.identifier.strip()
            for group in groups:
                self.initial[group] = (group.preview, group.preview_start)
                for node in group.nodes:
                    if node.bl_idname == STATE:
                        self.colors[node] = (node.use_custom_color, tuple(node.color))
        else:
            used = {action['blockblend_id']: action}
            root, graphs = 'Action', action_graph(used)
        payload = exporter_geo.snapshot(scene, arm, animations=True)
        names = {b['id']: b['name'] for b in payload['bones']}
        self.animations = {a['id']: dict(a, bones={names[k]: v for k, v in a['bones'].items()
                                                  if k in names}) for a in payload['animations']
                           if a['id'] in used}
        self.session = Session(program(arm, graphs, self.animations, root, timeline=not tree))
        self.original = {}
        for name in names.values():
            pb = arm.pose.bones.get(name)
            if pb is not None:
                self.original[name] = (pb.rotation_mode, pb.location.copy(), pb.rotation_euler.copy(),
                                       pb.rotation_quaternion.copy(), tuple(pb.rotation_axis_angle),
                                       pb.scale.copy())
        self.pose_position = arm.data.pose_position
        from .preview_ui import sync_inputs
        sync_inputs(scene, arm)
        self.queries = test_queries(tree) if tree else []
        self.keys = [('query.' + q, q) for q in self.queries]
        self.controls = {item.variable: item for item in arm.blockblend_inputs}
        for key, item in self.controls.items():
            if len(self.keys) >= 9:
                break
            if item.kind in ('toggle', 'impulse') and key not in {k for k, _ in self.keys}:
                self.keys.append((key, item.label))
        self.overrides = {}
        self.expires = {}
        self.last, self.time = {}, -1
        self.effects = effects
        if effects is None:
            from .preview_effects import Effects
            self.effects = Effects(arm, scene)

    def toggle_query(self, index):
        if not 0 <= index < len(self.keys):
            return
        key = self.keys[index][0]
        control = self.controls.get(key)
        if control and control.kind == 'impulse':
            self.overrides[key] = 1
            self.expires[key] = self.time + control.duration
            return
        default = molang_preview._parameters(self.scene, self.arm).get(key, 0)
        try:
            high = float(default) or 1
            current = self.overrides.get(key, float(default))
        except (TypeError, ValueError):
            high = 1
            current = self.overrides.get(key, 0)
        self.overrides[key] = 0 if current else high

    def shortcuts(self):
        values = molang_preview._parameters(self.scene, self.arm)
        values.update(self.overrides)
        return '   '.join(f"{i} {label}={values.get(key, 0)}"
                          for i, (key, label) in enumerate(self.keys, 1))

    def restore(self):
        try:
            self.effects.close()
        finally:
            self.session.close()
            for name, values in self.original.items():
                pb = self.arm.pose.bones.get(name)
                if pb:
                    (pb.rotation_mode, pb.location, pb.rotation_euler, pb.rotation_quaternion,
                     pb.rotation_axis_angle, pb.scale) = values
            self.arm.data.pose_position = self.pose_position
            for group, preview in self.initial.items():
                group.preview, group.preview_start = preview
            for node in self.active:
                node.use_custom_color, node.color = self.colors[node]
            self.active.clear()

    def update(self, time):
        for key in list(self.expires):
            if self.expires[key] <= time:
                del self.expires[key], self.overrides[key]
        inputs = molang_preview._parameters(self.scene, self.arm)
        inputs.update(self.overrides)
        result = self.session.step(time=time, variables=inputs, camera=camera(self.arm))
        active = set()
        for item in result['states']:
            group = self.groups.get(item['graph'])
            if group:
                node = group.nodes[item['state']]
                group.preview, group.preview_start = node.uid, item['start']
                active.add(node)
        for node in self.active - active:
            node.use_custom_color, node.color = self.colors[node]
            node.id_data.preview = ''
        for node in active - self.active:
            node.use_custom_color = True
            node.color = (.06, .30, .24)
        self.active = active
        for item in result['states']:
            group = self.groups.get(item['graph'])
            if group:
                group.preview = group.nodes[item['state']].uid
        values = {name: dict(position=[0]*3, rotation=[0]*3, scale=[1]*3)
                  for name in self.original}
        for name, channels in result['values'].items():
            if name in values:
                values[name].update(channels)
        self.arm.data.pose_position = 'POSE'
        molang_preview.apply_values(self.arm, values, result['global'])
        self.effects.update(time, result, inputs)
        self.last, self.time = result, time
        return result['states'][0]['state']

    def label(self):
        path = ' › '.join(s['state'] for s in self.last.get('states', []))
        if not self.tree:
            path = f"{self.time:.2f} s"
        missing = self.last.get('missing') or []
        hint = '未提供 ' + missing[0].split('(')[0] if missing else ''
        return '    '.join(s for s in (path, self.effects.status(), hint, self.shortcuts()) if s)
