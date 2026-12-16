"""Integration of Blender node graphs, offline projects and native Action creation."""
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blender_addon
from blender_addon import (animlib, asset_io, controller_nodes as cn, controllers,
                           jsonimport, controller_preview, animation_project, molang_preview)

bpy.ops.wm.read_factory_settings(use_empty=True)
blender_addon.register()
scene = bpy.context.scene
arm, _ = jsonimport.import_geometry(scene, dict(bones=[dict(name='body', pivot=[0]*3)]))
scene.render.fps = 30
scene.render.fps_base = 1.001
assert bpy.ops.blockblend.anim_new(name="animation.foo.idle", loop="loop", seconds=1.25,
                                   group="foo") == {'FINISHED'}
idle = animlib.current_action(arm)
assert idle.use_cyclic and idle.use_frame_range and idle.frame_start == 1
assert abs(idle.frame_end - (1+1.25*30/1.001)) < .0001
assert idle.blockblend_export_group == 'foo'
pb = arm.pose.bones['body']
pb.location.x = .125
pb.keyframe_insert(data_path='location', frame=1)
assert bpy.ops.blockblend.anim_new(name="animation.foo.walk", loop="hold", frames=30,
                                   duration_mode='FRAMES', group="foo") == {'FINISHED'}
walk = animlib.current_action(arm)
pb.location.x = .5
pb.keyframe_insert(data_path='location', frame=1)
pb.rotation_mode = 'XZY'
pb.rotation_euler.y = .5
pb.keyframe_insert(data_path='rotation_euler', frame=1, index=1)
pb.scale.z = 1.75
pb.keyframe_insert(data_path='scale', frame=1, index=2)
pb.scale.x = .875  # unkeyed component must survive switching
assert bpy.ops.blockblend.anim_use(anim_id=idle['blockblend_id']) == {'FINISHED'}
assert abs(pb.rotation_euler.y) < 1e-5 and pb.scale.z == 1 and pb.scale.x == .875
assert bpy.ops.blockblend.anim_use(anim_id=walk['blockblend_id']) == {'FINISHED'}
assert abs(pb.rotation_euler.y - .5) < 1e-5 and pb.scale.z == 1.75
pb.scale.x = 1
assert scene.frame_end == 31 and walk.frame_end == 31 and not walk.use_cyclic
assert animlib.current(arm)[0]['loop'] == 'hold'
event = bpy.ops.blockblend.anim_event
assert event(kind='timeline', seconds=.5, script='v.x = 1;') == {'FINISHED'}
assert event(kind='timeline', seconds=.5, script='v.x = 2;') == {'FINISHED'}
assert event(kind='timeline', stamp='0.5', index=0, seconds=.5, script='v.y = 1;') == {'FINISHED'}
assert event(kind='sound_effects', seconds=.5, effect='foot') == {'FINISHED'}
assert event(kind='sound_effects', seconds=.75, effect='discard') == {'FINISHED'}
assert event(kind='sound_effects', stamp='0.75', index=0, remove=True) == {'FINISHED'}
assert event(kind='particle_effects', seconds=.25, effect='dust', locator='foot', bind=False,
             script='v.speed = 7;') == {'FINISHED'}
effects = dict(timeline={'0.5': ['v.y = 1;', 'v.x = 2;']}, sound_effects={'0.5': {'effect': 'foot'}},
               particle_effects={'0.25': dict(effect='dust', locator='foot', bind_to_actor=False,
                                              pre_effect_script='v.speed = 7;')})
assert json.loads(walk['blockblend_metadata'])['fields'] == effects
controller = 'controller.animation.foo'
states = {
    'default': dict(animations=['idle'], transitions=[{'walk': 'q.speed > 0 && v.ready'},
                                                     {'other': '1'}], on_entry=['v.ready = 1;']),
    'walk': dict(animations=[{'walk': 'q.speed'}, 'idle'], blend_transition=.15,
                 on_exit=['v.ready = 0;'], transitions=[{'default': '!q.speed'}],
                 sound_effects=[{'effect': 'step'}], particle_effects=[{'effect': 'dust', 'locator': 'foot'}]),
    'other': dict(blend_transition={'0.0': 1, '0.5': 0}, blend_via_shortest_path=True)}
data = dict(format_version='1.19.0', animation_controllers={
    controller: dict(initial_state='default', states=states)})
tree, = cn.import_document(arm, data)
assert tree.nodes['walk'].clips[0].action == walk
assert tree.nodes['walk'].particle_effects[0].locator == 'foot'
assert tree.nodes['walk'].sound_effects[0].effect == 'step'
assert cn.entity_references(tree) == {
    'animations': {'idle': idle.name, 'walk': walk.name, 'foo': controller},
    'scripts': {'animate': ['foo']}}
