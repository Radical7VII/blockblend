"""Local MolangJS preview; expressions remain in the action, poses are transient."""
from __future__ import annotations

import contextlib
import json
import math
from queue import Empty, Queue
from threading import Thread
import shutil
import subprocess
from pathlib import Path

from . import animlib
from .anim_bake import PREVIEW_TRACK_PREFIX

_PREVIEW_DISABLED = "blockblend_molang_preview_disabled"
_CHANNEL_PATHS = {"rotation": "rotation_euler", "position": "location", "scale": "scale"}
_process = None
_responses = None
_tracks = None
_arm_name = ""
_action_id = ""
_generation = 0
_paused = 0
_error = ""


def _active_animation_arm(scene):
    """选择 Molang 预览使用的 armature，与主序列化规则保持一致。"""
    import bpy
    candidates = [o for o in (getattr(scene, "objects", ()) or ())
                  if getattr(o, "type", None) == 'ARMATURE'
                  and o.get("blockblend_bb_bones") is not None
                  and animlib.current_action(o) is not None]
    selected = getattr(scene, "blockblend_active_armature", None)
    if selected in candidates:
        return selected
    active = getattr(bpy.context, "active_object", None)
    if active in candidates:
        return active
    return candidates[0] if candidates else None


@contextlib.contextmanager
def pause():
    global _paused
    _paused += 1
    try:
        yield
    finally:
        _paused -= 1


def status() -> str:
    return _error


def close():
    global _process, _responses, _tracks, _arm_name, _action_id
    if _process is not None:
        _process.terminate()
        try:
            _process.wait(timeout=0.2)
        except subprocess.TimeoutExpired:
            _process.kill()
            _process.wait(timeout=0.2)
        for pipe in (_process.stdin, _process.stdout):
            if pipe is not None:
                pipe.close()
    _process = None
    _responses = None
    _tracks = None
    _arm_name = _action_id = ""


def _read_lines(pipe, responses):
    # Anonymous subprocess pipes are not selectable sockets on Windows.
    for line in pipe:
        responses.put(line)
    responses.put(None)


def _evaluate(request):
    global _process, _responses
    if _process is None or _process.poll() is not None:
        node = shutil.which("node") or next((str(path) for path in (
            Path("/opt/homebrew/bin/node"), Path("/usr/local/bin/node"))
            if path.is_file()), None)
        if node is None:
            raise RuntimeError("本地预览需要 Node.js（Blockbench 插件构建也使用它）")
        _process = subprocess.Popen(
            [node, str(Path(__file__).with_name("molang_worker.cjs"))],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            bufsize=-1)
        _responses = Queue()
        Thread(target=_read_lines, args=(_process.stdout, _responses), daemon=True).start()
    assert _process.stdin is not None and _process.stdout is not None
    _process.stdin.write(json.dumps(request, ensure_ascii=False).encode() + b"\n")
    _process.stdin.flush()
    try:
        line = _responses.get(timeout=0.5)
    except Empty:
        close()
        raise RuntimeError("Molang 求值超时") from None
    if line is None:
        close()
        raise RuntimeError("Molang 求值进程已退出")
    result = json.loads(line)
    if not result.get("ok"):
        raise RuntimeError(result.get("error") or "表达式求值失败")
    return result["values"]


def set_variables(scene, variables):
    if hasattr(scene, "blockblend_molang_variables"):
        scene.blockblend_molang_variables = str(variables)
    else:
        scene["blockblend_molang_variables"] = str(variables)


def _preview_tracks(arm):
    ad = getattr(arm, "animation_data", None)
    return [track for track in getattr(ad, "nla_tracks", ())
            if track.name.startswith(PREVIEW_TRACK_PREFIX)]


