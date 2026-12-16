import math
from types import SimpleNamespace as NS

import pytest

from blender_addon import anim_bake as bake


def test_ik_chain_includes_parents_and_armature_targets():
    root = NS(name="upper", parent=None)
    middle = NS(name="lower", parent=root)
    tip = NS(name="tip", parent=middle)
    arm = NS(pose=NS(bones=[root, middle, tip]))
    managed = {"upper": "a", "lower": "b", "tip": "c", "target": "d"}
    ik = NS(type="IK", influence=1.0, chain_count=0, target=arm, subtarget="target")
    tip.constraints = [ik]
    assert bake.collect_ik_chain_bones(arm, managed) == set(managed)
    ik.chain_count = 2
    assert bake.collect_ik_chain_bones(arm, managed) == {"lower", "tip", "target"}
    ik.mute = True
    assert bake.collect_ik_chain_bones(arm, managed) == set()
    ik.mute, ik.influence = False, 1e-7
    assert bake.collect_ik_chain_bones(arm, managed) == set()


def test_modifiers_and_preview_exclusion_from_span():
    mod = NS(type="NOISE", mute=True)
    fc = NS(modifiers=[mod], keyframe_points=[])
    action = NS(fcurves=[fc])
    user_strip = NS(frame_start=4, frame_end=8)
    preview = NS(name=bake.PREVIEW_TRACK_PREFIX + ":extra", is_solo=True,
                 strips=[NS(frame_start=-100, frame_end=400)])
    user = NS(name="User", strips=[user_strip])
    arm = NS(animation_data=NS(use_nla=True, nla_tracks=[preview, user]))
    scene = NS(frame_start=1, frame_end=20)
    assert not bake.has_active_modifiers(fc)
    mod.mute = False
    assert bake.has_active_modifiers(fc)
    assert bake.collect_active_frame_span(action, arm, scene) == (4, 8)
    user.mute = True
    assert bake.collect_active_frame_span(action, arm, scene) == (1, 20)
    action.use_frame_range, action.frame_range = True, (2, 10)
    assert bake.collect_active_frame_span(action, arm, scene) == (2, 10)


def test_adaptive_capture_and_rdp_error_with_pins():
    def evaluate(f):
        return (math.sin(2 * math.pi * f), f, 0)

    result = bake.adaptive_sample([0, 1, 2], evaluate, 0.02)
    assert result[0.25][0] == pytest.approx(1)
    assert result[0.75][0] == pytest.approx(-1)
    dense = {i / 100: evaluate(i / 100) for i in range(101)}
    reduced = bake.rdp_simplify(dense, 0.015, {0.53})
    assert {0, 0.53, 1} <= reduced.keys()
    assert len(reduced) < len(dense)
    for a, b in zip(reduced, list(reduced)[1:]):
        for f, v in dense.items():
            if a <= f <= b:
                estimate = reduced[a][0] + (reduced[b][0] - reduced[a][0]) * (f - a) / (b - a)
                assert abs(v[0] - estimate) <= 0.015


def test_constant_jump_is_two_sided_when_mixed_with_linear():
    curves = [[(1, 0, "CONSTANT"), (5, 10, "CONSTANT")],
              [(1, 0, "LINEAR"), (5, 4, "LINEAR")]]
    result = bake.bake_channel(lambda f: (10 if f >= 5 else 0, f - 1, 0),
                               curves, {1, 5}, "position")
    pre, post, interpolation = result[5]
    assert pre == pytest.approx((0, 4, 0), abs=1e-4)
    assert post == (10, 4, 0)
    assert interpolation == "linear"
    assert list(result) == [1, 5]


def test_file_constant_switches_on_key_instead_of_next_subframe():
    def position(f):
        return (0 if f < 7 else (-16 if f < 15 else (16 if f < 24.9999 else 0)), 0, 0)

    result = bake.bake_channel(position, [], {1, 7, 15, 25}, 'position', affected=True,
                               jump_frames={7, 15, 25}, file_export=True, file_fps=24)
    assert list(result) == [1, 7, 15, 25]
    for f, (value, post, mode) in result.items():
        assert value == position(f) and post is None
        assert mode == ('linear' if f == 25 else 'step')


def test_file_jump_keeps_motion_on_continuous_axes():
    result = bake.bake_channel(lambda f: (10 if f >= 5 else 0, f-1, 0), [], {1, 5},
                               'position', affected=True, jump_frames={5}, file_export=True, file_fps=24)
    start, hold, end = result
    assert (start, end) == (1, 5) and (5-hold)/24 > 1/1200
    assert result[hold] == ((0, hold-1, 0), None, 'step')
    assert result[end] == ((10, 4, 0), None, 'linear')


def test_singular_scale_and_continuous_rotation_in_time_order():
    for hidden_axis in range(3):
        matrix = [[float(row == col and row != hidden_axis) for col in range(3)]
                  for row in range(3)]
        assert bake.has_singular_scale(matrix)
    values = {1: None, 2: [0, 0, 170], 3: None, 4: [0, 0, -170]}
    result = bake.bake_channel(values.get, (), values, "rotation")
    assert [result[f][0][2] for f in values] == [0, 170, 170, 190]


def test_loop_bake_covers_tail_while_direct_channel_stays_sparse():
    def evaluate(f):
        return (min(f, 3) ** 2, 0, 0)

    curves = [[(1, 1, "BEZIER"), (3, 9, "LINEAR")]]
    assert list(bake.bake_channel(evaluate, curves, {1, 3}, "position", loop_end=7))[-1] == 7
    curves[0][0] = (1, 1, "LINEAR")
    assert list(bake.bake_channel(evaluate, curves, {1, 3}, "position", loop_end=7)) == [1, 3]


def test_control_bone_keys_and_drivers_cover_dependents():
    control = NS(name="Control", parent=None)
    child = NS(name="Child", parent=control)
    grandchild = NS(name="Grandchild", parent=child)
    driven = NS(name="Driven", parent=None)
    driver = NS(data_path='pose.bones["Driven"]["custom"]')
    arm = NS(pose=NS(bones=[control, child, grandchild, driven]),
             animation_data=NS(drivers=[driver]))
    scene = NS(frame_start=1, frame_end=60)
    action = NS(fcurves=[])
    assert bake.collect_active_frame_span(action, arm, scene) == (1, 60)
    action.fcurves.append(NS(data_path='pose.bones["Control"].location',
                             keyframe_points=[NS(co=(3.25, 0)), NS(co=(8.5, 1))]))
    assert bake.collect_active_frame_span(action, arm, scene) == (3.25, 8.5)
    assert bake.discover_dependencies(action, arm, {"Child", "Grandchild", "Driven"}) == {
        "Child", "Grandchild", "Driven"
    }


def test_nla_clip_keyframes_respect_scale_and_repeat():
    fc = NS(keyframe_points=[NS(co=(1, 0), interpolation="CONSTANT"), NS(co=(3, 1))])
    strip = NS(frame_start=10, frame_end=22, action=NS(fcurves=[fc]),
               action_frame_start=1, action_frame_end=4, scale=2, repeat=2,
               use_reverse=False)
    samples, jumps = bake.nla_sample_markers([strip])
    assert samples == {10, 14, 16, 20}
    assert jumps == {10, 14, 16, 20, 22}
