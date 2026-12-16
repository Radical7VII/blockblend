"""Local MolangJS preview; expressions remain in the action, poses are transient."""
from __future__ import annotations

import contextlib
import json
import math
import re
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
_timeline_effects = None
_timeline_pose = None
_missing = []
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
    global _process, _responses, _tracks, _arm_name, _action_id, _missing
    _stop_playback()
    _missing = []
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
        line = _responses.get(timeout=2 if request.get("program") else 0.5)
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


def set_variables(scene, variables, arm=None):
    if arm is not None and 'blockblend_project_variables' in arm:
        arm['blockblend_project_variables'] = str(variables)
        return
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
    import bpy
    ad = getattr(arm, "animation_data", None)
    if ad is None and not overlay_actions:
        return
    if ad is None:
        ad = arm.animation_data_create()
    for track in _preview_tracks(arm):
        ad.nla_tracks.remove(track)
    scene = getattr(bpy.context, "scene", None)
    origin = int(animlib.time_origin(scene, arm)) if scene is not None else 1
    for aid, action in overlay_actions.items():
        track = ad.nla_tracks.new()
        track.name = f"{PREVIEW_TRACK_PREFIX}:{aid}"
        try:
            stored_start = animlib._g(action, "blockblend_frame_start")
            if stored_start is not None:
                action_start = int(stored_start)
            elif getattr(action, "use_frame_range", False):
                action_start = int(action.frame_start)
            else:
                action_start = 1
            end = max(action_start + 1, animlib._g(action, "blockblend_frame_end") or action_start,
                      action.frame_range[1])
            span = end - action_start
            strip = track.strips.new(action.name, origin, action)
            if action.slots:
                strip.action_slot = action.slots[0]
            strip.action_frame_start = action_start
            strip.action_frame_end = end
            strip.frame_start = origin
            strip.frame_end = origin + span
            strip.extrapolation = 'HOLD'
            if animlib._g(action, "blockblend_loop") == "loop":
                strip.use_animated_time = True
                strip.use_animated_time_cyclic = True
                strip.strip_time = action_start
                strip.keyframe_insert(data_path="strip_time", frame=origin)
                strip.strip_time = end
                strip.keyframe_insert(data_path="strip_time", frame=origin + span)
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


def _uses_runtime(action, arm):
    entry = animlib.entry_for_id(arm, action.get('blockblend_id')) or {}
    meta = json.loads(action.get('blockblend_metadata', '{}'))
    return bool((animlib.kf_sidecar(action) or {}).get('expr') or
                any(entry.get(k) for k in animlib.ANIM_FIELDS) or
                meta.get('fields') or meta.get('bone_fields'))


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
    has_expr = any(_uses_runtime(action, arm) for action in _preview_actions(arm))
    if not has_expr:
        if _arm_name == arm.name and _tracks is not None:
            restore_pose(scene, arm)
            _tracks[1].close()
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


def _needed_channels(arm, actions):
    """Let native curves play directly unless their channel needs the worker."""
    channels = set()
    for action in actions:
        entry = animlib.entry_for_id(arm, action.get('blockblend_id')) or {}
        if any(entry.get(k) for k in animlib.ANIM_FIELDS):
            # A clock/weight can affect every layer contributing to a channel.
            return {a.get('blockblend_id'): None for a in actions}
        expr = (animlib.kf_sidecar(action) or {}).get('expr', {})
        channels.update((name, ch) for name, tracks in expr.items() for ch in tracks)
        meta = json.loads(action.get('blockblend_metadata', '{}'))
        channels.update((name, 'rotation') for name in meta.get('bone_fields', {}))
    return {a.get('blockblend_id'): channels for a in actions}


def refresh(scene, arm):
    """Build an exact payload from existing Blender curves and expression sidecars.

    This runs on demand, never once per playback frame. Numeric neighbors and
    sidecar expressions therefore share the same values used in outgoing sync.
    """
    global _tracks, _arm_name, _action_id, _error, _missing
    from .controller_preview import Session, program, action_graph
    from .preview_ui import sync_inputs
    _missing = []
    from .serialize_mc import serialize_mc_scene
    actions = _preview_actions(arm)
    if not actions:
        if _tracks is not None:
            _tracks[1].close()
        _tracks = None
        return
    try:
        sync_inputs(scene, arm)
        if _tracks is not None:
            if _arm_name == arm.name:
                restore_pose(scene, arm)
            _tracks[1].close()
        with pause():
            payload = serialize_mc_scene(scene, anim_dirty=True, arm=arm,
                                         preview_channels=_needed_channels(arm, actions))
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
            meta = json.loads(action.get('blockblend_metadata', '{}'))
            animation = dict(animation, metadata=meta)
            full = any(animation.get(k) for k in animlib.ANIM_FIELDS)
            for name, channels in channels_by_name.items():
                for channel, keys in channels.items():
                    if (full or any("expr" in k for k in keys) or
                            (channel == 'rotation' and name in meta.get('bone_fields', {}))):
                        expr_channels.setdefault(name, set()).add(channel)
            layers.append((channels_by_name, animation))
        # Evaluate every contribution to an expression-driven channel. Other
        # channels stay on Blender's native Action and NLA evaluation path.
        layers = [({name: {channel: keys for channel, keys in channels.items()
                           if channel in expr_channels.get(name, ()) and keys}
                    for name, channels in bones.items() if name in expr_channels}, anim)
                  for bones, anim in layers]
        animations = {anim['id']: dict(anim, bones=bones) for bones, anim in layers}
        graphs = action_graph(animations)
        _tracks = (expr_channels, Session(program(arm, graphs, animations, 'Action', timeline=True)))
        _arm_name, _action_id = arm.name, animlib.active_id(arm)
        _error = ""
    except Exception as exc:
        _tracks = None
        _error = str(exc)


