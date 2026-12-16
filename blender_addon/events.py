"""Blockbench events over a dedicated long poll, with main-thread dispatch."""
import http.client
import json
import math
import queue
import socket
import threading

_TIMEOUT_MS = 15000
_INTERVAL = 1 / 25
_STREAM_GAP = "事件流缺少模型版本，请重新拉取当前工程"
_subscription = None


class _Subscription:
    def __init__(self, port, scene_key, checkpoint=None):
        self.port = port
        self.scene_key = scene_key
        self.checkpoint = checkpoint
        self.queue = queue.Queue()
        self.stopped = threading.Event()
        self.lock = threading.Lock()
        self.socket = None
        self.pending = {}
        self.changes = []
        self.timer = lambda: _consume(self)

    def get(self, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=2)
        try:
            conn.connect()
            with self.lock:
                if self.stopped.is_set():
                    raise OSError("event subscription stopped")
                self.socket = conn.sock
                self.socket.settimeout(18 if path.startswith("/events") else 2)
            conn.request("GET", path)
            with conn.getresponse() as response:
                if response.status != 200:
                    raise OSError(f"{path} HTTP {response.status}")
                return json.load(response)
        finally:
            with self.lock:
                self.socket = None
            conn.close()

    def close(self):
        self.stopped.set()
        self.pending.clear()
        self.changes.clear()
        with self.lock:
            if self.socket is not None:
                try:
                    self.socket.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                self.socket.close()
            while True:
                try:
                    self.queue.get_nowait()
                except queue.Empty:
                    break

    def publish(self, events):
        with self.lock:
            if not self.stopped.is_set():
                self.queue.put(events)


def _read_events(subscription):
    since = None
    session = None
    check_state = True
    checkpoint = subscription.checkpoint
    delay = 0.25
    while not subscription.stopped.is_set():
        try:
            if since is None or check_state:
                state = subscription.get("/state")
                if since is None or session != state["session_id"]:
                    since = int(state["event_seq"])
                    session = state["session_id"]
                    if checkpoint and checkpoint[0] == session and checkpoint[1] <= since:
                        since = checkpoint[1]
                        state = {**state, "replaying": True}
                    checkpoint = None
                    subscription.publish([{"type": "state", "payload": state}])
                check_state = False
            result = subscription.get(f"/events?since={since}&timeout={_TIMEOUT_MS}")
            events = result["events"]
            seq = int(result["seq"])
            if (result.get("history_lost") or result.get("session_id", session) != session
                    or seq < since or (seq > since and (not events or events[0]["seq"] != since + 1))):
                subscription.publish([{"type": "stream_gap", "payload": {
                    "project_id": subscription.scene_key[1],
                }}])
                since = None
            else:
                since = seq
                if events:
                    subscription.publish(events)
            delay = 0.25
        except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
            check_state = True
            subscription.stopped.wait(delay)
            delay = min(delay * 2, 10)


def start(port, scene_key, checkpoint=None):
    """Called on Blender's main thread. Keep the timer callback for unregister."""
    import bpy
    global _subscription
    if (checkpoint is None and _subscription
            and (_subscription.port, _subscription.scene_key) == (port, scene_key)):
        return
    stop()
    subscription = _Subscription(port, scene_key, checkpoint)
    bpy.app.timers.register(subscription.timer, first_interval=_INTERVAL)
    _subscription = subscription
    threading.Thread(target=_read_events, args=(subscription,), daemon=True).start()


def stop():
    import bpy
    global _subscription
    subscription = _subscription
    if subscription is None:
        return
    _subscription = None
    subscription.close()
    try:
        bpy.app.timers.unregister(subscription.timer)
    except (ValueError, RuntimeError):
        pass


def _consume(subscription):
    import bpy
    from . import watcher
    if subscription.stopped.is_set():
        return None
    scene = bpy.context.scene
    if (scene is None or not getattr(scene, "blockblend_enabled", False)
            or watcher.live_scene_key(scene) != subscription.scene_key):
        return _INTERVAL
    # Coalesce interaction state. Every model/texture delta is ordered and retained.
    latest = subscription.pending
    while True:
        try:
            batch = subscription.queue.get_nowait()
        except queue.Empty:
            break
        for event in batch:
            payload = event["payload"]
            if payload.get("project_id") != subscription.scene_key[1]:
                continue
            if event["type"] == "state":
                for kind in ("mode_changed", "anim_state_changed", "timeline_changed",
                             "selection_changed", "camera_changed"):
                    latest.pop(kind, None)
                latest["stream_state"] = payload
                for kind in ("mode_changed", "anim_state_changed"):
                    latest[kind] = payload
                latest["timeline_changed"] = {"time": payload["timeline_time"]}
                latest["selection_changed"] = payload["selection"]
            else:
                kind = event["type"]
                if kind in ("model_changed", "texture_changed"):
                    subscription.changes.append((kind, payload))
                    continue
                latest[kind] = payload
                if kind == "mode_changed" and "timeline_time" in payload:
                    latest["timeline_changed"] = {"time": payload["timeline_time"]}
    if watcher._suspend_depth or watcher._active_modal_edit():
        return _INTERVAL
    if subscription.changes:
        latest["changes"], subscription.changes = subscription.changes, []
    if latest:
        subscription.pending = {}
        try:
            dispatch(scene, latest)
        except Exception as exc:
            scene.blockblend_last_error = f"实时交互应用失败: {exc}"
            if latest.get("changes"):
                scene.blockblend_conflict_code = "revision_stale"
                scene.blockblend_conflict_detail = _STREAM_GAP
            print(f"[blockblend] {scene.blockblend_last_error}")
    watcher._follow_camera(scene)
    return _INTERVAL


