"""Regressions using Blender's actual timer contract, not mock return values."""
from unittest import mock
from types import SimpleNamespace
import pytest
from conftest import isolated_addon_import
from blender_addon.coord import payload_fingerprint
from blender_addon.serializer import to_incremental

P = dict(protocol='blockblend', version=3, source='blender', scene_id='test', scale=16,
         bones=[], cubes=[], animations=[])

@pytest.fixture
def watcher():
    bpy = mock.MagicMock()
    bpy.context.scene.blockblend_enabled = True
    bpy.context.window_manager.windows = []
    registered = set()
    def register(callback, **kwargs):
        registered.add(callback)
        return None
    bpy.app.timers.register.side_effect = register
    bpy.app.timers.unregister.side_effect = registered.discard
    with isolated_addon_import(bpy, 'blender_addon.watcher') as modules:
        w = modules['watcher']
        w._debounce_ms = lambda: 80
        w._port = lambda: 32456
        yield w, bpy, registered


def test_timer_handle_and_stop(watcher):
    w, bpy, callbacks = watcher
    w._mark_dirty()
    w._mark_dirty()
    assert w._timer is w._timer_callback
    assert bpy.app.timers.register.call_count == 1
    w.stop()
    assert not callbacks


def test_gate_timer_deduplicated_and_cancel_does_not_send(watcher):
    w, bpy, callbacks = watcher
    with mock.patch.object(w, '_active_modal_edit', return_value=True):
        w._request_sync()
        w._request_sync()
    assert w._gate_timer is w._on_gate_poll
    assert bpy.app.timers.register.call_count == 1
    w._last_acked_fp = payload_fingerprint(P)
    with mock.patch.object(w, '_serialize', return_value=P), mock.patch.object(w, '_start_send') as send:
        w._on_gate_poll()
        w._timer_callback()
        send.assert_not_called()


def test_retry_waits_for_confirm(watcher):
    w, bpy, callbacks = watcher
    with mock.patch.object(w, '_active_modal_edit', return_value=True), mock.patch.object(w, '_serialize') as serialize:
        w._retry_callback()
    serialize.assert_not_called()
    assert w._retry_timer is w._retry_callback


def test_retry_skips_acknowledged_state(watcher):
    w, bpy, callbacks = watcher
    w._last_acked_fp = payload_fingerprint(P)
    with mock.patch.object(w, '_serialize', return_value=P), mock.patch.object(w, '_start_send') as send:
        w._retry_callback()
    send.assert_not_called()


def test_manual_retry_works_when_auto_disabled(watcher):
    w, bpy, callbacks = watcher
    bpy.context.scene.blockblend_enabled = False
    w._retry_manual = True
    with mock.patch.object(w, '_serialize', return_value=P), mock.patch.object(w, '_start_send', return_value=True) as send:
        w._retry_callback()
    assert send.call_args.kwargs['manual'] is True


def test_manual_incremental_ack_uses_full_fingerprint(watcher):
    w, bpy, callbacks = watcher
    p = dict(P, bones=[dict(id='b',name='Bone',parent=None,pivot=[0,0,0],rotation=[0,0,0])])
    _, w._sent_fps = to_incremental(p, None)
    w._sent_fps_scene_id = p['scene_id']
    with mock.patch.object(w, '_serialize', return_value=p), mock.patch.object(w, '_start_send', return_value=True) as send:
        w.sync_now(manual=True)
    assert send.call_args.args[0]['bones'] == []
    assert send.call_args.kwargs['outgoing_fp'] == payload_fingerprint(p)


def test_manual_full_is_queued_while_sending(watcher):
    w, bpy, callbacks = watcher
    w._sending = True
    with mock.patch.object(w, '_serialize', return_value=P) as serialize, mock.patch.object(w, '_start_send', return_value=True) as send:
        w.sync_now(manual=True, full=True)
        serialize.assert_not_called()
        assert w._flush_explicit_sync() > 0
        w._sending = False
        w._flush_explicit_sync()
    assert 'deleted' not in send.call_args.args[0]
    assert send.call_args.kwargs['manual'] is True


def test_undo_invalidates_even_without_dirty(watcher):
    w, bpy, callbacks = watcher
    w._anim_dirty = False
    w._on_undo_post(bpy.context.scene)
    assert w._dirty and w._anim_dirty


