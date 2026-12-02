"""Blender round-trip regression for evaluated animation baking."""
import math
from pathlib import Path
import sys

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blender_addon import anim_bake, animlib
from blender_addon.serialize_mc import _anim_fcurves, serialize_mc_scene


def rig(bones, frame_end=25, *, loop="once"):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.frame_end = frame_end
    scene.render.fps = 24
    data = bpy.data.armatures.new("Rig")
    arm = bpy.data.objects.new("Rig", data)
    scene.collection.objects.link(arm)
    bpy.context.view_layer.objects.active = arm
    bpy.ops.object.mode_set(mode="EDIT")
    for name, head, tail, parent in bones:
        bone = data.edit_bones.new(name)
        bone.head, bone.tail = head, tail
        if parent:
            bone.parent = data.edit_bones[parent]
            bone.use_connect = (bone.head - bone.parent.tail).length < 1e-6
    bpy.ops.object.mode_set(mode="OBJECT")
    for pb in arm.pose.bones:
        arm.data.bones[pb.name]["blockblend_id"] = pb.name
        pb.rotation_mode = "XZY"
    arm["blockblend_bb_bones"] = {pb.name: {"id": pb.name} for pb in arm.pose.bones}
    arm.animation_data_create()
    entry = animlib.add_entry(bpy.data, arm, name="Baked", loop=loop)
    assert animlib.activate(scene, arm, entry["id"])
    return scene, arm, arm.animation_data.action


def single_bone(**kw):
    return rig([("Bone", (0, 0, 0), (0, 1, 0), None)], **kw)


def keys(arm, name, prop, axis, values, interpolation="LINEAR"):
    pb = arm.pose.bones[name]
    for frame, value in values:
        getattr(pb, prop)[axis] = value
        pb.keyframe_insert(prop, index=axis, frame=frame)
    fc = next(fc for fc in _anim_fcurves(arm.animation_data.action, arm)
              if fc.data_path == pb.path_from_id(prop) and fc.array_index == axis)
    for kp in fc.keyframe_points:
        kp.interpolation = interpolation
    fc.update()
    return fc


def export(scene):
    return next(a for a in serialize_mc_scene(scene, anim_dirty=True)["animations"]
                if a["name"] == "Baked")


def interpolate(channel, frame, default):
    if not channel:
        return default
    time = (frame - 1) / 24
    for left, right in zip(channel, channel[1:]):
        if time <= right["time"]:
            start = left.get("post", left["value"])
            if left["interpolation"] == "step":
                return start
            alpha = max(0, (time - left["time"]) / (right["time"] - left["time"]))
            return [a + alpha * (b - a) for a, b in zip(start, right["value"])]
    return channel[-1].get("post", channel[-1]["value"])


def pose_at(scene, arm, frame):
    whole = math.floor(frame)
    scene.frame_set(whole, subframe=frame - whole)
    return arm.evaluated_get(bpy.context.evaluated_depsgraph_get()).pose.bones


def local_transform(pb, pose):
    bone = pb if pose else pb.bone
    attr = "matrix" if pose else "matrix_local"
    own = getattr(bone, attr)
    return getattr(bone.parent, attr).inverted() @ own if bone.parent else own


def check_pose(scene, arm, anim, name, frames):
    for frame in frames:
        pb = pose_at(scene, arm, frame)[name]
        pose = local_transform(pb, True)
        rest = local_transform(pb, False)
        channels = anim["bones"][name]
        delta = pose.translation - rest.translation
        expected = [-16 * delta.x, 16 * delta.z, 16 * delta.y]
        actual = interpolate(channels["position"], frame, [0, 0, 0])
        assert math.dist(actual, expected) < 0.02, (
            name, frame, actual, expected)
        rx, rz, ry = interpolate(channels["rotation"], frame, [0, 0, 0])
        rest_angles = rest.to_euler("XZY")
        predicted = rest_angles.copy()
        predicted.x -= math.radians(rx)
        predicted.z += math.radians(rz)
        predicted.y += math.radians(ry)
        diff = predicted.to_quaternion().rotation_difference(pose.to_quaternion()).angle
        error = math.degrees(min(diff, abs(2 * math.pi - diff)))
        assert error < 0.2, (name, frame, error)


