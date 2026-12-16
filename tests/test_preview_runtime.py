"""Protocol-level tests using the bundled MolangJS and Wintersky engines."""
import json
from types import SimpleNamespace

import pytest

from blender_addon import controllers, molang_preview, preview_assets
from blender_addon.controller_preview import Session, action_graph


@pytest.fixture(autouse=True, scope='module')
def shutdown():
    yield
    molang_preview.close()


def clip(x=0, y=0, z=0, *, loop='hold', length=1, fields=None, **extra):
    return dict(length=length, loop=loop, bones={'arm': {
        'rotation': [dict(time=0, expr=dict(x=x, y=y, z=z))]}},
        metadata={'fields': fields or {}}, **extra)


def player(animations, graphs=None, **extra):
    return Session(dict(animations=animations, graphs=graphs or action_graph(animations),
                        root='root' if graphs else 'Action', **extra))


def graph(first=None, **states):
    return dict(initial_state='default', states=dict(default=first or dict(slots=[]), **states))


def pose(result):
    return result['values']['arm']['rotation']


def path(result):
    return [(s['graph'], s['state']) for s in result['states']]


def test_arguments_camera_and_default_pivots():
    scene = SimpleNamespace(blockblend_molang_variables="""q.property('demo:step')=4
        q.variant(2, 'hand')=3
        v.force=math.max(0, q.variant(2, 'hand') - 1)""")
    p = player({'a': clip("q.property('demo:step') + v.force",
                          "q.get_default_bone_pivot('ARM', 0) + q.distance_from_camera",
                          'q.camera_rotation(0) + q.rotation_to_camera(1) + q.lod_index(1,3,7)')},
               pivots={'arm': [-4, 1, 2]})
    result = p.step(time=0, camera=dict(distance=4, rotation=[25, 10], toCamera=[-1, 42]),
                    variables=molang_preview._parameters(scene))
    assert pose(result) == [6, 8, 69]
    assert not result['missing']


def test_scripts_scope_time_and_duplicate_handler_calls():
    p = player({'a': clip('v.i', 'q.delta_time', 'query.time_stamp + q.life_time')},
               scripts={'initialize': ['v.i = 10;'], 'pre_animation': [
                   '/do_not_execute', 'v.i = v.i + 1;', '# local comment']})
    assert pose(p.step(time=0)) == [11, 0, 0]
    assert pose(p.step(time=.3)) == [12, .1, 6.3]
    assert pose(p.step(time=.3)) == [12, .1, 6.3]
    assert pose(p.step(time=.1)) == [11, 0, 2.1]


def test_layer_this_temp_reset_and_unsupported_extension():
    p = player({'a': clip('t.f = 2;return t.f;', 3, 0),
                'b': clip('this * 2', 'this + t.f', "ysm.second_order('hair',1,2,0.6,0)")})
    result = p.step(time=0)
    assert pose(result) == [6, 6, 0]
    assert any(k.startswith('ysm.second_order') for k in result['missing'])
    assert pose(p.step(time=0, variables={'ysm.second_order': 5})) == [6, 6, 5]


def test_circular_query_override_is_reported_and_worker_recovers():
    p = player({'a': clip('q.speed')})
    with pytest.raises(RuntimeError, match='循环'):
        p.step(time=0, variables={'query.speed': 'v.s', 'variable.s': 'q.speed'})
    assert pose(p.step(time=0, variables={'query.speed': '3'})) == [3, 0, 0]


