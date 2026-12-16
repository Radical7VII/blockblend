"""Long polling performs IO only; Blender dispatch and its baselines stay on main."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from blender_addon import animlib, events, molang_preview
from conftest import isolated_addon_import


def test_event_worker_and_main_thread_dispatch(monkeypatch):
    scene = mock.MagicMock()
    scene.as_pointer.return_value = 17
    scene.blockblend_target_project_id = "p"
    scene.render.fps = 24
    scene.render.fps_base = 1
    scene.frame_start, scene.frame_end = 1, 250
    scene.frame_current_final = 1.0
    arm = mock.MagicMock()
    arm.type = "ARMATURE"
    arm.get.return_value = {"arm": {"id": "b"}}
    scene.objects = [arm]
    scene.blockblend_active_armature = arm
    scene.blockblend_enabled = True
    action = object()
    overlay = object()
    active = {"id": "idle"}
    context = mock.MagicMock(scene=scene, mode="OBJECT", active_object=arm)
    bpy = mock.MagicMock(context=context)
    with isolated_addon_import(bpy, "blender_addon.watcher") as modules:
        _exercise_dispatch(monkeypatch, modules["watcher"], bpy, scene, arm, active, action, overlay)


def _exercise_dispatch(monkeypatch, watcher, bpy, scene, arm, active, action, overlay):
    context = bpy.context
    for name in ("_last_mode", "_last_preview_binding", "_last_active_action_binding",
                 "_last_length_sig", "_last_frame_range", "_last_kf_sig",
                 "_last_timeline_sent", "_last_selection_sent", "_pose_baseline",
                 "_last_pose_fp", "_timeline_echo_until"):
        monkeypatch.setattr(watcher, name, None)
    monkeypatch.setattr(watcher, "_suspend_depth", 0)
    selection = {"bones": [], "cubes": [], "meshes": []}

    def main_only():
        assert threading.current_thread() is threading.main_thread()
        assert watcher._suspend_depth == 1

    def mode_set(*, mode):
        main_only()
        context.mode = mode

    def activate(s, a, aid):
        main_only()
        assert (s, a, aid) == (scene, arm, "walk")
        active["id"] = aid

    def frame_set(whole, *, subframe=0):
        main_only()
        scene.frame_current_final = whole + subframe
        watcher._on_frame_change(scene)

    def select(_scene, _arm, payload):
        main_only()
        selection.update({kind: payload[kind] for kind in selection})

    bpy.ops.object.mode_set.side_effect = mode_set
    scene.frame_set.side_effect = frame_set
    monkeypatch.setattr(animlib, "active_id", lambda a: active["id"])
    monkeypatch.setattr(animlib, "activate", activate)
    monkeypatch.setattr(animlib, "current_action", lambda a: action)
    monkeypatch.setattr(animlib, "entry_for_id", lambda a, aid: {"id": aid})
    monkeypatch.setattr(animlib, "action_entries", lambda d, a: [({"id": "over"}, overlay)])
    monkeypatch.setattr(molang_preview, "_preview_tracks", lambda a: [])
    overlays = mock.Mock(side_effect=lambda *a: main_only())
    variables = mock.Mock(side_effect=lambda *a: main_only())
    refresh = mock.Mock(side_effect=lambda *a: main_only())
    monkeypatch.setattr(molang_preview, "sync_preview_overlay_tracks", overlays)
    monkeypatch.setattr(molang_preview, "set_variables", variables)
    monkeypatch.setattr(molang_preview, "sync_for_arm", refresh)
    monkeypatch.setattr(watcher, "_pose_sample", lambda scene: (None, None))
    monkeypatch.setattr(watcher, "_live_preference", lambda name: True)
    monkeypatch.setattr(watcher, "_active_modal_edit", lambda: False)
    monkeypatch.setattr(watcher, "apply_live_selection", select)
    monkeypatch.setattr(watcher, "_live_selection",
                        lambda scene, arm: (watcher.live_scene_key(scene), tuple(map(tuple, selection.values()))))
    outgoing = mock.Mock()
    monkeypatch.setattr(watcher, "_queue_live_control", outgoing)

    went_idle = threading.Event()
    disconnected = threading.Event()
    state = {"project_id": "unrelated-tab", "session_id": "s", "event_seq": 0}
    batch = [
        ("mode_changed", {"mode": "animate", "timeline_time": 0.25}),
        ("anim_state_changed", {"active_animation_id": "walk",
                               "playing_animation_ids": ["walk", "over"], "molang_variables": "v.x = 1"}),
        ("timeline_changed", {"time": 0.3125, "playing": True}),
        ("selection_changed", {"bones": ["b"], "cubes": ["c"], "meshes": ["m"]}),
    ]

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/state":
                body = state
            elif self.path == "/events?since=0&timeout=15000":
                body = {"seq": len(batch), "events": [
                    {"seq": i, "type": kind, "payload": {**payload, "project_id": "p"}}
                    for i, (kind, payload) in enumerate(batch, 1)
                ]}
            else:
                went_idle.set()
                if self.rfile.read(1) == b"":
                    disconnected.set()
                return
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        events.start(server.server_port, (17, "p"))
        assert went_idle.wait(2)
        assert context.mode == "OBJECT"
        timer = bpy.app.timers.register.call_args.args[0]
        sub = events._subscription
        with mock.patch.object(watcher, "_active_modal_edit", return_value=True):
            assert timer() == events._INTERVAL
        assert context.mode == "OBJECT"
        assert sub.queue.empty()
        assert timer() == events._INTERVAL
        assert context.mode == "POSE"
        assert arm.data.pose_position == "POSE"
        assert active["id"] == "walk"
        overlays.assert_called_once_with(arm, {"over": overlay})
        variables.assert_called_once_with(scene, "v.x = 1", arm)
        refresh.assert_called_once_with(scene, arm)
        scene.frame_set.assert_called_once_with(8, subframe=0.5)
        assert watcher._suspend_depth == 0
        assert watcher._last_mode == "animate"
        assert watcher._last_active_action_binding == (id(arm), "walk")
        assert watcher._last_timeline_sent == ((17, "p"), 0.3125, False)
        assert watcher._last_selection_sent == ((17, "p"), (("b",), ("c",), ("m",)))
        watcher._follow_timeline(scene)
        watcher._follow_selection(scene)
        outgoing.assert_not_called()
        events.stop()
        assert disconnected.wait(1)
        assert timer() is None
        bpy.app.timers.unregister.assert_called_once_with(timer)
    finally:
        events.stop()
        server.shutdown()
        server.server_close()
        thread.join()
