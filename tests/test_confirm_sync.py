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