def test_nested_transition_reentry_and_scoped_variables():
    root = graph(dict(slots=[dict(controller='middle', weight='v.factor'), dict(action='offset')],
                      variables={'factor': dict(input='q.speed', remap_curve={'4': 1, '0': 0})},
                      transitions=[{'off': 'q.sleep'}]),
                 off=dict(slots=[], transitions=[{'default': '!q.sleep'}]))
    middle = graph(dict(slots=[dict(controller='leaf', weight='0.5')]))
    leaf = graph(dict(slots=[dict(action='motion')], on_entry=['v.i = v.i + 1;'],
                      transitions=[{'done': 'q.state_time >= 0.5'}]),
                 done=dict(slots=[dict(action='turn')], on_exit=['v.leaves=v.leaves+1;']))
    p = player({'motion': clip(16), 'turn': clip(4), 'offset': clip(0, 'v.i', 'v.leaves')},
               {'root': root, 'middle': middle, 'leaf': leaf})
    inputs = {'query.speed': 2, 'query.sleep': 0}
    result = p.step(time=0, variables=inputs)
    assert path(result) == [('root', 'default'), ('middle', 'default'), ('leaf', 'default')]
    assert pose(result) == [4, 1, 0]
    assert pose(p.step(time=.5, variables=inputs)) == [1, 1, 0]
    off = p.step(time=.6, variables={**inputs, 'query.sleep': 1})
    assert path(off) == [('root', 'off')]
    assert len(off['ended']) == 3
    resumed = p.step(time=1, variables=inputs)
    assert pose(resumed) == [4, 2, 1]
    assert resumed['clips'][0]['time'] == 0
    assert resumed['states'][2]['id'] != result['states'][2]['id']


def test_shared_child_has_independent_state_and_effect_owners():
    twin = dict(controller='child', weight='0.5')
    p = player({'a': clip(15)}, {
        'root': graph(dict(slots=[twin, twin])),
        'child': graph(dict(slots=[dict(action='a')], sound_effects=[{'effect': 'bip'}]))})
    r = p.step(time=0)
    assert len(r['states']) == 3
    assert r['events'][0]['owner'] != r['events'][1]['owner']
    assert pose(r) == [15, 0, 0]
    assert not p.step(time=0)['events']


def test_parent_sees_child_completion_on_current_tick():
    p = player({'a': clip(5)}, {
        'root': graph(dict(slots=[dict(controller='child')],
                           transitions=[{'done': 'q.all_animations_finished'}]),
                      done={'slots': []}),
        'child': graph(dict(slots=[dict(action='a')]))})
    p.step(time=0)
    assert len(p.step(time=1)['states']) == 2
    assert path(p.step(time=1.01)) == [('root', 'done')]


def test_loop_start_delay_repeated_events_and_custom_clock():
    f = dict(sound_effects={'0.0': {'effect': 'start'}, '0.5': [{'effect': 'a'}, {'effect': 'b'}]},
             timeline={'0.25': ['v.seen=v.seen+1;']}, particle_effects={'1': {'effect': 'end'}})
    p = player({'a': clip('q.anim_time', loop='loop', start_delay='0.25',
                          loop_delay='0.125', fields=f)})
    events = lambda t: [e['item']['effect'] for e in p.step(time=t)['events']]
    assert events(0) == []
    assert events(.25) == ['start']
    assert events(.25) == []
    assert events(1.25) == ['a', 'b', 'end']
    assert p.step(time=1.3)['clips'] == []
    assert events(1.375) == ['start']
    assert events(2.55) == ['a', 'b', 'end', 'start']
    assert p.step(time=2.55)['variables']['variable.seen'] == 2
    a = player({'x': clip('q.anim_time', anim_time_update='q.anim_time + 2 * q.delta_time')})
    a.step(time=0)
    assert pose(a.step(time=.05))[0] == pytest.approx(.1)
    assert pose(a.step(time=.1))[0] == pytest.approx(.2)


def test_shortest_transition_and_override():
    p = player({'a': clip(170), 'b': clip(-170)}, {
        'root': graph(dict(slots=[dict(action='a')], transitions=[{'turn': '1'}],
                           blend_transition=1, blend_via_shortest_path=True),
                      turn=dict(slots=[dict(action='b')]))})
    assert pose(p.step(time=0))[0] == 170
    p.step(time=.1)
    assert abs(pose(p.step(time=.6))[0]) == pytest.approx(180)
    assert pose(p.step(time=1.1))[0] == -170
    p = player({'a': clip(20), 'b': clip(4, fields={'override_previous_animation': True})})
    assert pose(p.step(time=0))[0] == 4