def test_metadata_only_animation_change_is_incremental():
    a = dict(id='a',name='Walk',length=1,loop='once',bones={},blend_weight='1')
    _, baseline = to_incremental(dict(P, animations=[a]), None)
    changed = dict(a, blend_weight='0.5')
    inc, _ = to_incremental(dict(P, animations=[changed]), baseline)
    assert inc['animations'] == [changed]


def test_empty_baseline_stays_incremental():
    inc, _ = to_incremental(P, {})
    assert inc['deleted'] == []


def test_manual_full_retry_does_not_collapse_to_echo_or_incremental(watcher):
    w, bpy, callbacks = watcher
    w._retry_manual = True
    w._retry_full = True
    w._last_acked_fp = payload_fingerprint(P)
    _, w._sent_fps = to_incremental(P, None)
    w._sent_fps_scene_id = P['scene_id']
    with mock.patch.object(w, '_serialize', return_value=P), mock.patch.object(w, '_start_send', return_value=True) as send:
        w._retry_callback()
    assert 'deleted' not in send.call_args.args[0]


def test_duration_metadata_poll_uses_confirm_gate(watcher):
    w, bpy, callbacks = watcher
    a = SimpleNamespace(name='Walk', use_frame_range=True, frame_start=1, frame_end=25)
    bpy.data.actions = [a]
    bpy.context.scene.frame_start = 1
    bpy.context.scene.frame_end = 25
    w._on_frame_poll()
    assert not w._dirty
    a.frame_end = 49
    with mock.patch.object(w, '_active_modal_edit', return_value=True):
        w._on_frame_poll()
    assert w._pending_edit and not w._dirty
    assert w._anim_dirty
    w._on_gate_poll()
    assert w._dirty


def test_trailing_edge_debounce_extends_on_continuous_non_modal_edits(watcher):
    """连续非模态变更（如 N 面板数值拖动）必须顺延尾沿，不能按固定周期泄漏中间态。"""
    w, bpy, callbacks = watcher
    now = [100.0]
    with mock.patch.object(w.time, 'monotonic', side_effect=lambda: now[0]), \
            mock.patch.object(w, '_serialize', return_value=P) as ser, \
            mock.patch.object(w, '_start_send', return_value=True) as send:
        w._mark_dirty()
        now[0] = 100.05  # 50ms 后又来一次拖拽事件，顺延 80ms 到 100.13
        w._mark_dirty()
        now[0] = 100.08  # 首个 80ms 到期，但距上次变更仅 30ms -> 不发，返回剩余 50ms
        rem = w._timer_callback()
        assert rem == pytest.approx(0.05)
        ser.assert_not_called()
        send.assert_not_called()
        now[0] = 100.14  # 停手超过 80ms -> 正式发送一次终态
        w._timer_callback()
        ser.assert_called_once()
        send.assert_called_once()


def test_ignored_modal_prefixes_cover_2d_and_selection_ops(watcher):
    w, bpy, _ = watcher
    for op_name in ('VIEW2D_OT_pan', 'VIEW2D_OT_zoom', 'IMAGE_OT_view_pan',
                    'VIEW3D_OT_select_box', 'SCREEN_OT_area_move'):
        win = SimpleNamespace(modal_operators=[SimpleNamespace(bl_idname=op_name)])
        bpy.context.window_manager.windows = [win]
        assert w._active_modal_edit() is False, op_name
    for edit_op in ('TRANSFORM_OT_translate', 'GRAPH_OT_handle_type', 'ACTION_OT_clickselect'):
        win = SimpleNamespace(modal_operators=[SimpleNamespace(bl_idname=edit_op)])
        bpy.context.window_manager.windows = [win]
        assert w._active_modal_edit() is True, edit_op