def sync_preview_overlay_tracks(arm, overlay_actions):
    """Build locked NLA strips from the imported library's playback selection."""
    ad = getattr(arm, "animation_data", None)
    if ad is None and not overlay_actions:
        return
    if ad is None:
        ad = arm.animation_data_create()
    for track in _preview_tracks(arm):
        ad.nla_tracks.remove(track)
    for aid, action in overlay_actions.items():
        track = ad.nla_tracks.new()
        track.name = f"{PREVIEW_TRACK_PREFIX}:{aid}"
        try:
            strip = track.strips.new(action.name, 1, action)
            if action.slots:
                strip.action_slot = action.slots[0]
            end = max(2, animlib._g(action, "blockblend_frame_end") or 1,
                      action.frame_range[1])
            strip.action_frame_start = 1
            strip.action_frame_end = end
            strip.frame_start = 1
            strip.frame_end = end
            strip.extrapolation = 'HOLD'
            if animlib._g(action, "blockblend_loop") == "loop":
                strip.use_animated_time = True
                strip.use_animated_time_cyclic = True
                strip.strip_time = 1
                strip.keyframe_insert(data_path="strip_time", frame=1)
                strip.strip_time = end
                strip.keyframe_insert(data_path="strip_time", frame=end)
                for curve in strip.fcurves:
                    for key in curve.keyframe_points:
                        key.interpolation = 'LINEAR'
                    if curve.data_path == "strip_time":
                        curve.extrapolation = 'LINEAR'
            try:
                strip.blend_type = 'COMBINE'
            except (TypeError, ValueError):
                strip.blend_type = 'REPLACE'
            track.lock = True
        except Exception:
            ad.nla_tracks.remove(track)
            raise
    if overlay_actions:
        ad.use_nla = True
        ad.action_blend_type = 'COMBINE'
    elif ad.action_blend_type == 'COMBINE':
        ad.action_blend_type = 'REPLACE'


def _preview_actions(arm):
    active = animlib.current_action(arm)
    actions = [active] if active is not None else []
    ad = getattr(arm, "animation_data", None)
    if getattr(ad, "use_nla", False):
        for track in _preview_tracks(arm):
            for strip in track.strips:
                action = strip.action
                if action is not None and action != active and not strip.mute and not track.mute:
                    actions.append(action)
    return actions


@contextlib.contextmanager
def authored_pose(scene, arm):
    """Evaluate authored actions in POSE, with the imported preview layers muted."""
    preview_tracks = _preview_tracks(arm)
    tracks = [track for track in preview_tracks if not track.mute]
    solo_tracks = [track for track in preview_tracks if getattr(track, "is_solo", False)]
    data = getattr(arm, "data", None)
    was_rest = getattr(data, "pose_position", None) == 'REST'
    ad = getattr(arm, "animation_data", None)
    saved_channels = []
    if _tracks is not None and _arm_name == getattr(arm, "name", None):
        for name, channels in _tracks[0].items():
            pb = arm.pose.bones.get(name)
            if pb is not None:
                for channel in channels:
                    path = _CHANNEL_PATHS[channel]
                    saved_channels.append((pb, path, getattr(pb, path).copy()))
    if was_rest:
        data.pose_position = 'POSE'
    for track in solo_tracks:
        track.is_solo = False
    if tracks:
        blend = ad.action_blend_type
        ad.action_blend_type = 'REPLACE'
        for track in tracks:
            track.mute = True
    try:
        yield
    finally:
        if was_rest:
            data.pose_position = 'REST'
        if tracks:
            for track in tracks:
                track.mute = False
            ad.action_blend_type = blend
        for track in solo_tracks:
            track.is_solo = True
        if tracks or solo_tracks or was_rest:
            scene.frame_set(scene.frame_current, subframe=scene.frame_subframe)
        for pb, path, value in saved_channels:
            setattr(pb, path, value)


def sync_for_arm(scene, arm, *, auto_enable=True):
    """Enable expression preview on demand and evaluate the current frame."""
    global _tracks
    active = animlib.current_action(arm)
    tracks_changed = False
    for track in _preview_tracks(arm):
        mute = active is not None and any(strip.action == active for strip in track.strips)
        if track.mute != mute:
            track.mute = mute
            tracks_changed = True
    if tracks_changed:
        with pause():
            scene.frame_set(scene.frame_current, subframe=scene.frame_subframe)
    has_expr = any((animlib.kf_sidecar(action) or {}).get("expr")
                   for action in _preview_actions(arm))
    if not has_expr:
        if _arm_name == arm.name and _tracks is not None:
            restore_pose(scene, arm)
            _tracks = None
        return
    if not getattr(scene, "blockblend_molang_preview", False):
        if (not auto_enable or not hasattr(scene, "blockblend_molang_preview")
                or scene.get(_PREVIEW_DISABLED, False)):
            return
        with pause():
            scene.blockblend_molang_preview = True
    refresh(scene, arm)
    apply(scene, arm)