scene, arm, _ = rig([
    ("Upper", (0, 0, 0), (0.2, 1, 0), None),
    ("Lower", (0.2, 1, 0), (0.45, 2, 0), "Upper"),
    ("Tip", (0.45, 2, 0), (0.1, 3, 0), "Lower"),
    ("Target", (1, 2.2, 0), (1, 3.2, 0), None),
])
ik = arm.pose.bones["Tip"].constraints.new("IK")
ik.target, ik.subtarget, ik.chain_count = arm, "Target", 3
keys(arm, "Target", "location", 0, [(1, 0), (13, 0.3), (25, -0.25)])
keys(arm, "Target", "location", 1, [(1, 0), (25, 0.35)])
anim = export(scene)
for name in ("Upper", "Lower", "Tip"):
    assert anim["bones"][name]["rotation"], (name, anim["bones"].keys())
    check_pose(scene, arm, anim, name, range(1, 26))
print("IK chain: all three evaluated bones match")

scene, arm, _ = single_bone()
fc = keys(arm, "Bone", "location", 0, [(1, 0), (25, 0)])
noise = fc.modifiers.new("NOISE")
noise.strength, noise.scale = 0.2, 1.7
anim = export(scene)
channel = anim["bones"]["Bone"]["position"]
assert len(channel) > 2 and max(abs(k["value"][0]) for k in channel) > 0.1
check_pose(scene, arm, anim, "Bone", range(1, 26))
print("Noise modifier: evaluated motion matches")

scene, arm, _ = single_bone(frame_end=25, loop="loop")
fc = keys(arm, "Bone", "location", 0, [(1, 0), (21, 1)], "BEZIER")
first, last = fc.keyframe_points
first.handle_right_type = last.handle_left_type = "FREE"
first.handle_right = (7, -0.25)
last.handle_left = (14, 1.75)
fc.update()
anim = export(scene)
channel = anim["bones"]["Bone"]["position"]
assert anim["loop"] == "loop" and channel[-1]["time"] == anim["length"]
assert any(abs(1 + 24 * k["time"] - round(1 + 24 * k["time"])) > 0.2 for k in channel)
assert len(channel) < 81
check_pose(scene, arm, anim, "Bone", (1 + i / 8 for i in range(193)))
print("Bezier: adaptive subframes match dense playback and cover the loop end")

scene, arm, _ = single_bone()
keys(arm, "Bone", "location", 0, [(1, 0), (13, 0.5), (25, 0.5)], "CONSTANT")
keys(arm, "Bone", "location", 2, [(1, 0), (25, 0.2)])
anim = export(scene)
channel = anim["bones"]["Bone"]["position"]
jump = next(k for k in channel if k["time"] == 0.5)
assert jump["value"][0] == 0 and jump["post"][0] == -8, jump
check_pose(scene, arm, anim, "Bone", (1, 6.5, 12.9, 13.1, 18, 25))
print("Mixed step: incoming and outgoing values preserve the jump")

scene, arm, authored = single_bone(frame_end=13)
for axis in range(3):
    keys(arm, "Bone", "scale", axis, [(1, 1), (7, 0), (10, 0), (13, 1)], "CONSTANT")
keys(arm, "Bone", "rotation_euler", 2, [(1, 0.25), (7, 1), (10, -2), (13, 0.5)])
baseline = export(scene)
rotation = baseline["bones"]["Bone"]["rotation"]
assert rotation[1]["value"] == rotation[0]["value"] == rotation[2]["value"], rotation
assert abs(rotation[-1]["value"][1] - math.degrees(0.5)) < 0.001, rotation

preview = bpy.data.actions.new("Preview only")
arm.animation_data.action = preview
keys(arm, "Bone", "location", 0, [(2, 8), (50, 10)])
arm.animation_data.action = authored
track = arm.animation_data.nla_tracks.new()
track.name = anim_bake.PREVIEW_TRACK_PREFIX + ":test"
track.strips.new("Preview", 2, preview).blend_type = "ADD"
assert not track.mute and arm.animation_data.use_nla
assert pose_at(scene, arm, 6)["Bone"].location.x > 1
assert export(scene) == baseline
assert not track.mute
print("Zero scale: rotation held. Preview NLA: export unchanged.")

track.is_solo = True
assert export(scene) == baseline
assert track.is_solo and not track.mute
track.is_solo = False
track.name = "User overlay"
user_overlay = export(scene)
position = user_overlay["bones"]["Bone"]["position"]
assert position[0]["time"] == 0
assert position[-1]["time"] == round(49 / 24, 4)
assert user_overlay["length"] == baseline["length"]
check_pose(scene, arm, user_overlay, "Bone", (2, 6))
assert not track.mute and arm.animation_data.action == authored
print("User NLA: strip range and evaluated motion exported")
