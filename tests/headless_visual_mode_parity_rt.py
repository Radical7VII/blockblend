"""Blender 5.3 round trip for the Blockbench snapshot visual state."""
import math
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bpy

bpy.ops.wm.read_factory_settings(use_empty=True)
import blender_addon
from blender_addon import animlib, molang_preview, watcher
from blender_addon.jsonimport import GeometryImport
from blender_addon.loader import payload_to_geometry
from blender_addon.serialize_mc import serialize_mc_scene
from blender_addon.serializer import object_fingerprints, to_incremental


def bone(name, parent=None, visible=True):
    return dict(id=name, name=name, parent=parent, pivot=[0, 0, 0],
                rotation=[0, 0, 0], visibility=visible)


def cube(name, bone_id, visible=True):
    return dict(id=name, name=name, bone=bone_id, origin=[0, 0, 0],
                pivot=[0, 0, 0], size=[4, 4, 4], rotation=[0, 0, 0],
                inflate=0, visibility=visible)


def animation(aid, bone_id, channel, **key):
    return dict(id=aid, name=aid, length=1, loop="hold", bones={
        bone_id: {channel: [dict(time=.125, interpolation="linear", **key)]}
    })


def dimensions(obj):
    bpy.context.view_layer.update()
    return tuple(obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).dimensions)


def assert_collapsed(obj):
    assert max(dimensions(obj)) < 1e-6, (obj.name, dimensions(obj))


def main():
    blender_addon.register()
    try:
        scene = bpy.context.scene
        scene.render.fps = 24
        scene.render.fps_base = 1.0
        payload = dict(
            bones=[bone("head"), bone("hat", "head"),
                   bone("accessory", "head"), bone("hidden", "head", False),
                   bone("hidden_child", "hidden")],
            cubes=[cube("hat_box", "hat"), cube("overlay_box", "accessory"),
                   cube("group_box", "hidden_child"),
                   cube("self_hidden", "hidden_child", False)],
            animations=[
                animation("numeric", "hat", "scale", value=[0, 0, 0]),
                animation("expression", "hat", "scale",
                          expr={axis: "query.hat_scale" for axis in "xyz"}),
                animation("overlay", "accessory", "scale", value=[0, 0, 0]),
                animation("expression_overlay", "head", "position",
                          expr=dict(x="query.head_offset", y=0, z=0)),
            ],
            active_animation_id="expression",
            playing_animation_ids=["expression", "overlay", "expression_overlay", "missing"],
            timeline_time=.1875,
            molang_variables="query.hat_scale = 0\nquery.head_offset = 2",
        )
        runner = GeometryImport(
            scene, payload_to_geometry(payload),
            **{key: payload[key] for key in ("animations", "active_animation_id",
                                             "playing_animation_ids", "timeline_time",
                                             "molang_variables")})
        while not runner.done:
            previous = runner.units_done
            assert runner.step(2) - previous <= 2
        arm = runner.armature
        assert animlib.active_id(arm) == "expression"
        assert scene.frame_current == 5 and math.isclose(scene.frame_subframe, .5)
        assert scene.blockblend_molang_variables == payload["molang_variables"]
        assert scene.blockblend_molang_preview
        assert not molang_preview.status(), molang_preview.status()
        assert tuple(arm.pose.bones["hat"].scale) == (0, 0, 0)
        assert arm.data.pose_position == 'REST'

        objects = {obj["blockblend_bb"]["id"]: obj for obj in arm.children}
        hat, overlay = objects["hat_box"], objects["overlay_box"]
        assert min(dimensions(hat)) > 0
        assert {t.name for t in arm.animation_data.nla_tracks} == {
            "__blockblend_preview__:overlay", "__blockblend_preview__:expression_overlay"}

        with patch.object(watcher, "_send_mode") as send:
            watcher._suppress_next_sync = True
            scene.blockblend_enabled = True
            watcher._last_mode = "edit"
            bpy.ops.object.mode_set(mode='POSE')
            watcher._on_mode_poll()
            send.assert_called_once_with("animate", active_anim_id="expression", time=.1875)
            assert arm.data.pose_position == 'POSE'
            assert_collapsed(hat)
            assert_collapsed(overlay)
            assert animlib.activate(scene, arm, "numeric")
            assert_collapsed(hat)
            assert_collapsed(overlay)

            assert math.isclose(arm.pose.bones["head"].location.x, -2 / 16, abs_tol=1e-6)
            exported = serialize_mc_scene(scene, anim_dirty=True)
            tracks = {anim["id"]: anim["bones"] for anim in exported["animations"]}
            assert set(tracks["numeric"]) == {"hat"}, tracks
            assert tracks["numeric"]["hat"]["scale"][0]["value"] == [0, 0, 0]
            assert set(tracks["overlay"]) == {"accessory"}
            assert tracks["expression"]["hat"]["scale"][0]["expr"]["x"] == "query.hat_scale"
            assert_collapsed(overlay)

            scene.blockblend_molang_preview = False
            molang_preview.sync_for_arm(scene, arm)
            assert not scene.blockblend_molang_preview
            assert math.isclose(arm.pose.bones["head"].location.x, 0, abs_tol=1e-6)

            bpy.ops.object.mode_set(mode='OBJECT')
            watcher._on_mode_poll()
            send.assert_called_with("edit")
            assert arm.data.pose_position == 'REST'
            assert min(dimensions(hat)) > 0 and min(dimensions(overlay)) > 0
            bpy.ops.object.mode_set(mode='EDIT')
            watcher._on_mode_poll()
            assert arm.data.pose_position == 'REST'
            bpy.ops.object.mode_set(mode='OBJECT')

        assert arm.data.bones["hidden"].hide
        assert objects["group_box"].hide_get()
        assert objects["self_hidden"].hide_get()
        assert {c["id"]: c["visibility"] for c in exported["cubes"]} == {
            "hat_box": True, "overlay_box": True, "group_box": True, "self_hidden": False}
        assert not next(b for b in exported["bones"] if b["id"] == "hidden")["visibility"]
        before = serialize_mc_scene(scene)
        arm.data.bones["hidden"].hide = False
        with patch.object(watcher, "_request_sync") as request_sync:
            watcher._on_vis_poll()
            request_sync.assert_called_once()
        assert not objects["group_box"].hide_get()
        assert objects["self_hidden"].hide_get()
        after = serialize_mc_scene(scene)
        delta, _ = to_incremental(after, object_fingerprints(before))
        assert [(b["id"], b["visibility"]) for b in delta["bones"]] == [("hidden", True)]
        assert delta["cubes"] == []
    finally:
        scene.blockblend_enabled = False
        blender_addon.unregister()


if __name__ == "__main__":
    main()
    print("VISUAL MODE PARITY OK")