def refresh(scene, arm):
    """Build an exact payload from existing Blender curves and expression sidecars.

    This runs on demand, never once per playback frame. Numeric neighbors and
    sidecar expressions therefore share the same values used in outgoing sync.
    """
    global _tracks, _arm_name, _action_id, _generation, _error
    from .serialize_mc import serialize_mc_scene
    actions = _preview_actions(arm)
    if not actions:
        _tracks = None
        return
    try:
        if _tracks is not None and _arm_name == arm.name:
            restore_pose(scene, arm)
        with pause():
            payload = serialize_mc_scene(scene, anim_dirty=True, arm=arm)
        by_id = {b["id"]: b["name"] for b in payload.get("bones", [])}
        by_action = {a["id"]: a for a in payload.get("animations", [])}
        layers = []
        expr_channels = {}
        for action in actions:
            aid = str(animlib._g(action, "blockblend_id") or "")
            animation = by_action.get(aid)
            if animation is None:
                continue
            channels_by_name = {
                by_id[bid]: channels for bid, channels in animation["bones"].items()
                if bid in by_id
            }
            for name, channels in channels_by_name.items():
                for channel, keys in channels.items():
                    if any("expr" in k for k in keys):
                        if any(k.get("interpolation") not in ("linear", "step") for k in keys):
                            raise ValueError("表达式通道的 Catmull-Rom/Bezier 预览尚未支持")
                        expr_channels.setdefault(name, set()).add(channel)
            layers.append((channels_by_name, animation))
        # Evaluate every contribution to an expression-driven channel. Other
        # channels stay on Blender's native Action and NLA evaluation path.
        layers = [({name: {channel: keys for channel, keys in channels.items()
                           if channel in expr_channels.get(name, ()) and keys}
                    for name, channels in bones.items() if name in expr_channels}, anim)
                  for bones, anim in layers]
        _tracks = (expr_channels, layers)
        _arm_name, _action_id = arm.name, animlib.active_id(arm)
        _generation += 1
        _error = "" if expr_channels else "当前动画尚无 Molang 关键帧"
    except Exception as exc:
        _tracks = None
        _error = str(exc)


def _parameters(scene):
    lines = str(getattr(scene, "blockblend_molang_variables", "") or "")
    result = {}
    for line in lines.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ValueError(f"预览变量缺少 =：{line}")
        key, value = line.split("=", 1)
        result[key.strip().lower()] = value.strip()
    return result


def apply(scene, arm):
    global _error
    if _tracks is None or not _tracks[0]:
        return
    from .jsonimport import (_anim_position_to_bl, _anim_rotation_to_bl,
                             _anim_scale_to_bl)
    from mathutils import Euler, Vector
    _, layers = _tracks
    fps = scene.render.fps / scene.render.fps_base
    life_time = max(0, (scene.frame_current_final - 1) / fps)
    try:
        variables = _parameters(scene)
        values = {}
        for tracks, animation in layers:
            length = float(animation.get("length") or 0)
            loop = animation.get("loop")
            t = life_time
            if length and loop == "loop":
                t = math.fmod(t - .001, length) + .001
            elif length and loop == "hold":
                t = min(t, length)
            layer = _evaluate({"session": animation["id"], "generation": _generation,
                               "time": t, "life_time": life_time,
                               "variables": variables, "bones": tracks})
            for name, channels in layer.items():
                combined = values.setdefault(name, {})
                for channel, value in channels.items():
                    previous = combined.get(channel)
                    if previous is None:
                        combined[channel] = value
                    elif channel == "scale":
                        combined[channel] = [a * b for a, b in zip(previous, value)]
                    else:
                        combined[channel] = [a + b for a, b in zip(previous, value)]
        with pause():
            for name, channels in values.items():
                pb = arm.pose.bones.get(name)
                if pb is None:
                    continue
                parent = pb.bone.parent
                local_rest = (parent.matrix_local.inverted() @ pb.bone.matrix_local
                              if parent else pb.bone.matrix_local)
                rest_rotation = local_rest.to_3x3().normalized()
                if "rotation" in channels:
                    delta = _anim_rotation_to_bl(channels["rotation"])
                    rest_euler = rest_rotation.to_euler('XZY')
                    target = Euler(tuple(rest_euler[i] + delta[i] for i in range(3)), 'XZY')
                    pb.rotation_mode = 'XZY'
                    pb.rotation_euler = (rest_rotation.inverted() @ target.to_matrix()).to_euler('XZY', Euler(delta, 'XZY'))
                if "position" in channels:
                    pb.location = rest_rotation.inverted() @ Vector(_anim_position_to_bl(channels["position"]))
                if "scale" in channels:
                    pb.scale = _anim_scale_to_bl(channels["scale"])
        _error = ""
    except Exception as exc:
        _error = str(exc)