def test_seek_across_delayed_loops_keeps_actual_age_and_silences_zero_weight_effects():
    fields = {'sound_effects': {'0.25': {'effect': 'blip'}}}
    p = player({'a': clip(loop='loop', loop_delay='0.125', fields=fields)})
    p.step(time=0)
    assert [e['age'] for e in p.step(time=2.625)['events']] == [2.375, 1.25, .125]
    p = player({'a': clip(fields=fields), 'muted': clip(fields=fields, blend_weight='0')}, {
        'root': graph(dict(slots=[dict(controller='child', weight='0'), dict(action='muted')])),
        'child': graph(dict(slots=[dict(action='a')], particle_effects=[{'effect': 'flash'}]))})
    assert not p.step(time=0)['events']
    assert not p.step(time=.25)['events']


def test_recover_sessions_after_process_restart():
    p = player({'a': clip(5)})
    assert pose(p.step(time=0))[0] == 5
    molang_preview.close()
    assert pose(p.step(time=.1))[0] == 5
    p.close()


def test_controller_project_uuid_roundtrip():
    doc = {'format_version': '1.19.0', 'animation_controllers': {
        'controller.animation.body': dict(initial_state='default', states={'default': dict(
            animations=[{'head': 'v.amount'}], variables={'speed': dict(input='q.speed',
                remap_curve={'0': 0, '1': 1})})}),
        'controller.animation.head': dict(initial_state='default', states={'default': {}})}}
    bindings = {('controller.animation.body', 'default', 0): 'controller.animation.head'}
    raw = controllers.to_project(doc, bindings)
    assert raw[0]['states'][0]['animations'][0]['animation'] == raw[1]['uuid']
    assert controllers.from_project(raw) == (doc, bindings)


def test_jsonc_and_scoped_resource_pack(tmp_path):
    pack = tmp_path/'pack'
    for folder in ('entity', 'particles', 'textures', 'sounds'):
        (pack/folder).mkdir(parents=True)
    entity = pack/'entity/a.entity.json'
    entity.write_text('''/*header*/{"minecraft:client_entity":{"description":{
        "identifier":"test:demo//abc", "sound_effects":{"beep":"demo.voice","missing":"escape"},
        "particle_effects":{"hit":"demo:hit"}, "animations":{"a":"animation.demo"},
        "scripts":{"pre_animation":["v.x = 1;"],"animate":["a"]}, // keep this comment out
    }}}''')
    (pack/'sounds/sound_definitions.json').write_text(json.dumps({'sound_definitions': {
        'demo.voice': {'sounds': [dict(name='sounds/a', pitch=[1, 1.2])]},
        'escape': {'sounds': ['../out']}}}))
    (pack/'sounds/a.ogg').touch()
    (tmp_path/'out.wav').touch()
    particle = pack/'particles/hit.json'
    particle.write_text('''{"particle_effect":{"description":{"identifier":"demo:hit",
       "basic_render_parameters":{"texture":"textures/spark"}}}}''')
    texture = pack/'textures/spark.png'
    texture.touch()
    files, aliases, scripts = preview_assets.from_entity(entity)
    result = {a['alias']: a for a in files}
    assert aliases == {'a': 'animation.demo'}
    assert scripts == {'pre_animation': ['v.x = 1;']}
    assert result['beep']['pitch'] == pytest.approx(1.1)
    assert result['beep']['path'] == str(pack/'sounds/a.ogg')
    assert not result['missing'].get('path')
    assert result['hit']['path'] == str(particle)
    assert preview_assets.particle_texture(particle, preview_assets.read_json(particle)) == texture


def test_project_file_only_event_and_explicit_path_export(tmp_path):
    raw = {'animations': [{'animators': {'effects': {'keyframes': [
        {'channel': 'particle', 'data_points': [{'file': 'dust.particle.json'}]}]}}}]}
    assert preview_assets.project_files(raw, tmp_path) == [
        dict(kind='particle', alias='dust', path=str(tmp_path/'dust.particle.json'))]
    preview_assets.write_project_files(raw, {('particle', 'dust'): 'new.json'})
    point = raw['animations'][0]['animators']['effects']['keyframes'][0]['data_points'][0]
    assert point == {'effect': 'dust', 'file': 'new.json'}