tree.nodes['walk'].clips[0].action = None
assert cn.bind_missing(tree) == (1, 0)
assert tree.nodes['walk'].clips[0].action == walk
assert cn.export_document([tree])[0] == data
scene.blockblend_molang_variables = 'query.speed = 1'
# Simulate elapsed time without touching the user's animation stack.
tree.nodes['default'].blend = .5
scene.blockblend_molang_variables = 'q.speed = 0.5; q.grounded = 1'
before = (tuple(pb.location), pb.rotation_mode, scene.frame_current_final, arm.data.pose_position)
player = controller_preview.Playback(tree, scene)
assert player.update(0) == 'default'
assert abs(pb.location.x - .125) < 1e-4
assert player.update(.125) == 'walk'
assert abs(pb.location.x - .125) < 1e-4
assert player.update(.375) == 'walk'
assert abs(pb.location.x - .25) < 1e-4, pb.location.x
assert player.update(.625) == 'walk'
assert abs(pb.location.x - .375) < 1e-4
assert player.queries == ['speed']
player.toggle_query(0)
assert player.update(.75) == 'default'
player.toggle_query(0)
assert player.update(1.0) == 'walk'
assert scene.blockblend_molang_variables == 'q.speed = 0.5; q.grounded = 1'
player.restore()
assert before == (tuple(pb.location), pb.rotation_mode, scene.frame_current_final, arm.data.pose_position)
assert animlib.current_action(arm) == walk and len(bpy.data.actions) == 2
tree.nodes['default'].blend = 0
assert controller_preview.timeline_events({'0.0': 'a', '0.2': 'b', '1.0': 'c'}, .9, .1) == ['c', 'a']
assert controller_preview.timeline_events({'0.5': 'a'}, .5, .5) == []
tree.nodes['walk'].outputs[0].condition = 'v.x == 2 && v.y == 1'
player = controller_preview.Playback(tree, scene)
assert player.update(0) == 'default'
assert player.update(.125) == 'walk'
assert player.update(.25) == 'walk'
assert player.update(.625) == 'walk'
assert player.update(.65) == 'default'
player.restore()
tree.nodes['walk'].outputs[0].condition = '!q.speed'
scene.blockblend_molang_variables = 'query.speed = 1'
assert cn.step(tree, scene, reset=True).name == 'default'
assert cn.step(tree, scene).name == 'walk'
scene.blockblend_molang_variables = 'query.speed = 0'
assert cn.step(tree, scene).name == 'default'
tree.nodes['default'].outputs.move(0, 1)
scene.blockblend_molang_variables = 'query.speed = 1'
assert cn.step(tree, scene).name == 'other'
tree.nodes['default'].outputs.move(1, 0)
tree.nodes['walk'].name = 'moving'
assert cn.export_document([tree])[0]['animation_controllers'][controller]['states']['default']['transitions'][0] == {'moving':'q.speed > 0 && v.ready'}
tree.nodes['moving'].name = 'walk'
assert cn.export_document([tree])[0] == data
try:
    cn.import_document(arm, data)
    assert False, "duplicate import"
except ValueError:
    assert len(cn.trees(arm)) == 1
with TemporaryDirectory() as folder:
    folder = Path(folder)
    project = folder/'foo.bbmodel'
    asset_io.export(scene, arm, 'bbmodel', project)
    raw = json.loads(project.read_text())
    assert len(raw['animations']) == 2
    assert raw['animations'][0]['length'] == 1.25
    assert raw['animations'][0]['group_name'] == 'foo'
    assert raw['animation_variable_placeholders'] == 'query.speed = 1'
    frames = raw['animations'][1]['animators']['effects']['keyframes']
    assert next(k for k in frames if k['channel'] == 'timeline')['data_points'] == [
        {'script': 'v.y = 1;\nv.x = 2;'}]
    assert animation_project.read_effects(frames) == effects
    assert controllers.from_project(raw['animation_controllers'])[0] == data
    scene.blockblend_molang_variables = 'query.speed = 0'
    rig, _ = jsonimport.import_geometry(scene, asset_io.load_model(project))
    assert molang_preview._parameters(scene, rig) == {'query.speed': '1'}
    assert molang_preview._parameters(scene, arm) == {'query.speed': '0'}
    new, = cn.trees(rig)
    assert new.rig == rig and new.nodes['walk'].clips[0].action != walk
    assert cn.entity_references(new) == cn.entity_references(tree)
    new.nodes['walk'].clips[0].action = None
    assert cn.bind_missing(new) == (1, 0)
    assert cn.export_document([new])[0] == data
    assert len(animlib.entries(rig)) == 2
    assert len(animlib.entries(arm)) == 2
    bedrock = folder/'out.animation.json'
    asset_io.export(scene, rig, 'group', bedrock, group='foo', numeric=False)
    exported = json.loads(bedrock.read_text())['animations'][walk.name]
    assert {key: exported[key] for key in effects} == effects
    other = folder/'copy.bbmodel'
    asset_io.export(scene, rig, 'bbmodel', other)
    assert [a['name'] for a in json.loads(other.read_text())['animations']] == [idle.name, walk.name]
    assert bpy.ops.blockblend.controller_file(write=True, filepath=str(folder/'test.json')) == {'FINISHED'}
    assert json.loads((folder/'test.json').read_text()) == data
    bpy.ops.wm.save_as_mainfile(filepath=str(folder/'test.blend'))
    bpy.ops.wm.open_mainfile(filepath=str(folder/'test.blend'))
    groups = [t for t in bpy.data.node_groups if t.bl_idname == cn.TREE]
    assert len(groups) == 2
    for group in groups:
        assert cn.export_document([group])[0] == data
        assert group.nodes['walk'].clips[0].action in cn._actions(group.rig)
        assert json.loads(group.nodes['walk'].clips[0].action['blockblend_metadata'])['fields'] == effects
    scene = bpy.context.scene
    scene.blockblend_active_armature = groups[0].rig
    assert bpy.ops.blockblend.controller_delete(tree_name=groups[0].name) == {'FINISHED'}
    assert len(cn.trees(scene.blockblend_active_armature)) == 0
    assert len(bpy.data.actions) == 4
blender_addon.unregister()
print("CONTROLLER PROJECT ROUNDTRIP OK")