def prepare_action_switch(scene, arm):
    global _tracks
    if _tracks is not None and _arm_name == arm.name:
        restore_pose(scene, arm)
        _tracks = None


def restore_pose(scene, arm):
    """Remove transient pose channels even when the Action has no fcurves."""
    if arm is None or _tracks is None:
        return
    from .serialize_mc import _anim_fcurves
    action = animlib.current_action(arm)
    curves = list(_anim_fcurves(action, arm)) if action else []
    with pause():
        for name, channels in _tracks[0].items():
            pb = arm.pose.bones.get(name)
            if pb is None:
                continue
            for channel in channels:
                path = _CHANNEL_PATHS[channel]
                values = [1.0 if channel == "scale" else 0.0] * 3
                data_path = f'pose.bones["{name}"].{path}'
                for fc in curves:
                    if fc.data_path == data_path and fc.array_index < 3:
                        values[fc.array_index] = fc.evaluate(scene.frame_current_final)
                if channel == "rotation":
                    pb.rotation_mode = 'XZY'
                setattr(pb, path, values)


def on_frame(scene):
    if _paused or not getattr(scene, "blockblend_molang_preview", False):
        return
    from . import watcher
    if watcher._suspend_depth:
        return
    import bpy
    arm = scene.objects.get(_arm_name) if _arm_name else None
    if arm is None or animlib.active_id(arm) != _action_id:
        if arm is not None:
            restore_pose(scene, arm)
        arm = _active_animation_arm(scene)
        if arm is None:
            return
        sync_for_arm(scene, arm, auto_enable=False)
        return
    apply(scene, arm)


def _on_load(_dummy):
    import bpy
    close()
    if on_frame not in bpy.app.handlers.frame_change_post:
        bpy.app.handlers.frame_change_post.append(on_frame)


def register():
    import bpy
    bpy.types.Scene.blockblend_molang_preview = bpy.props.BoolProperty(
        name="本地预览 Molang", default=False, update=_toggle)
    bpy.types.Scene.blockblend_molang_variables = bpy.props.StringProperty(
        name="预览变量", description="每行一个 query.foo = 数值或表达式", default="")
    for callback in list(bpy.app.handlers.frame_change_post):
        if getattr(callback, "__name__", "") == "on_frame" and getattr(callback, "__module__", "").endswith("molang_preview"):
            bpy.app.handlers.frame_change_post.remove(callback)
    bpy.app.handlers.frame_change_post.append(on_frame)
    for callback in list(bpy.app.handlers.load_post):
        if getattr(callback, "__name__", "") == "_on_load" and getattr(callback, "__module__", "").endswith("molang_preview"):
            bpy.app.handlers.load_post.remove(callback)
    bpy.app.handlers.persistent(_on_load)
    bpy.app.handlers.load_post.append(_on_load)


def _toggle(self, context):
    if _paused:
        return
    self[_PREVIEW_DISABLED] = not self.blockblend_molang_preview
    if self.blockblend_molang_preview:
        arm = _active_animation_arm(self)
        if arm:
            refresh(self, arm)
            apply(self, arm)
    else:
        arm = self.objects.get(_arm_name) if _arm_name else None
        restore_pose(self, arm)
        close()
        # Re-evaluate the action so the transient preview pose disappears.
        self.frame_set(self.frame_current, subframe=self.frame_subframe)


def unregister():
    import bpy
    close()
    if on_frame in bpy.app.handlers.frame_change_post:
        bpy.app.handlers.frame_change_post.remove(on_frame)
    if _on_load in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_on_load)
    if hasattr(bpy.types.Scene, "blockblend_molang_preview"):
        del bpy.types.Scene.blockblend_molang_preview
    if hasattr(bpy.types.Scene, "blockblend_molang_variables"):
        del bpy.types.Scene.blockblend_molang_variables
