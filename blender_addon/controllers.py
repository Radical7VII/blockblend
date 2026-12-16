"""Bedrock controller documents and Blockbench 5 project state machines.

Names in Bedrock are keys. Project files use UUID references instead. Never
infer transition order from node locations or the order links were created.
"""
import json
import math
from uuid import uuid4

VERSION = '1.19.0'
SUFFIX = '.animation_controllers.json'


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"重复的 JSON 键：{key}")
        result[key] = value
    return result


def loads(text):
    return json.loads(text, object_pairs_hook=_unique)


def pair(item, *, animation=False):
    if animation and isinstance(item, str):
        return item, ''
    if not isinstance(item, dict) or len(item) != 1:
        raise ValueError(f"需要单个名称和表达式：{item}")
    return next(iter(item.items()))


def _number(value):
    return type(value) in (float, int) and math.isfinite(value)


def validate(document):
    controllers = document.get('animation_controllers') if isinstance(document, dict) else None
    if not isinstance(controllers, dict) or not controllers:
        raise ValueError("缺少 animation_controllers")
    for name, controller in controllers.items():
        states = controller.get('states') if isinstance(controller, dict) else None
        if not isinstance(name, str) or not name.strip() or not isinstance(states, dict) or not states:
            raise ValueError(f"{name} 缺少状态")
        initial = controller.get('initial_state', 'default')
        if not isinstance(initial, str) or initial not in states:
            raise ValueError(f"{name} 找不到初始状态 {initial}")
        for key, state in states.items():
            if not isinstance(key, str) or not key.strip() or not isinstance(state, dict):
                raise ValueError(f"{name} 状态无效：{key}")
            for field in ('animations', 'transitions', 'on_entry', 'on_exit',
                          'sound_effects', 'particle_effects'):
                if not isinstance(state.get(field, []), list):
                    raise ValueError(f"{key}.{field} 应为列表")
            for item in state.get('transitions', []):
                target, condition = pair(item)
                if target not in states or not isinstance(condition, str) or not condition.strip():
                    raise ValueError(f"{key} → {target} 目标或条件无效")
            for item in state.get('animations', []):
                alias, weight = pair(item, animation=True)
                if (not isinstance(alias, str) or not alias.strip()
                        or not (isinstance(weight, str) or _number(weight))):
                    raise ValueError(f"{key} 动画引用无效")
            blend = state.get('blend_transition', 0)
            if isinstance(blend, dict):
                try:
                    times = {float(t) for t in blend}
                except (ValueError, TypeError):
                    raise ValueError(f"{key} 混合曲线时间无效") from None
                if (len(times) != len(blend) or not times or max(times) <= 0
                        or any(not math.isfinite(t) or t < 0 for t in times)
                        or not all(_number(v) for v in blend.values())):
                    raise ValueError(f"{key} 混合曲线无效")
            elif not _number(blend) or blend < 0:
                raise ValueError(f"{key} 混合时间无效")
            if not isinstance(state.get('blend_via_shortest_path', False), bool):
                raise ValueError(f"{key}.blend_via_shortest_path 需要布尔值")
            for field in ('on_entry', 'on_exit'):
                if any(not isinstance(v, str) for v in state.get(field, [])):
                    raise ValueError(f"{key}.{field} 需要脚本文本")
            variables = state.get('variables', {})
            if not isinstance(variables, dict):
                raise ValueError(f"{key}.variables 需要 JSON 对象")
            for var, spec in variables.items():
                if not var or not isinstance(spec, dict) or not (
                        isinstance(spec.get('input'), str) or _number(spec.get('input'))):
                    raise ValueError(f"{key} 的变量 {var} 缺少 input")
                if 'remap_curve' in spec:
                    points = spec['remap_curve']
                    try:
                        coords = set(map(float, points))
                        valid = (isinstance(points, dict) and len(coords) == len(points) > 0
                                 and all(map(math.isfinite, coords)) and all(map(_number, points.values())))
                    except (ValueError, TypeError):
                        valid = False
                    if not valid:
                        raise ValueError(f"{key} 的变量 {var} 映射曲线无效")
            for field in ('particle_effects', 'sound_effects'):
                if any(not isinstance(v, dict) or not isinstance(v.get('effect'), str)
                       or not v['effect'].strip() for v in state.get(field, [])):
                    raise ValueError(f"{key}.{field} 缺少 effect")
    return controllers


