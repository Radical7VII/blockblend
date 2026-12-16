"""Blender runtime test for per-rig animation files, keys, events and conflicts."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parent))
from headless_workspace_assets_rt import fixture, write, blender_addon
from blender_addon import action_ui, animlib, exporter_anim, motion_files, motion_ui, serialize_mc, ui, workspace_ui


def reject(op, expected, **kwargs):
    try:
        op(**kwargs)
    except RuntimeError as exc:
        assert expected in str(exc), exc
    else:
        raise AssertionError(f'Expected rejection: {expected}')


def test(directory):
    scene = bpy.context.scene
    scene.render.fps = 24
    ops = bpy.ops.blockblend
    folder = Path(directory) / 'rp'
    geo, tex, file = fixture(folder)
    doc = json.loads(file.read_bytes())
    walk = doc['animations']['animation.demo.walk']
    walk.update(timeline={'0.5': ['v.a = 1;', 'v.b = 2;']},
                sound_effects={'0.25': {'effect': 'step'}},
                particle_effects={'0.75': {'effect': 'dust'}}, custom_field='preserve')
    walk['bones']['other'] = dict(position={'0.0': [0, 0, 0], '1.0': [1, 0, 0]})
    write(file, doc)
    original = [p.read_bytes() for p in (geo, tex, file)]
    scene.blockblend_directory = str(folder)
    assert ops.scan_models() == ops.open_workspace_model(index=0) == {'FINISHED'}
    arm = scene.blockblend_active_armature
    assert motion_ui.BLOCKBLEND_PT_motion_library.bl_context == 'object'
    (ew, action), (ei, idle) = animlib.action_entries(bpy.data, arm)
    uid, other = ew['id'], ei['id']
    assert motion_ui._row_names([(ew, action), (ei, idle)], motion_files.sources(arm)) == {
        uid: 'walk', other: 'idle'}

    def status(key):
        entry = animlib.entry_for_id(arm, key)
        return motion_files.status(scene, arm, entry, animlib.entry_action(bpy.data, entry))[0]

    assert status(uid) == status(other) == '已保存'
    point = next(iter(serialize_mc._anim_fcurves(action, arm))).keyframe_points[0]
    point.select_control_point = not point.select_control_point
    scene.frame_set(4)
    assert status(uid) == '已保存'
    old = point.co.y
    point.co.y += .25
    assert status(uid) == '有改动'
    point.co.y = old
    assert status(uid) == '已保存'
    scene.frame_end += 5
    assert status(uid) == '有改动' and status(other) == '已保存'
    scene.frame_end -= 5
    assert motion_files.sources(arm)[uid][0] == 'animations/shared.animation.json'
    options = list(motion_files.available(scene, arm))
    assert len(options) == 3
    path, name = next(s for s in options if s[1] == 'animation.other')
    third = motion_files.load(bpy.context, arm, path, name)
    assert motion_files.load(bpy.context, arm, path, name) == third
    assert len(animlib.entries(arm)) == 3
    assert ops.motion_remove(anim_id=third) == {'FINISHED'}
    assert len(animlib.entries(arm)) == 2 and third not in motion_files.sources(arm)
    assert ops.motion_save(anim_id=uid) == {'FINISHED'}
    assert file.read_bytes() == original[-1]
    # Row operators can address an inactive clip. Other dirty edits stay in Blender.
    assert ops.motion_loop(anim_id=other, mode='hold') == {'FINISHED'}
    assert ops.motion_loop(anim_id=uid, mode='loop') == {'FINISHED'}
    assert ops.motion_speed(anim_id=uid, factor=2) == {'FINISHED'}
    assert arm.animation_data.action == action and scene.frame_end == 13
    assert animlib.entry_for_id(arm, uid)['frame_end'] == 13 and action.use_cyclic
    curves = serialize_mc._anim_fcurves(action, arm)
    assert any(fc.keyframe_points[-1].co.x == 13 for fc in curves)
    assert status(uid) == status(other) == '有改动'
    assert ops.motion_save(anim_id=uid) == {'FINISHED'}
    assert status(uid) == '已保存' and status(other) == '有改动'
    raw = file.read_bytes()
    saved = json.loads(raw)['animations']
    for key in ('animation.demo.idle', 'animation.other'):
        assert saved[key] == doc['animations'][key], (saved[key], doc['animations'][key])
    changed = saved['animation.demo.walk']
    assert changed['loop'] is True and changed['animation_length'] == .5, changed
    assert changed['custom_field'] == 'preserve'
    assert changed['timeline'] == {'0.25': ['v.a = 1;', 'v.b = 2;']}
    assert changed['sound_effects']['0.125']['effect'] == 'step'
    assert changed['particle_effects']['0.375']['effect'] == 'dust'
    for bone in ('body', 'other'):
        assert max(map(float, changed['bones'][bone]['position'])) == .5
    assert Path(str(file) + '.blockblend.bak').read_bytes() == original[-1]
    assert [geo.read_bytes(), tex.read_bytes()] == original[:2]
    # Save a whole file and check that re-saving is a no-op.
    assert ops.motion_save(anim_id=uid, whole_file=True) == {'FINISHED'}
    assert status(other) == '已保存'
    assert json.loads(file.read_bytes())['animations']['animation.demo.idle']['loop'] == 'hold_on_last_frame'
    raw = file.read_bytes()
    assert ops.save_workspace_model() == {'FINISHED'} and file.read_bytes() == raw
    assert ops.anim_rename(anim_id=other, new_name='animation.demo.renamed') == {'FINISHED'}
    assert idle.name.endswith('renamed') and arm.animation_data.action == action
    assert ops.motion_clipboard(anim_id=uid) == ops.motion_clipboard(paste=True) == {'FINISHED'}
    dup = animlib.current_action(arm)
    dup_id = dup['blockblend_id']
    assert dup != action and dup_id != uid and dup_id not in motion_files.sources(arm)
    assert ops.motion_save(anim_id=dup_id, filepath=str(file)) == {'FINISHED'}
    assert dup.name in json.loads(file.read_bytes())['animations']
    assert motion_files.sources(arm)[dup_id][1] == dup.name
    assert ops.motion_remove(anim_id=dup_id) == {'FINISHED'}
    assert not animlib.entry_for_id(arm, dup_id) and dup.name in bpy.data.actions
    assert dup_id not in motion_files.sources(arm)
    assert ops.anim_new(name='animation.demo.new', group='demo', seconds=1.5, loop='hold') == {'FINISHED'}
    new = animlib.current_action(arm)
    assert new.frame_end == 37 and scene.frame_end == 37
    nid = new['blockblend_id']
    assert status(nid) == '未选文件'
    path = file.with_name('new.animation.json')
    assert ops.motion_save(anim_id=nid, filepath=str(path)) == {'FINISHED'}
    assert status(nid) == '已保存'
    assert json.loads(path.read_bytes())['animations'][new.name]['animation_length'] == 1.5
    scene.frame_end = 22
    assert ops.motion_properties(anim_id=nid, name=new.name, group='demo',
                                 loop='loop') == {'FINISHED'}
    assert scene.frame_end == 22 and new.use_cyclic
    assert ops.motion_loop(anim_id=other, mode='once') == {'FINISHED'}
    assert ops.motion_save_all() == {'FINISHED'}
    assert json.loads(path.read_bytes())['animations'][new.name]['animation_length'] == .875
    assert json.loads(file.read_bytes())['animations']['animation.demo.idle']['loop'] is False
    assert ops.motion_loop(anim_id=nid, mode='hold') == {'FINISHED'}
    assert ops.motion_save(anim_id=nid) == {'FINISHED'}
    assert ops.motion_loop(anim_id=nid, mode='loop') == {'FINISHED'}
    assert ops.save_workspace_model() == {'FINISHED'}
    new_bytes = path.read_bytes()
    assert json.loads(new_bytes)['animations'][new.name]['loop'] is True
    assert ops.motion_remove(anim_id=nid, delete=True) == {'FINISHED'}
    assert path.read_bytes() == new_bytes and nid not in motion_files.sources(arm)
    assert ops.anim_new(name='animation.demo.new') == {'FINISHED'}
    new = animlib.current_action(arm)
    reject(ops.motion_save, '已有', anim_id=new['blockblend_id'], filepath=str(path))
    assert path.read_bytes() == new_bytes
    reject(ops.motion_save, '不是基岩版动画', anim_id=new['blockblend_id'], filepath=str(geo))
    assert geo.read_bytes() == original[0]
    assert ops.motion_loop(anim_id=uid, mode='once') == {'FINISHED'}
    changed = json.loads(file.read_bytes())
    changed['animations']['animation.demo.walk']['outside'] = True
    write(file, changed)
    reject(ops.motion_save, '已在外部修改', anim_id=uid)
    assert status(uid) == '有改动'
    assert json.loads(file.read_bytes()) == changed
    # A different file imported from the File menu stays a separate writer.
    external = folder.parent / 'outside.animation.json'
    external.write_bytes(new_bytes)
    original_clips = json.loads(new_bytes)['animations']
    job = exporter_anim.AnimationImport(scene, arm, exporter_anim.parse_file(external))
    while not job.done:
        job.step(128)
    motion_files.bind_import(bpy.context, arm, external, job.created, original_clips)
    exid = job.created[0]['blockblend_id']
    assert Path(motion_files.sources(arm)[exid][0]) == external
    assert ops.motion_loop(anim_id=exid, mode='hold') == {'FINISHED'}
    reject(ops.motion_save_all, '已在外部修改')
    assert external.read_bytes() == new_bytes and json.loads(file.read_bytes()) == changed
    assert ops.motion_save(anim_id=exid) == {'FINISHED'}
    assert json.loads(external.read_bytes())['animations']['animation.demo.new']['loop'] == 'hold_on_last_frame'
    assert path.read_bytes() == new_bytes
    assert json.loads(arm[workspace_ui.LINK])['count'] == 2
    # The properties panel and timeline share these native fields. A new clip
    # uses their values directly, and activation restores the per-clip range.
    scene.frame_start, scene.frame_end = 11, 35
    assert ops.anim_new(name='animation.shift', loop='hold') == {'FINISHED'}
    shift = animlib.current_action(arm)
    shift_id = shift['blockblend_id']
    assert scene.frame_start == 11 and scene.frame_end == 35
    assert not shift.use_frame_range
    pb = arm.pose.bones['body']
    for f in (11, 23, 35):
        pb.location.x = (f-11)/48
        pb.keyframe_insert(data_path='location', frame=f)
    assert ops.anim_event(kind='timeline', seconds=.5, script='v.b = 1;') == {'FINISHED'}
    assert ops.molang_jump(time=.5) == {'FINISHED'} and scene.frame_current == 23
    shifted = file.with_name('shift.animation.json')
    assert ops.motion_save(anim_id=shift_id, filepath=str(shifted)) == {'FINISHED'}
    clip = json.loads(shifted.read_bytes())['animations'][shift.name]
    assert clip['animation_length'] == 1 and min(map(float, clip['bones']['body']['position'])) == 0, clip
    assert max(map(float, clip['bones']['body']['position'])) == 1
    area = next(a for a in bpy.context.screen.areas if a.type == 'DOPESHEET_EDITOR')
    area.spaces.active.ui_mode = 'ACTION'
    scene.tool_settings.use_snap_anim = True
    curves = list(serialize_mc._anim_fcurves(shift, arm))
    curves[0].keyframe_points[1].select_control_point = False
    assert ops.motion_speed(anim_id=shift_id, factor=2) == {'FINISHED'}
    assert scene.tool_settings.use_snap_anim and not curves[0].keyframe_points[1].select_control_point
    assert all([k.co.x for k in fc.keyframe_points] == [11, 17, 23] for fc in curves)
    assert (scene.frame_start, scene.frame_end) == (11, 23)
    assert ops.motion_save(anim_id=shift_id) == {'FINISHED'}
    clip = json.loads(shifted.read_bytes())['animations'][shift.name]
    assert clip['animation_length'] == .5 and clip['timeline'] == {'0.25': 'v.b = 1;'}, clip
    scene.frame_start, scene.frame_end = 0, 24
    scene.frame_set(8, subframe=.25)
    assert ops.anim_use(anim_id=uid) == {'FINISHED'}
    assert (scene.frame_start, scene.frame_end) == (1, 13)
    assert ops.anim_use(anim_id=shift_id) == {'FINISHED'}
    assert (scene.frame_start, scene.frame_end) == (0, 24)
    assert scene.frame_current == 8 and scene.frame_subframe == .25
    assert ops.motion_save(anim_id=shift_id) == {'FINISHED'}
    clip = json.loads(shifted.read_bytes())['animations'][shift.name]
    assert clip['animation_length'] == 1 and min(map(float, clip['bones']['body']['position'])) > .45, clip
    # CTRL+S persists native work, but never commits changes to linked JSON.
    original_json = shifted.read_bytes()
    assert status(shift_id) == '已保存'
    scene.frame_end = 36
    scene.frame_set(13)
    project = folder.parent / 'local.blend'
    assert bpy.ops.wm.save_as_mainfile(filepath=str(project)) == {'FINISHED'}
    assert bpy.ops.wm.open_mainfile(filepath=str(project)) == {'FINISHED'}
    scene = bpy.context.scene
    arm = scene.blockblend_active_armature
    assert (scene.frame_start, scene.frame_end, scene.frame_current) == (0, 36, 13)
    assert status(shift_id) == '有改动' and status(other) == '已保存'
    assert shifted.read_bytes() == original_json
    assert ops.motion_save(anim_id=shift_id) == {'FINISHED'}
    assert json.loads(shifted.read_bytes())['animations']['animation.shift']['animation_length'] == 1.5
    assert status(shift_id) == '已保存'

    # Read the seven-decimal time written by earlier versions and edit one
    # native frame without quantizing any actual subframe or touching siblings.
    offgrid = folder / 'animations' / 'short.animation.json'
    turn = {t: [v, 0, 0] for t, v in [('0.0', 0), ('0.12', 10), ('0.2083333', 20), ('0.28', 8), ('0.45', 0)]}
    write(offgrid, dict(animations={'animation.short': dict(
        animation_length=.45, bones={'body': dict(rotation=turn)})}))
    original_json = offgrid.read_bytes()
    short = motion_files.load(bpy.context, arm, 'animations/short.animation.json', 'animation.short')
    assert ops.anim_use(anim_id=short) == {'FINISHED'}
    assert (scene.frame_start, scene.frame_end) == (1, 12)
    assert ops.motion_save(anim_id=short) == {'FINISHED'}
    assert status(short) == '已保存' and offgrid.read_bytes() == original_json
    fc = next(iter(serialize_mc._anim_fcurves(animlib.current_action(arm), arm)))
    pts = fc.keyframe_points
    assert pts[2].co.x == 6 and [round(p.co.x, 3) for p in pts] == [1, 3.88, 6, 7.72, 11.8]
    pts[2].co.y += .1
    fc.update()
    assert status(short) == '有改动' and ops.motion_save(anim_id=short) == {'FINISHED'}
    clip = json.loads(offgrid.read_bytes())['animations']['animation.short']
    assert clip['animation_length'] == round(11/24, 8)
    assert set(clip['bones']['body']['rotation']) == set(turn)
    # A non-keyed cut must sample the boundary without changing the source
    # curves. Restoring the range restores all source keyframes on export.
    scene.frame_start, scene.frame_end = 3, 8
    assert ops.motion_save(anim_id=short) == {'FINISHED'}
    trimmed = json.loads(offgrid.read_bytes())['animations']['animation.short']
    times = list(map(float, trimmed['bones']['body']['rotation']))
    assert min(times) == 0 and max(times) == trimmed['animation_length'] == round(5/24, 8)
    assert len(pts) == 5 and pts[-1].co.x > 11
    scene.frame_start, scene.frame_end = 1, 12
    assert ops.motion_save(anim_id=short) == {'FINISHED'}
    assert json.loads(offgrid.read_bytes())['animations']['animation.short'] == clip

    # Redesigned Object Properties UIList, group folding, inline rename, duration, overlay & pose_markers.
    assert motion_ui.BLOCKBLEND_PT_motion_library.bl_order > ui.BLOCKBLEND_PT_object_cube.bl_order
    assert not hasattr(bpy.types.Scene, 'blockblend_anim_list_index')
    motion_ui.sync_motion_rows(arm)
    assert any(r.row_type == 'GROUP' and r.file_path == 'animations/shared.animation.json'
               for r in arm.blockblend_motion_rows)
    assert ops.motion_toggle_group(file_path='animations/shared.animation.json') == {'FINISHED'}
    assert 'animations/shared.animation.json' in motion_ui._collapsed_files(arm)
    assert ops.motion_toggle_group(file_path='animations/shared.animation.json') == {'FINISHED'}
    assert 'animations/shared.animation.json' not in motion_ui._collapsed_files(arm)

    # Inline rename preserves stripped prefix.
    action = animlib.entry_action(bpy.data, animlib.entry_for_id(arm, uid))
    walk_row = next(r for r in arm.blockblend_motion_rows if r.row_type == 'CLIP' and r.anim_id == uid)
    assert walk_row.name == 'walk' and walk_row.prefix == 'animation.demo'
    walk_row.name = 'sprint'
    assert action.name == 'animation.demo.sprint'
    walk_row.name = 'walk'
    assert action.name == 'animation.demo.walk'

    # Duration property & fit-to-keyframes.
    assert ops.anim_use(anim_id=uid) == {'FINISHED'}
    scene.blockblend_anim_duration = 1.0
    assert scene.frame_end == 25 and abs(scene.blockblend_anim_duration - 1.0) < 1e-6
    assert ops.motion_fit_length() == {'FINISHED'}
    assert scene.frame_end == 13

    # Overlay NLA track toggle.
    assert ops.motion_overlay(anim_id=other) == {'FINISHED'}
    assert any(t.name == f'__blockblend_preview__:{other}' for t in arm.animation_data.nla_tracks)
    assert ops.motion_overlay(anim_id=other) == {'FINISHED'}
    assert not any(t.name == f'__blockblend_preview__:{other}' for t in arm.animation_data.nla_tracks)

    # Extended animation properties dialog fields (Molang + override_previous).
    assert ops.motion_properties(
        anim_id=uid, name=action.name, group=action.blockblend_export_group,
        loop=animlib.entry_for_id(arm, uid)['loop'],
        override_previous=True, anim_time_update='q.anim_time * 2',
    ) == {'FINISHED'}
    assert animlib.entry_for_id(arm, uid)['anim_time_update'] == 'q.anim_time * 2'
    assert json.loads(action['blockblend_metadata'])['fields']['override_previous_animation'] is True
    # Partial call preserves untouched Molang fields.
    assert ops.motion_properties(
        anim_id=uid, name=action.name, group=action.blockblend_export_group,
        loop=animlib.entry_for_id(arm, uid)['loop'],
    ) == {'FINISHED'}
    assert animlib.entry_for_id(arm, uid)['anim_time_update'] == 'q.anim_time * 2'

    # Pose markers <-> Bedrock events sync (including sub-frame preservation and clean status).
    assert ops.anim_use(anim_id=short) == {'FINISHED'}
    short_action = animlib.current_action(arm)
    assert ops.anim_event(kind='sound_effects', seconds=0.125, effect='step') == {'FINISHED'}
    assert ops.anim_event(kind='particle_effects', seconds=0.25, effect='dust') == {'FINISHED'}
    assert ops.motion_save(anim_id=short) == {'FINISHED'}
    assert status(short) == '已保存'
    assert not action_ui.reconcile_event_markers(scene, arm, short_action)
    assert status(short) == '已保存'
    assert len(short_action.pose_markers) == 2
    sound_marker = next(m for m in short_action.pose_markers if m.name.startswith('[音] '))
    assert sound_marker.frame == 4  # 0.125s at 24fps from frame 1
    particle_marker = next(m for m in short_action.pose_markers if m.name.startswith('[粒] '))
    particle_marker.frame = 10  # 0.375s
    assert action_ui.reconcile_event_markers(scene, arm, short_action)
    fields_after_move = json.loads(short_action['blockblend_metadata'])['fields']
    assert '0.125' in fields_after_move['sound_effects']  # untouched sub-frame precision kept!
    assert '0.375' in fields_after_move['particle_effects']
    particle_marker = next(m for m in short_action.pose_markers if m.name.startswith('[粒] '))
    short_action.pose_markers.remove(particle_marker)
    assert action_ui.reconcile_event_markers(scene, arm, short_action)
    assert 'particle_effects' not in json.loads(short_action['blockblend_metadata'])['fields']

    print('MOTION LIBRARY PASS', bpy.app.version_string)


if __name__ == '__main__':
    blender_addon.register()
    try:
        with TemporaryDirectory() as directory:
            test(directory)
    finally:
        blender_addon.unregister()