def variable_text(scene, arm=None):
    if arm is not None and 'blockblend_project_variables' in arm:
        return arm['blockblend_project_variables']
    return str(getattr(scene, "blockblend_molang_variables", "") or "")


def draw_variables(layout, scene, arm, text):
    if arm is not None and 'blockblend_project_variables' in arm:
        layout.prop(arm, '["blockblend_project_variables"]', text=text)
    else:
        layout.prop(scene, "blockblend_molang_variables", text=text)


def _definitions(scene, arm=None):
    lines = variable_text(scene, arm)
    result = {}
    for line in re.split(r'[\r\n]|;\s*(?=(?:q|v|query|variable|context|c)\.[\w.]+\s*=(?!=))', lines, flags=re.I):
        line = line.strip()
        if not line or line.startswith(("#", "//")):
            continue
        if "=" not in line:
            raise ValueError(f"预览变量缺少 =：{line}")
        key, value = line.split("=", 1)
        key = re.sub(r'\s+', '', key).lower()
        if key[:2] in ('q.', 'v.', 'c.', 't.'):
            key = {'q': 'query', 'v': 'variable', 'c': 'context', 't': 'temp'}[key[0]] + key[1:]
        result[key] = value.strip()
    return result


def _parameters(scene, arm=None):
    result = _definitions(scene, arm)
    for item in getattr(arm, 'blockblend_inputs', ()):
        raw = result.get(item.variable, '')
        if raw.lower().startswith(item.kind + '('):
            result[item.variable] = item.number()
    return result


def input_controls(sidecar, extra=()):
    """Suggest controls for unassigned variables, preserving integer selectors."""
    from .controller_preview import _BUILTINS
    uses, assigned = {}, set()
    pattern = re.compile(r'\b(q|v|query|variable|context|c)\.([\w.]+)\b(?!\s*\()')

    def inspect(value, channel=''):
        if not isinstance(value, str):
            return
        code = re.sub(r"'[^']*'|\"[^\"]*\"", '', value.lower())
        for match in pattern.finditer(code):
            prefix, name = match.groups()
            if prefix.startswith('q') and name in _BUILTINS:
                continue
            variable = {'q': 'query', 'c': 'context', 'v': 'variable'}[prefix[0]] + '.' + name
            left, right = code[:match.start()].rstrip(), code[match.end():].lstrip()
            if re.match(r'=(?!=)', right):
                assigned.add(variable)
                continue
            found = re.match(r'(?:==|!=)\s*(\d+)(?![\w.])', right)
            if found:
                kind = int(found[1])
            elif (left.endswith('!') or name.startswith(('is_', 'can_', 'has_')) or
                  (channel == 'scale' and prefix.startswith('v') and not left and not right)):
                kind = 1
            else:
                kind = None
            uses.setdefault(variable, set()).add(kind)

    for tracks in sidecar.get('expr', {}).values():
        for channel, keys in tracks.items():
            for key in keys.values():
                for axis in 'xyz':
                    inspect(key.get(axis), channel)
                for value in key.get('post', []):
                    inspect(value, channel)
    for value in extra:
        inspect(value)
    result = {}
    for variable in sorted(uses.keys() - assigned):
        values = uses[variable]
        name = variable.split('.', 1)[1]
        if None in values:
            result[variable] = f"slider('{name}')"
        elif max(values) <= 1:
            result[variable] = f"toggle('{name}')"
        else:
            result[variable] = f"slider('{name}', 1, 0, {max(values)})"
    return result


def missing_inputs():
    return _missing


def timeline_pose(arm):
    return _timeline_pose is not None and _timeline_pose[0] == arm