def from_project(items):
    """Bindings are Action UUIDs or the unique names of referenced controllers."""
    result = {}
    bindings = {}
    controllers = {c['uuid']: c['name'] for c in items if c.get('uuid')}
    for item in items:
        name = item['name']
        nodes = item['states']
        names = {node['uuid']: node['name'] for node in nodes}
        if name in result or len(names) != len(nodes) or len(set(names.values())) != len(nodes):
            raise ValueError(f"{name} 存在重复控制器或状态")
        states = {}
        for node in nodes:
            key = node['name']
            state = states[key] = dict(node.get('blockblend_extra', {}))
            for i, clip in enumerate(node.get('animations', [])):
                alias, weight = clip['key'], clip.get('blend_value')
                state.setdefault('animations', []).append({alias: weight} if weight not in (None, '') else alias)
                if clip.get('animation'):
                    bindings[name, key, i] = controllers.get(clip['animation'], clip['animation'])
            for edge in node.get('transitions', []):
                target = names.get(edge.get('target'), '')
                state.setdefault('transitions', []).append({target: edge['condition']})
            for field in ('on_entry', 'on_exit'):
                if node.get(field):
                    state[field] = node[field].splitlines()
            for field, attr in [('sound_effects', 'sounds'), ('particle_effects', 'particles')]:
                if node.get(attr):
                    state[field] = [{k: v for k, v in effect.items() if k not in ('uuid', 'file')
                                     and not (k == 'bind_to_actor' and v is True)
                                     and not (k in ('locator', 'pre_effect_script') and not v)}
                                    for effect in node[attr]]
            duration = node.get('blend_transition', 0)
            if duration:
                curve = node.get('blend_transition_curve')
                state['blend_transition'] = ({str(round(float(t)*duration, 6)): v
                                              for t, v in curve.items()} if curve else duration)
            if node.get('blend_via_shortest_path'):
                state['blend_via_shortest_path'] = True
        initial = names.get(item.get('initial_state'), next(iter(states), ''))
        result[name] = dict(initial_state=initial, states=states)
    document = dict(format_version=VERSION, animation_controllers=result)
    validate(document)
    return document, bindings


def to_project(document, bindings):
    items = []
    contents = validate(document)
    ids_by_name = {name: str(uuid4()) for name in contents}
    for name, controller in contents.items():
        ids = {key: str(uuid4()) for key in controller['states']}
        nodes = []
        for key, state in controller['states'].items():
            clips, edges = [], []
            for i, item in enumerate(state.get('animations', [])):
                alias, weight = pair(item, animation=True)
                target = bindings.get((name, key, i), '')
                clips.append(dict(uuid=str(uuid4()), key=alias, blend_value=str(weight),
                                  animation=ids_by_name.get(target, target)))
            for item in state.get('transitions', []):
                target, condition = pair(item)
                edges.append(dict(uuid=str(uuid4()), target=ids[target], condition=condition))
            duration = state.get('blend_transition', 0)
            curve = {}
            if isinstance(duration, dict):
                points = duration
                duration = max(map(float, points))
                curve = {str(float(t)/(duration or 1)): v for t, v in points.items()}
            nodes.append(dict(name=key, uuid=ids[key], animations=clips, transitions=edges,
                              on_entry='\n'.join(state.get('on_entry', [])),
                              on_exit='\n'.join(state.get('on_exit', [])),
                              blend_transition=duration, blend_transition_curve=curve,
                              blend_via_shortest_path=state.get('blend_via_shortest_path', False),
                              particles=[dict({'bind_to_actor': True}, **p, uuid=str(uuid4()), file='')
                                         for p in state.get('particle_effects', [])],
                              sounds=[dict(p, uuid=str(uuid4()), file='') for p in state.get('sound_effects', [])]))
            other = {k: v for k, v in state.items() if k not in (
                'animations', 'transitions', 'on_entry', 'on_exit', 'blend_transition',
                'blend_via_shortest_path', 'sound_effects', 'particle_effects')}
            if other:
                nodes[-1]['blockblend_extra'] = other
        items.append(dict(name=name, uuid=ids_by_name[name], type='animation_controller',
                          initial_state=ids[controller.get('initial_state', 'default')], states=nodes))
    return items
