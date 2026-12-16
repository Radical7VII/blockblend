"""Blender + real worker + local resource pack. No audio hardware is required."""
import json
import math
from pathlib import Path
import sys
import tempfile
import wave

import bpy
import aud

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blender_addon
from blender_addon import (animlib, asset_io, controller_nodes as cn, controller_preview,
                           controllers, jsonimport, molang_preview, preview_ui, preview_effects,
                           watcher)

bpy.ops.wm.read_factory_settings(use_empty=True)
blender_addon.register()


class Voice:
    def __init__(self):
        self.status = aud.STATUS_PLAYING
        self.position = 0

    def stop(self):
        self.status = aud.STATUS_STOPPED


class Device:
    def __init__(self):
        self.calls = []

    def play(self, sound):
        assert isinstance(sound, aud.Sound)
        self.calls.append(Voice())
        return self.calls[-1]


def setup_pack(root):
    for folder in ('entity', 'sounds', 'particles'):
        (root/folder).mkdir()
    with wave.open(str(root/'sounds/ping.wav'), 'wb') as stream:
        stream.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
        stream.writeframes(bytes(32000))
    (root/'sounds/sound_definitions.json').write_text(json.dumps(
        {'sound_definitions': {'test.ping': {
            'sounds': [dict(name='sounds/ping', volume=.25, pitch=1.5)]}}}))
    particles = {
        'minecraft:emitter_local_space': {'position': True, 'rotation': True},
        'minecraft:emitter_lifetime_once': {'active_time': .6},
        'minecraft:emitter_rate_instant': {'num_particles': 2},
        'minecraft:emitter_shape_point': {},
        'minecraft:particle_motion_dynamic': {'linear_acceleration': [0, 0, 0]},
        'minecraft:particle_initial_speed': 0,
        'minecraft:particle_lifetime_expression': {'max_lifetime': .6},
        'minecraft:particle_appearance_billboard': {
            'size': ['v.radius', 'v.radius'], 'facing_camera_mode': 'rotate_xyz',
            'uv': {'texture_width': 1, 'texture_height': 1, 'uv': [0, 0], 'uv_size': [1, 1]}}}
    (root/'particles/halo.particle.json').write_text(json.dumps({
        'format_version': '1.10.0', 'particle_effect': {
            'description': {'identifier': 'test:halo', 'basic_render_parameters': {
                'material': 'particles_blend'}}, 'components': particles}}))
    entity = root/'entity/item.entity.json'
    entity.write_text(json.dumps({'minecraft:client_entity': {'description': {
        'sound_effects': {'beep': 'test.ping'}, 'particle_effects': {'stars': 'test:halo'},
        'animations': {'move': 'animation.test.raise', 'perform': 'controller.animation.inner'},
        'scripts': {'initialize': ['v.ready = 1;'], 'pre_animation': ['v.speed = q.amount * 2;']}}}}))
    return entity


def center(fx):
    row = fx.overlay.groups['stars'][0]
    return [sum(row[j:12:3])/4 for j in range(3)]