def _start_playback(scene, *args):
    global _timeline_effects, _timeline_pose
    from .preview_effects import Effects
    from . import watcher
    from .props import auto_pose_position
    if _paused or watcher._suspend_depth:
        return
    _stop_playback()
    arm = _active_animation_arm(scene)
    if not arm or arm.mode == 'EDIT':
        return
    # Object mode normally shows the rest pose. Space must still play the
    # selected Action, and stop must restore the original authoring view.
    if arm.mode == 'OBJECT' and auto_pose_position():
        _timeline_pose = (arm, arm.data.pose_position)
        arm.data.pose_position = 'POSE'
    if not getattr(scene, 'blockblend_molang_preview', False):
        return
    actions = _preview_actions(arm)
    if not any(_uses_runtime(a, arm) for a in actions):
        return
    refresh(scene, arm)
    if any(any(k in json.loads(a.get('blockblend_metadata', '{}')).get('fields', {})
               for k in ('sound_effects', 'particle_effects')) for a in actions):
        _timeline_effects = Effects(arm, scene)
    apply(scene, arm)


def _stop_playback(*args):
    global _timeline_effects, _timeline_pose
    if _timeline_pose is not None:
        (arm, position), _timeline_pose = _timeline_pose, None
        try:
            if arm.mode == 'OBJECT':
                arm.data.pose_position = position
        except ReferenceError:
            pass
    if _timeline_effects is not None:
        effects, _timeline_effects = _timeline_effects, None
        effects.close()


def apply(scene, arm):
    global _error, _missing
    if _tracks is None:
        return
    from .controller_preview import camera
    channels, session = _tracks
    fps = scene.render.fps / scene.render.fps_base
    life_time = max(0, (scene.frame_current_final - animlib.time_origin(scene, arm)) / fps)
    try:
        variables = _parameters(scene, arm)
        result = session.step(time=life_time, variables=variables, camera=camera(arm))
        _missing = result['missing']
        values = result['values']
        for name, properties in channels.items():
            for channel in properties:
                values.setdefault(name, {}).setdefault(channel, [1 if channel == 'scale' else 0]*3)
        apply_values(arm, values, result['global'])
        _error = ""
        if _timeline_effects is not None and _timeline_effects.arm == arm:
            _timeline_effects.update(life_time, result, variables)
            _error = _timeline_effects.status()
    except Exception as exc:
        _error = str(exc)


def apply_values(arm, values, global_rotations=()):
    """Apply sampled Blockbench deltas in local Blender pose space."""
    from .jsonimport import (_anim_position_to_bl, _anim_rotation_to_bl,
                             _anim_scale_to_bl)
    from mathutils import Euler, Vector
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
                scale = channels["scale"]
                # Blockbench uses an epsilon to preserve the transform of
                # descendants. Leaf bones can collapse exactly in Blender.
                if 0 in scale and pb.bone.children:
                    scale = [v or 1e-5 for v in scale]
                pb.scale = _anim_scale_to_bl(scale)
        if global_rotations:
            # BB cancels the parent's evaluated rotation, retaining its pivot.
            from mathutils import Quaternion
            world = {}
            def evaluate(pb):
                if pb.name in world:
                    return world[pb.name]
                parent = pb.parent
                base = pb.bone.matrix_local.to_quaternion()
                inherited = Quaternion()
                if parent:
                    inherited = evaluate(parent)
                    base = parent.bone.matrix_local.to_quaternion().inverted() @ base
                local = pb.matrix_basis.to_quaternion()
                if pb.name in global_rotations and parent:
                    local = base.inverted() @ inherited.inverted() @ base @ local
                    pb.rotation_mode = 'XZY'
                    pb.rotation_euler = local.to_euler('XZY')
                world[pb.name] = inherited @ base @ local
                return world[pb.name]
            for name in global_rotations:
                if name in arm.pose.bones:
                    evaluate(arm.pose.bones[name])


def prepare_action_switch(scene, arm):
    global _tracks
    if _tracks is not None and _arm_name == arm.name:
        restore_pose(scene, arm)
        _tracks[1].close()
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


def _playback_handlers(enable=True):
    import bpy
    handlers = bpy.app.handlers
    for attr, callback in (('animation_playback_pre', _start_playback),
                           ('animation_playback_post', _stop_playback),
                           ('load_pre', _stop_playback)):
        items = getattr(handlers, attr, None)
        if items is None:
            continue
        if callback in items:
            items.remove(callback)
        if enable:
            handlers.persistent(callback)
            items.append(callback)


def _on_load(_dummy):
    import bpy
    close()
    if on_frame not in bpy.app.handlers.frame_change_post:
        bpy.app.handlers.frame_change_post.append(on_frame)


def register():
    import bpy
    _playback_handlers()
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
    _playback_handlers(False)
    close()
    if on_frame in bpy.app.handlers.frame_change_post:
        bpy.app.handlers.frame_change_post.remove(on_frame)
    if _on_load in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_on_load)
    if hasattr(bpy.types.Scene, "blockblend_molang_preview"):
        del bpy.types.Scene.blockblend_molang_preview
    if hasattr(bpy.types.Scene, "blockblend_molang_variables"):
        del bpy.types.Scene.blockblend_molang_variables