def test_datablock_mesh_and_last_cube_delete_trigger_sync(watcher):
    """仅发 Mesh 数据块或删除最后一个 cube（仅发 Scene/Collection）都应即时触发同步。"""
    w, bpy, _ = watcher
    class FakeMesh: pass
    class FakeScene: pass
    bpy.types.Mesh = FakeMesh
    bpy.types.Action = type('FakeAction', (), {})
    bpy.types.Armature = type('FakeArmature', (), {})
    bpy.types.Material = type('FakeMaterial', (), {})
    bpy.types.Image = type('FakeImage', (), {})

    cube = SimpleNamespace(name='Cube', type='MESH')
    scene = bpy.context.scene
    scene.objects = [cube]
    scene.frame_start = 1
    scene.frame_end = 25
    # 先建立对象集合与帧范围基线
    w._last_frame_range = (id(scene), 1, 25)
    w._last_obj_set_sig = w._scene_obj_set_sig(scene)

    # 1) 仅发 Mesh 数据块更新
    dg_mesh = SimpleNamespace(updates=[SimpleNamespace(id=FakeMesh())])
    with mock.patch.object(w, '_is_pose_event', return_value=False), \
            mock.patch.object(w, '_request_sync') as req:
        w._on_depsgraph_update(scene, dg_mesh)
    req.assert_called_once()

    # 2) 删除最后一个 cube：depsgraph 只有 Scene，但 scene.objects 变空
    scene.objects = []
    dg_scene = SimpleNamespace(updates=[SimpleNamespace(id=FakeScene())])
    with mock.patch.object(w, '_is_pose_event', return_value=False), \
            mock.patch.object(w, '_request_sync') as req:
        w._on_depsgraph_update(scene, dg_scene)
    req.assert_called_once()


def test_pose_modal_drag_does_not_corrupt_last_kf_sig(watcher):
    """Pose 模式下模态拖拽关键帧时，不得在确认前把中间态写入 _last_kf_sig。"""
    w, bpy, _ = watcher
    scene = bpy.context.scene
    scene.frame_start = 1
    scene.frame_end = 25
    w._last_frame_range = (id(scene), 1, 25)
    w._last_kf_sig = ('confirmed',)
    dg = SimpleNamespace(updates=[])
    with mock.patch.object(w, '_is_pose_event', return_value=True), \
            mock.patch.object(w, '_keyframe_sig', return_value=('mid-drag',)), \
            mock.patch.object(w, '_active_modal_edit', return_value=True):
        w._on_depsgraph_update(scene, dg)
    assert w._last_kf_sig == ('confirmed',)
    assert w._pending_edit is True


def test_vis_poll_respects_modal_gate(watcher):
    w, bpy, _ = watcher
    cube = SimpleNamespace(name='C', type='MESH', blockblend_id='c1',
                           hide_viewport=False, hide_get=lambda: False)
    bpy.context.scene.objects = [cube]
    w._last_vis_sig = (('c1', True),)
    cube.hide_viewport = True
    with mock.patch.object(w, '_active_modal_edit', return_value=True):
        w._on_vis_poll()
    assert w._pending_edit is True
    assert w._dirty is False


def test_409_conflict_stops_retry_and_records_conflict_state(watcher):
    """HTTP 409（project_mismatch / revision_stale）必须停止盲目重试并记录冲突供面板恢复。"""
    w, bpy, _ = watcher
    from blender_addon.client import SyncClient
    scene = bpy.context.scene
    scene.blockblend_target_project_id = 'proj-a'
    scene.blockblend_target_project_name = 'ModelA'
    scene.blockblend_session_id = 'sess-1'
    scene.blockblend_last_revision = 5
    scene.blockblend_conflict_code = ''
    scene.blockblend_conflict_detail = ''
    w._sending = True
    w._active_send_id = 1
    w._apply_epoch = 0

    scheduled = []
    bpy.app.timers.register.side_effect = lambda cb, **kw: scheduled.append(cb) or None
    client = SyncClient('127.0.0.1', 32456)
    with mock.patch.object(SyncClient, 'shared', return_value=client), \
            mock.patch.object(client, 'post_sync_detailed', return_value={
                'ok': False, 'status': 409, 'code': 'project_mismatch',
                'error': 'HTTP 409: project mismatch', 'warnings': [],
                'project_id': 'proj-b', 'project_name': 'ModelB', 'revision': 2,
            }), \
            mock.patch.object(w, '_schedule_retry') as retry:
        w._send(dict(P), 32456, 1, 'fp1', {'b:1': 'h'}, 'test', 0)
        scheduled[0]()
    retry.assert_not_called()
    assert scene.blockblend_status == '工程不匹配'
    assert scene.blockblend_conflict_code == 'project_mismatch'
    assert 'ModelB' in scene.blockblend_conflict_detail
    diag = w.get_sync_diagnostics(scene)
    assert diag['state'] == 'conflict'