def run(root):
    entity = setup_pack(root)
    s = bpy.context.scene
    s.render.fps = 24
    arm, _ = jsonimport.import_geometry(s, dict(bones=[
        dict(name='body', pivot=[0, 0, 0], locators={'tip': [0, 16, 0]})]))
    s.blockblend_active_armature = arm
    arm.select_set(True)
    bpy.context.view_layer.objects.active = arm
    assert bpy.ops.blockblend.anim_new(name='animation.test.raise', seconds=1, loop='hold') == {'FINISHED'}
    action = animlib.current_action(arm)
    pb = arm.pose.bones['body']
    for frame, height in [(1, 0), (13, 1)]:
        pb.location.z = height
        pb.keyframe_insert(data_path='location', frame=frame)
    event = bpy.ops.blockblend.anim_event
    assert event(kind='timeline', seconds=.125, script='v.happened = 1;') == {'FINISHED'}
    assert event(kind='sound_effects', seconds=.25, effect='beep') == {'FINISHED'}
    assert event(kind='particle_effects', seconds=.5, effect='stars', locator='tip', bind=False,
                 script='v.radius = 0.035;') == {'FINISHED'}
    # Entity imported before the graphs, with aliases unrelated to action names.
    assert bpy.ops.blockblend.read_entity(filepath=str(entity)) == {'FINISHED'}
    assert len(arm.blockblend_effect_files) == 2
    controls = "q.amount = slider('Amount',0.125,0,1)\nq.go = toggle('Go')\nv.hit = impulse('Hit',0.5)"
    molang_preview.set_variables(s, controls, arm)
    preview_ui.sync_inputs(s, arm)
    amount, go, hit = arm.blockblend_inputs
    amount.amount = .49
    assert molang_preview._parameters(s, arm)['query.amount'] == .5
    assert bpy.ops.blockblend.pulse(index=2) == {'FINISHED'}
    assert hit.number() == 1 and preview_ui.button_data(arm)[-1]['value'] == 0
    assert bpy.ops.blockblend.make_inputs() == {'FINISHED'}
    outer, inner = 'controller.animation.outer', 'controller.animation.inner'
    doc = {'format_version': '1.19.0', 'animation_controllers': {
        outer: dict(initial_state='default', states={
            'default': dict(animations=[{'perform': 'v.mix'}], variables={
                'mix': {'input': 'v.speed', 'remap_curve': {'0': 0, '1': 1}}},
                transitions=[{'off': 'q.go && v.happened'}]),
            'off': dict(transitions=[{'default': '!q.go'}])}),
        inner: dict(initial_state='default', states={'default': dict(
            animations=['move'], on_entry=['v.n = v.n + 1;'], on_exit=['v.ready = 0;'],
            sound_effects=[{'effect': 'beep'}], particle_effects=[dict(
                effect='stars', locator='tip', pre_effect_script='v.radius = 0.1;')])})}}
    parent, child = cn.import_document(arm, doc)
    assert cn.hierarchy(parent) == [parent, child]
    assert parent.nodes['default'].clips[0].controller == child
    assert child.nodes['default'].clips[0].action == action
    assert cn.export_document([parent, child])[0] == doc
    assert cn.entity_references(parent)['particle_effects']['stars'] == 'test:halo'
    s.frame_set(1)
    assert cn.step(parent, s, reset=True).name == 'default'
    assert child.preview == child.initial
    s.frame_set(5)
    assert cn.step(parent, s).name == 'default'
    go.checked = True
    assert cn.step(parent, s).name == 'off'
    assert not child.preview
    go.checked = False
    assert cn.step(parent, s).name == 'default'
    s.frame_set(1)
    bpy.context.view_layer.update()
    before = (arm.data.pose_position, pb.location[:], s.frame_current, len(bpy.data.actions))
    device = Device()
    fx = preview_effects.Effects(arm, s, device)
    player = controller_preview.Playback(parent, s, effects=fx)
    assert player.update(0) == 'default'
    assert player.last['variables']['variable.ready'] == 1
    assert player.last['variables']['variable.n'] == 1
    assert len(device.calls) == 1
    fx._sound({'effect': 'beep'}, age=60)
    assert len(device.calls) == 1 and not fx.warnings, fx.warnings
    assert math.isclose(device.calls[0].volume, .15, abs_tol=1e-5)
    assert device.calls[0].pitch == 1.5
    assert fx.count == 2 and not fx.warnings, fx.status()
    row = fx.overlay.groups['stars'][0]
    assert math.dist(row[0:3], row[3:6]) > .1
    assert math.isclose(center(fx)[2], 1, abs_tol=1e-4), center(fx)
    player.update(.25)
    assert len(device.calls) == 2 and fx.count == 2
    assert math.isclose(center(fx)[2], 1.5, abs_tol=.001), (center(fx), pb.location)
    player.update(.25)
    assert len(device.calls) == 2 and fx.count == 2
    player.update(.5)
    assert fx.count == 4 and len(device.calls) == 2
    go.checked = True
    assert player.update(.51) == 'off'
    assert not child.preview and player.last['variables']['variable.ready'] == 0
    assert device.calls[0].status == aud.STATUS_STOPPED
    assert device.calls[1].status == aud.STATUS_PLAYING
    assert len(player.last['ended']) == 2
    player.update(1.5)
    assert fx.count == 0 and not fx.emitters
    go.checked = False
    player.update(1.6)
    assert player.last['variables']['variable.n'] == 2 and len(device.calls) == 3
    assert fx.count == 2
    arm.blockblend_particle_enabled = arm.blockblend_sound_enabled = False
    player.update(1.61)
    assert not fx.session and not fx.overlay and not fx.handles
    arm.blockblend_particle_enabled = arm.blockblend_sound_enabled = True
    player.restore()
    assert all(h.status == aud.STATUS_STOPPED for h in device.calls)
    assert not fx.session and not fx.overlay
    assert (arm.data.pose_position, pb.location[:], s.frame_current, len(bpy.data.actions)) == before
    # Immediate recursion is invalid even when assigned through the Python API.
    slot = child.nodes['default'].clips.add()
    slot.controller = parent
    try:
        cn.hierarchy(parent)
    except ValueError as exc:
        assert '成环' in str(exc)
    else:
        raise AssertionError("nested reference cycle accepted")
    child.nodes['default'].clips.remove(1)
    arm.blockblend_particle_enabled = arm.blockblend_sound_enabled = False
    muted = controller_preview.Playback(parent, s)
    muted.update(0)
    assert not muted.effects.session and not muted.effects.device and not muted.effects.warnings
    muted.restore()
    arm.blockblend_particle_enabled = arm.blockblend_sound_enabled = True
    # Repeatedly creating a playback should not reset or save transient poses.
    project = root/'model.bbmodel'
    asset_io.export(s, arm, 'bbmodel', project)
    raw = json.loads(project.read_text())
    assert json.dumps(str(root.resolve()), ensure_ascii=False)[1:-1] not in project.read_text()
    assert raw['variable_placeholder_buttons'][0]['value'] == .5
    assert len(raw['animation_controllers']) == 2
    assert controllers.from_project(raw['animation_controllers'])[0]['animation_controllers'] == doc['animation_controllers']
    arm.blockblend_write_effect_paths = True
    asset_io.export(s, arm, 'bbmodel', project)
    # The exporter resolves short Windows paths before JSON escaping.
    assert json.dumps(str(root.resolve()/'sounds/ping.wav'), ensure_ascii=False) in project.read_text()
    saved = root/'scene.blend'
    bpy.ops.wm.save_as_mainfile(filepath=str(saved))
    bpy.ops.wm.open_mainfile(filepath=str(saved))
    s = bpy.context.scene
    arm = s.blockblend_active_armature
    parent = next(g for g in cn.trees(arm) if g.identifier == outer)
    assert len(cn.hierarchy(parent)) == 2
    assert cn.export_document(cn.hierarchy(parent))[0] == doc
    assert len(arm.blockblend_effect_files) == 2
    old = cn.hierarchy(parent)[1].nodes['default']
    old.sound_effects[0].effect = 'missing'
    old.particle_effects[0].locator = 'missing'
    player = controller_preview.Playback(parent, s)
    player.update(0)
    assert len(player.effects.warnings) == 2, player.effects.warnings
    player.restore()
    # Load a BB project into an empty file. Its direct UUID references survive.
    bpy.ops.wm.read_factory_settings(use_empty=True)
    s = bpy.context.scene
    arm, _ = jsonimport.import_geometry(s, asset_io.load_model(project))
    assert len(arm.blockblend_effect_files) == 2
    parent = next(g for g in cn.trees(arm) if g.identifier == outer)
    assert len(cn.hierarchy(parent)) == 2
    assert cn.hierarchy(parent)[1].nodes['default'].clips[0].action is not None
    assert not watcher._suspend_depth


try:
    with tempfile.TemporaryDirectory() as tmp:
        run(Path(tmp))
    print('NESTED CONTROLLER + MOLANG + WINTERSKY + AUD ROUNDTRIP OK')
finally:
    blender_addon.unregister()
