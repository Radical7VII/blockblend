"""Local MolangJS preview; expressions remain in the action, poses are transient."""
from __future__ import annotations

import contextlib
import json
import math
import os
import select
import shutil
import subprocess
from pathlib import Path

from . import animlib

_process = None
_buffer = b""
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
    global _process, _buffer, _tracks, _arm_name, _action_id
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
    _buffer = b""
    _tracks = None
    _arm_name = _action_id = ""


def _evaluate(request):
    global _process, _buffer
    if _process is None or _process.poll() is not None:
        node = shutil.which("node") or next((str(path) for path in (
            Path("/opt/homebrew/bin/node"), Path("/usr/local/bin/node"))
            if path.is_file()), None)
        if node is None:
            raise RuntimeError("本地预览需要 Node.js（Blockbench 插件构建也使用它）")
        _process = subprocess.Popen(
            [node, str(Path(__file__).with_name("molang_worker.cjs"))],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            bufsize=0)
        _buffer = b""
    assert _process.stdin is not None and _process.stdout is not None
    _process.stdin.write(json.dumps(request, ensure_ascii=False).encode() + b"\n")
    fd = _process.stdout.fileno()
    while b"\n" not in _buffer:
        readable, _, _ = select.select([fd], [], [], 0.25)
        if not readable:
            close()
            raise RuntimeError("Molang 求值超时")
        data = os.read(fd, 65536)
        if not data:
            close()
            raise RuntimeError("Molang 求值进程已退出")
        _buffer += data
    line, _buffer = _buffer.split(b"\n", 1)
    result = json.loads(line)
    if not result.get("ok"):
        raise RuntimeError(result.get("error") or "表达式求值失败")
    return result["values"]


def refresh(scene, arm):
    """Build an exact payload from existing Blender curves and expression sidecars.

    This runs on demand, never once per playback frame. Numeric neighbors and
    sidecar expressions therefore share the same values used in outgoing sync.
    """
    global _tracks, _arm_name, _action_id, _generation, _error
    from .serialize_mc import serialize_mc_scene
    action = animlib.current_action(arm)
    if action is None:
        _tracks = None
        return
    try:
        if _tracks is not None and _arm_name == arm.name:
            restore_pose(scene, arm)
        with pause():
            payload = serialize_mc_scene(scene, anim_dirty=True)
        aid = str(animlib._g(action, "blockblend_id") or "")
        animation = next(a for a in payload.get("animations", []) if a["id"] == aid)
        by_id = {b["id"]: b["name"] for b in payload.get("bones", [])}
        tracks = {}
        for bid, channels in animation.get("bones", {}).items():
            bone_name = by_id.get(bid)
            if not bone_name:
                continue
            for channel in ("rotation", "position", "scale"):
                keys = channels.get(channel) or []
                if not any("expr" in k for k in keys):
                    continue
                if any(k.get("interpolation") not in ("linear", "step") for k in keys):
                    raise ValueError("表达式通道的 Catmull-Rom/Bezier 预览尚未支持")
                tracks.setdefault(bone_name, {})[channel] = keys
        _tracks = (tracks, animation)
        _arm_name, _action_id = arm.name, aid
        _generation += 1
        _error = "" if tracks else "当前动画尚无 Molang 关键帧"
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
    tracks, animation = _tracks
    fps = scene.render.fps / scene.render.fps_base
    life_time = max(0, (scene.frame_current_final - 1) / fps)
    length = float(animation.get("length") or 0)
    loop = animation.get("loop")
    t = life_time
    if length and loop == "loop":
        t = math.fmod(t - .001, length) + .001
    elif length and loop == "hold":
        t = min(t, length)
    try:
        values = _evaluate({"session": f"{_action_id}:{_generation}",
                            "time": t, "life_time": life_time,
                            "variables": _parameters(scene), "bones": tracks})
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


def restore_pose(scene, arm):
    """Remove transient pose channels even when the Action has no fcurves."""
    if arm is None or _tracks is None:
        return
    from .serialize_mc import _anim_fcurves
    action = animlib.current_action(arm)
    curves = list(_anim_fcurves(action, arm)) if action else []
    paths = {"rotation": "rotation_euler", "position": "location",
             "scale": "scale"}
    with pause():
        for name, channels in _tracks[0].items():
            pb = arm.pose.bones.get(name)
            if pb is None:
                continue
            for channel in channels:
                path = paths[channel]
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
        refresh(scene, arm)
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