def test_spring_is_opt_in_named_and_time_scoped():
    expr = "ysm.second_order('头发', q.speed, 2, 0.6, 0)"
    p = player({'e': clip(expr, expr)}, ysmSpring=True)
    assert pose(p.step(time=0, variables={'query.speed': 0})) == [0, 0, 0]
    r = p.step(time=.05, variables={'query.speed': 5})
    assert pose(r)[0] == pose(r)[1] and 0 < pose(r)[0] < 5
    assert not r['missing']
    for i in range(2, 21):
        r = p.step(time=i/20, variables={'query.speed': 5})
    assert pose(r)[0] == pytest.approx(5, abs=.01)
    assert pose(p.step(time=0, variables={'query.speed': 2})) == [2, 2, 0]


def test_baked_expression_uses_entity_scripts_and_pivots():
    from blender_addon.exporter_anim import _bake_expressions
    sample = clip("v.b + q.get_default_bone_pivot('hat', 1)", fps=4,
                  fields={'timeline': {'0.25': 'v.b = 7;'}})
    result = _bake_expressions(sample, {}, dict(scripts={'initialize': ['v.b = 2;']},
                                               pivots={'hat': [0, 4, 0]}))
    assert [key['value'][0] for key in result['arm']['rotation']] == [6, 6, 11, 11, 11]


def test_generate_variable_controls_from_real_channel_usage():
    channels = {'hat': {'scale': {'0': {'x': '!v.hat', 'y': 'v.cat', 'z': 'v.eye == 2'}}},
                'arm': {'position': {'0': {'x': 'q.speed * 4', 'y': 'v.hat == 1 ? 2 : 0',
                                            'z': "q.property('v.ignored') + q.anim_time"}}}}
    result = molang_preview.input_controls(dict(expr=channels), ['v.tmp = q.is_moving;', 'v.tmp'])
    assert result == {'query.speed': "slider('speed')", 'query.is_moving': "toggle('is_moving')",
                      'variable.hat': "toggle('hat')", 'variable.cat': "toggle('cat')",
                      'variable.eye': "slider('eye', 1, 0, 2)"}


def test_export_paths_only_in_project(tmp_path):
    files = {('sound', 'yes'): tmp_path/'sounds/a.wav', ('particle', 'external'): tmp_path.parent/'p.json'}
    assert preview_assets.export_paths(files, tmp_path/'a.bbmodel', True) == {
        ('sound', 'yes'): 'sounds/a.wav'}
    assert preview_assets.export_paths(files, tmp_path/'a.bbmodel', False) == {k: str(v) for k, v in files.items()}


def test_wintersky_sound_hook_detached_particles_and_expiry():
    data = {'particle_effect': {'description': {'identifier': 'example:burst',
             'basic_render_parameters': {'material': 'particles_blend'}},
        'events': {'ping': {'sound_effect': {'event_name': 'sparkle'}}}, 'components': {
            'minecraft:emitter_lifetime_events': {'creation_event': 'ping'},
            'minecraft:emitter_rate_instant': {'num_particles': 2},
            'minecraft:emitter_lifetime_once': {'active_time': .1},
            'minecraft:emitter_shape_point': {}, 'minecraft:particle_initial_speed': 0,
            'minecraft:emitter_local_space': {'position': True, 'rotation': True},
            'minecraft:particle_lifetime_expression': {'max_lifetime': .4},
            'minecraft:particle_appearance_billboard': {'facing_camera_mode': 'rotate_xyz',
                'size': ['v.radius', 'v.radius'], 'uv': {
                    'texture_width': 1, 'texture_height': 1, 'uv': [0, 0], 'uv_size': [1, 1]}}}}}
    p = Session(dict(assets={'burst': data}), particles=True)
    events = [dict(item=dict(effect='burst', locator='tip', pre_effect_script='v.radius=0.125;',
                             bind_to_actor=False), owner=1, age=0, source='1')]
    def anchor(height):
        return {'tip': [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, height, 0, 1]}
    initial = p.step(time=0, events=events, anchors=anchor(2), ended=[])
    assert initial['count'] == 2 and len(initial['groups']['burst'][0]) == 24
    assert initial['sounds'] == [dict(effect='sparkle', locator='tip')]
    moving = p.step(time=.1, events=[], anchors=anchor(4), ended=[1])
    assert not moving['sounds']
    assert sum(moving['groups']['burst'][0][2:12:3])/4 == pytest.approx(2)
    end = p.step(time=.8, events=[], anchors=anchor(4), ended=[])
    assert end['count'] == 0 and end['emitters'] == 0