def test_timeout_retry_reuses_request_id_and_ack_advances_revision(watcher):
    """同一内容超时重试复用 request_id；成功 ACK 后更新绑定 revision 并触发 post_anim_active。"""
    w, bpy, _ = watcher
    from blender_addon.client import SyncClient
    scene = bpy.context.scene
    scene.blockblend_target_project_id = 'proj-a'
    scene.blockblend_target_project_name = 'ModelA'
    scene.blockblend_session_id = 'sess-1'
    scene.blockblend_last_revision = 5
    scene.blockblend_conflict_code = ''
    scene.blockblend_conflict_detail = ''

    inc_p = dict(P, deleted=[])
    wire1 = w._attach_binding_fields(inc_p, scene, full=False, force_rebind=False, outgoing_fp='fp-same')
    wire2 = w._attach_binding_fields(inc_p, scene, full=False, force_rebind=False, outgoing_fp='fp-same')
    assert wire1['request_id'] == wire2['request_id']
    assert wire1['target_project_id'] == 'proj-a'
    assert wire1['base_revision'] == 5

    wire_force = w._attach_binding_fields(P, scene, full=True, force_rebind=True, outgoing_fp='fp-new')
    assert wire_force['request_id'] != wire1['request_id']
    assert wire_force['force_rebind'] is True
    assert 'base_revision' not in wire_force

    scheduled = []
    bpy.app.timers.register.side_effect = lambda cb, **kw: scheduled.append(cb) or None
    w._sending = True
    w._active_send_id = 2
    w._apply_epoch = 0
    client = SyncClient('127.0.0.1', 32456)
    with mock.patch.object(SyncClient, 'shared', return_value=client), \
            mock.patch.object(client, 'post_sync_detailed', return_value={
                'ok': True, 'status': 200, 'code': '', 'error': '', 'warnings': [],
                'project_id': 'proj-a', 'project_name': 'ModelA',
                'session_id': 'sess-1', 'revision': 6, 'duplicate': False,
            }), \
            mock.patch.object(w, '_send_anim_active') as send_anim:
        w._send(wire1, 32456, 2, 'fp-same', {'b:1': 'h'}, 'test', 0,
                manual=True, post_anim_active='anim-9')
        scheduled[0]()
    assert scene.blockblend_last_revision == 6
    assert w._inflight_request_id is None
    send_anim.assert_called_once_with('anim-9')


def test_native_action_switch_sends_anim_active_and_uilist_note_skips_rebake(watcher):
    """原生 Action Editor 切动画通知 /anim-active 并触发同步；UIList 经 note_action_activated 不误触发重烘焙。"""
    w, bpy, _ = watcher
    from blender_addon import animlib

    class _Act(dict):
        def __init__(self, name, aid):
            super().__init__(blockblend_id=aid)
            self.name = name
            self.use_frame_range = False
            self.frame_start = 1
            self.frame_end = 25
            self.use_cyclic = False

    class _Arm(dict):
        def __init__(self, name, action):
            super().__init__(blockblend_bb_bones={'b': {'id': 'b1'}})
            self.name = name
            self.type = 'ARMATURE'
            self.animation_data = SimpleNamespace(action=action)

    a1 = _Act('Idle', 'a1')
    a2 = _Act('Walk', 'a2')
    arm = _Arm('Rig', a1)
    animlib.store(arm, [
        {'id': 'a1', 'name': 'Idle', 'action': 'Idle', 'loop': 'once', 'origin': 'blender'},
        {'id': 'a2', 'name': 'Walk', 'action': 'Walk', 'loop': 'once', 'origin': 'blender'},
    ])
    bpy.data.actions = [a1, a2]
    bpy.context.scene.objects = [arm]
    bpy.context.scene.frame_start = 1
    bpy.context.scene.frame_end = 25
    bpy.context.scene.blockblend_active_armature = arm
    w._on_frame_poll()
    assert not w._dirty

    # 原生 Action Editor 切换：发 /anim-active 且标脏以兼容 native copy reconcile
    arm.animation_data.action = a2
    with mock.patch.object(w, '_send_anim_active') as send_active:
        w._on_frame_poll()
    send_active.assert_called_once_with('a2')
    assert w._dirty

    # UIList 切换：同步更新帧范围后调用 note_action_activated -> 不误触发重烘焙
    w._dirty = False
    arm.animation_data.action = a1
    bpy.context.scene.frame_end = 40
    w.note_action_activated(bpy.context.scene, arm)
    w._on_frame_poll()
    assert not w._dirty