def dispatch(scene, events):
    """Apply the latest event for each domain without advancing outgoing state twice."""
    import bpy
    from . import animlib, molang_preview, watcher
    from .coord import effective_fps

    arm = watcher._active_managed_arm(scene)
    if arm is None:
        return
    watcher.suspend()
    try:
        apply_changes(scene, arm, events, bpy.data)
        camera = events.get("camera_changed")
        if camera and getattr(scene, "blockblend_sync_camera", False):
            watcher.apply_live_camera(scene, arm, camera["camera"])
        mode = events.get("mode_changed")
        if mode:
            context = bpy.context
            current = context.mode
            desired = mode["mode"]
            if current == "OBJECT" or current == "POSE" or current.startswith("EDIT_"):
                if desired == "animate" and (current != "POSE" or context.active_object != arm):
                    if current != "OBJECT":
                        bpy.ops.object.mode_set(mode='OBJECT')
                    context.view_layer.objects.active = arm
                    arm.select_set(True)
                    bpy.ops.object.mode_set(mode='POSE')
                elif desired == "edit" and current == "POSE" and context.active_object == arm:
                    bpy.ops.object.mode_set(mode='OBJECT')
                if desired == "edit" or context.active_object == arm:
                    arm.data.pose_position = 'POSE' if desired == "animate" else 'REST'

        animation = events.get("anim_state_changed") or mode
        if animation:
            aid = animation.get("active_animation_id")
            if aid and aid != animlib.active_id(arm) and animlib.entry_for_id(arm, aid):
                animlib.activate(scene, arm, aid)
            active = animlib.active_id(arm)
            playing = set(animation.get("playing_animation_ids", [])) - {active}
            overlays = {
                entry["id"]: action for entry, action in animlib.action_entries(bpy.data, arm)
                if entry["id"] in playing and action is not None
            }
            tracks = molang_preview._preview_tracks(arm)
            expected = {f"{molang_preview.PREVIEW_TRACK_PREFIX}:{aid}": action
                        for aid, action in overlays.items()}
            current = {track.name: track.strips[0].action for track in tracks if track.strips}
            if current != expected:
                molang_preview.sync_preview_overlay_tracks(arm, overlays)
            if "molang_variables" in animation:
                molang_preview.set_variables(scene, animation["molang_variables"], arm)

        timeline = events.get("timeline_changed")
        seconds = timeline["time"] if timeline else (mode or {}).get("timeline_time")
        if seconds is not None:
            watcher._timeline_echo_until = watcher.time.monotonic() + 0.25
            frame = 1 + float(seconds) * effective_fps(scene)
            whole = math.floor(frame)
            with molang_preview.pause():
                scene.frame_set(whole, subframe=frame - whole)
        if mode or animation or timeline:
            molang_preview.sync_for_arm(scene, arm)

        selection = events.get("selection_changed")
        if selection is not None and watcher._live_preference("blockblend_sync_selection"):
            watcher.apply_live_selection(scene, arm, selection)
    finally:
        try:
            watcher.note_live_event_applied(scene, arm, events)
        finally:
            watcher.resume()


def apply_changes(scene, arm, events, bpy_data):
    from . import live_apply, watcher

    changes = events.get("changes", ())
    for kind in ("texture_changed", "model_changed"):
        if kind in events:
            changes = [*changes, (kind, events[kind])]
    if not getattr(scene, "blockblend_bb_auto_sync", True):
        if any(kind == "model_changed" for kind, _ in changes):
            scene.blockblend_conflict_detail = _STREAM_GAP
        return
    state = events.get("stream_state")
    revision = watcher._scene_int(scene, "blockblend_last_revision")
    session = watcher._scene_str(scene, "blockblend_session_id")
    if ("stream_gap" in events or
            (state and not state.get("replaying") and session and revision >= 0
             and (state.get("session_id", session) != session
                  or state.get("revision", revision) > revision))):
        scene.blockblend_conflict_code = "revision_stale"
        scene.blockblend_conflict_detail = _STREAM_GAP
        scene.blockblend_last_error = scene.blockblend_conflict_detail
        print(f"[blockblend] {scene.blockblend_last_error}")
        return
    if getattr(scene, "blockblend_conflict_detail", "") == _STREAM_GAP:
        scene.blockblend_conflict_code = "revision_stale"
        scene.blockblend_last_error = _STREAM_GAP
        return
    for kind, message in changes:
        if not live_apply.project_matches(scene, message):
            continue
        if message.get("revision", revision + 1) <= revision:
            continue
        if kind == "texture_changed":
            textures = message["textures"]
            images = getattr(bpy_data, "images", None)
            # A resize or newly assigned image can supply the UV size for older
            # meshes without stored dimensions. Rebase only in those cases.
            rebase = watcher._sending or getattr(scene, "blockblend_conflict_code", "") == "revision_stale"
            if images is not None and not rebase:
                for texture in textures:
                    image = images.get(texture["name"])
                    if image is None or tuple(image.size) != (texture.get("width"), texture.get("height")):
                        rebase = True
                        break
            before = watcher._serialize(scene) if rebase else None
            live_apply.apply_textures_inplace(bpy_data, textures)
            if rebase:
                watcher.note_model_applied(scene, before)
        else:
            before = watcher._serialize(scene)
            if not live_apply.apply_incremental_inplace(scene, bpy_data, arm, message["payload"]):
                continue
            watcher.note_model_applied(scene, before)
        next_revision = message.get("revision", revision)
        if next_revision >= revision:
            if getattr(scene, "blockblend_conflict_code", "") == "revision_stale":
                scene.blockblend_last_error = ""
            watcher.bind_project_from_payload(scene, message)
            revision = next_revision
