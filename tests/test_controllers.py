"""Controller documents must survive round trips without reordering transitions."""
import pytest

from blender_addon import animation_project, controllers


def document(state):
    return {'format_version': controllers.VERSION, 'animation_controllers': {
        'controller.animation.sample': {'initial_state': 'default',
                                        'states': {'default': state, 'walking': {}, 'running': {}}}}}


def test_uuid_links_and_repeated_target_keep_priority():
    selected = ('controller.animation.sample', 'default', 1)
    data = document({
        'animations': ['idle', {'move': 'v.speed'}],
        'on_entry': ['v.speed = 0;', 'v.ready = 1;'],
        'on_exit': ['/event entity @s ready'],
        'transitions': [{'running': 'v.speed > 2'}, {'walking': 'v.speed > 1'}, {'running': 'q.sprint'}],
        'blend_transition': {'0.0': 1, '0.1': .8, '0.7': 0},
        'particle_effects': [{'effect': 'dust'}, {'effect': 'light', 'bind_to_actor': False}]})
    items = controllers.to_project(data, {selected: 'walk-uuid'})
    default, walk, run = items[0]['states']
    assert [e['target'] for e in default['transitions']] == [run['uuid'], walk['uuid'], run['uuid']]
    assert default['particles'][0]['bind_to_actor'] is True
    assert controllers.from_project(items) == (data, {selected: 'walk-uuid'})
    walk['name'] = 'renamed'
    result, _ = controllers.from_project(items)
    assert result['animation_controllers'][selected[0]]['states']['default']['transitions'][1] == {
        'renamed': 'v.speed > 1'}


@pytest.mark.parametrize('state', [
    {'animations': ['']}, {'animations': [{'a': None}]}, {'animations': [{'a': True}]},
    {'transitions': [{'walking': ' '}]}, {'transitions': [{'missing': '1'}]},
    {'transitions': [{'walking': '1', 'running': '1'}]}, {'transitions': {}},
    {'blend_transition': -1}, {'blend_transition': float('inf')},
    {'blend_transition': {'0': 1, '0.2': 1, '.2': 0}},
    {'blend_transition': {'x': 0}}, {'blend_transition': {'-1': 1}},
    {'on_entry': [1]}, {'sound_effects': [{'effect': ' '}]},
])
def test_invalid_document_is_rejected_before_import(state):
    with pytest.raises(ValueError):
        controllers.validate(document(state))


def test_duplicate_and_dangling_names_are_not_silently_accepted():
    with pytest.raises(ValueError, match='重复'):
        controllers.loads('{"states":{"a":{},"a":{}}}')
    items = controllers.to_project(document({'transitions': [{'walking': '1'}]}), {})
    items[0]['states'].pop(1)
    with pytest.raises(ValueError, match='目标'):
        controllers.from_project(items)


def test_project_effect_and_expression_fields():
    fields = {'timeline': {'0.5': ['v.a = 1;', 'v.b = 2;']},
              'particle_effects': {'1.0': {'effect': 'test', 'locator': 'body',
                                           'pre_effect_script': 'v.x = 2;', 'bind_to_actor': False}}}
    assert animation_project.read_effects(animation_project.write_effects(fields)) == fields
    frames = [dict(time=.25, channel='position', interpolation='bezier',
                   bezier_right_time=[.1, .2, .3], bezier_right_value=[1, 2, 3],
                   data_points=[dict(x='0', y='1', z='q.speed'), dict(x=0, y='v.height', z='3')])]
    data = {'animations': [dict(name='animation.sample', animators={
        'a': dict(name='body', keyframes=frames, rotation_global=True)})]}
    parsed, = animation_project.parse_animations(data)
    key, = parsed['bones']['body']['position']
    assert key['expr'] == dict(x=0, y=1, z='q.speed') and key['post'] == [0, 'v.height', 3]
    assert key['bezier_right_time'] == [.1, .2, .3]
    assert parsed['metadata']['bone_fields']['body']['relative_to'] == {'rotation': 'entity'}
    del data['animations'][0]['animators']['a']['name']
    data['outliner'] = [{'children': [{'uuid': 'a', 'name': 'old_project_bone'}]}]
    assert 'old_project_bone' in animation_project.parse_animations(data)[0]['bones']
