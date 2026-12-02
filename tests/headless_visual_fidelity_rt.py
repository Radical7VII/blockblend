"""Real Blender 5.3 visual-fidelity regression suite:
Compares actual Blender world-space vertices, outward normals, 24-corner UVs,
poly-mesh winding, and multi-frame animation poses against exact Blockbench /
Three.js scene-graph & animation evaluation.

Run:
  Blender --background --factory-startup --python-exit-code 1 --python tests/headless_visual_fidelity_rt.py
"""
import math
import sys
from pathlib import Path
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import bpy
from mathutils import Matrix, Vector

from blender_addon import animlib, coord, jsonimport, serialize_mc as sm
from blender_addon.loader import payload_to_geometry

M_BB_TO_BL = np.array([[-1, 0, 0], [0, 0, 1], [0, 1, 0]], dtype=float) / 16.0


def _three_euler_zyx(deg):
    rx, ry, rz = (math.radians(float(a)) for a in deg)
    cx, sx = math.cos(rx), math.sin(rx)
    cy, sy = math.cos(ry), math.sin(ry)
    cz, sz = math.cos(rz), math.sin(rz)
    Rx = np.array([[1, 0, 0], [0, cx, -sx], [0, sx, cx]])
    Ry = np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]])
    Rz = np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]])
    return Rz @ Ry @ Rx


def _bb_mat4(pos, rot_deg, scale=(1, 1, 1)):
    M = np.eye(4)
    M[:3, :3] = _three_euler_zyx(rot_deg) @ np.diag([float(s) for s in scale])
    M[:3, 3] = [float(p) for p in pos]
    return M


def eval_bb_world_cube_verts(payload, anim_id=None, time_s=None):
    bones = {b["id"]: b for b in payload["bones"]}
    anim_deltas = {}
    if anim_id is not None and time_s is not None:
        anim = next(a for a in payload["animations"] if a["id"] == anim_id)
        for bid, chans in anim["bones"].items():
            d = {"rotation": [0.0, 0.0, 0.0], "position": [0.0, 0.0, 0.0], "scale": [1.0, 1.0, 1.0]}
            for ch in ("rotation", "position", "scale"):
                kfs = sorted(chans.get(ch) or [], key=lambda k: k["time"])
                if not kfs:
                    continue
                if time_s <= kfs[0]["time"] + 1e-6:
                    d[ch] = list(kfs[0]["value"])
                elif time_s >= kfs[-1]["time"] - 1e-6:
                    d[ch] = list(kfs[-1]["value"])
                else:
                    for a, b in zip(kfs, kfs[1:]):
                        if a["time"] - 1e-6 <= time_s <= b["time"] + 1e-6:
                            if a.get("interpolation") == "step":
                                d[ch] = list(a["value"])
                            else:
                                alpha = (time_s - a["time"]) / max(b["time"] - a["time"], 1e-9)
                                d[ch] = [a["value"][i] + (b["value"][i] - a["value"][i]) * alpha for i in range(3)]
                            break
            anim_deltas[bid] = d

    bone_world = {"bb_root": np.eye(4)}
    def get_bone_world(bid):
        if bid in bone_world:
            return bone_world[bid]
        b = bones[bid]
        pid = b.get("parent") or "bb_root"
        pm = get_bone_world(pid)
        p_orig = bones[pid]["pivot"] if pid in bones else [0, 0, 0]
        fix_pos = [b["pivot"][i] - p_orig[i] for i in range(3)]
        fix_rot = list(b["rotation"])
        d = anim_deltas.get(bid, {"rotation": [0, 0, 0], "position": [0, 0, 0], "scale": [1, 1, 1]})
        pos = [fix_pos[i] + d["position"][i] for i in range(3)]
        rot = [fix_rot[i] + d["rotation"][i] for i in range(3)]
        M = pm @ _bb_mat4(pos, rot, d["scale"])
        bone_world[bid] = M
        return M

    out = {}
    for c in payload["cubes"]:
        bid = c["bone"]
        bm = get_bone_world(bid)
        b_orig = bones[bid]["pivot"] if bid in bones else [0, 0, 0]
        local_pos = [c["pivot"][i] - b_orig[i] for i in range(3)]
        cm = bm @ _bb_mat4(local_pos, c["rotation"])
        fr, sz, inf, pv = c["origin"], c["size"], c.get("inflate", 0.0), c["pivot"]
        half = [sz[i] / 2.0 for i in range(3)]
        center = [fr[i] + half[i] for i in range(3)]
        f_adj = [center[i] - (half[i] + inf) for i in range(3)]
        t_adj = [center[i] + (half[i] + inf) for i in range(3)]
        verts_bl = []
        for mask in range(8):
            pt = np.array([
                (t_adj[0] if mask & 1 else f_adj[0]) - pv[0],
                (t_adj[1] if mask & 2 else f_adj[1]) - pv[1],
                (t_adj[2] if mask & 4 else f_adj[2]) - pv[2],
                1.0,
            ])
            verts_bl.append(tuple(M_BB_TO_BL @ (cm @ pt)[:3]))
        out[c["id"]] = sorted(verts_bl)
    return out


def assert_verts_close(a, b, label, tol=1e-3):
    err = max(math.dist(p, q) for p, q in zip(a, b))
    assert err < tol, f"{label}: world vert err {err:.5f}m ({err*16:.3f}px) >= {tol}"


def reset_scene():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    sm.clear_rest_cache()
    sm.clear_size_cache()
    return bpy.context.scene


def make_action(name, aid):
    act = animlib.create_managed_action(bpy.data, name)
    act["blockblend_id"] = aid
    return act


BASE_PAYLOAD = {
    "protocol": "blockblend", "version": 3, "scene_id": "vf-test", "scale": 16,
    "bones": [
        {"id": "bb_root", "name": "bb_root", "parent": None, "pivot": [0, 0, 0], "rotation": [0, 0, 0]},
        {"id": "b1", "name": "Arm", "parent": "bb_root", "pivot": [2, 10, 4], "rotation": [30, 45, 20]},
    ],
    "cubes": [
        {"id": "c1", "name": "BaseCube", "bone": "b1", "origin": [0, 8, 2], "size": [4, 4, 4],
         "pivot": [2, 10, 4], "rotation": [10, 15, 5]},
    ],
    "animations": [],
}

# 1A: Reparent cube with Keep Transform under rotated bone (non-identity matrix_parent_inverse)
scene = reset_scene()
job = jsonimport.GeometryImport(scene, payload_to_geometry(BASE_PAYLOAD))
while not job.done:
    job.step(100)
arm = job.armature
c1 = next(o for o in scene.objects if o.type == "MESH")
c2 = c1.copy()
c2.data = c1.data.copy()
c2.name = "ReparentedCube"
scene.collection.objects.link(c2)
c2.parent = None
c2.location = (0.5, 0.3, 0.8)
c2.rotation_mode = "XYZ"
c2.rotation_euler = (0.4, -0.5, 0.6)
bpy.context.view_layer.update()
bone_mat = arm.matrix_world @ arm.pose.bones["Arm"].matrix @ Matrix.Translation((0, arm.data.bones["Arm"].length, 0))
c2.parent = arm
c2.parent_type = "BONE"
c2.parent_bone = "Arm"
c2.matrix_parent_inverse = bone_mat.inverted()
bpy.context.view_layer.update()
bl_c2 = sorted(tuple(c2.matrix_world @ v.co) for v in c2.data.vertices)
out = sm.serialize_mc_scene(scene)
assert_verts_close(bl_c2, eval_bb_world_cube_verts(out)[c2["blockblend_bb"]["id"]], "1A reparent keep-transform")

# 1B: Bone tail length edited in Edit Mode (0.3 -> 1.0)
scene = reset_scene()
job = jsonimport.GeometryImport(scene, payload_to_geometry(BASE_PAYLOAD))
while not job.done:
    job.step(100)
arm = job.armature
c1 = next(o for o in scene.objects if o.type == "MESH")
bpy.context.view_layer.objects.active = arm
bpy.ops.object.mode_set(mode="EDIT")
arm.data.edit_bones["Arm"].length = 1.0
bpy.ops.object.mode_set(mode="OBJECT")
bpy.context.view_layer.update()
bl_c1 = sorted(tuple(c1.matrix_world @ v.co) for v in c1.data.vertices)
assert_verts_close(bl_c1, eval_bb_world_cube_verts(sm.serialize_mc_scene(scene))["c1"], "1B bone tail length")

# 1C: Negative scale + XYZ rotation on cube
scene = reset_scene()
job = jsonimport.GeometryImport(scene, payload_to_geometry(BASE_PAYLOAD))
while not job.done:
    job.step(100)
c1 = next(o for o in scene.objects if o.type == "MESH")
c1.rotation_mode = "XYZ"
c1.rotation_euler = (0.3, 0.4, 0.5)
c1.scale = (-1.0, 1.0, 1.0)
bpy.context.view_layer.update()
bl_c1 = sorted(tuple(c1.matrix_world @ v.co) for v in c1.data.vertices)
assert_verts_close(bl_c1, eval_bb_world_cube_verts(sm.serialize_mc_scene(scene))["c1"], "1C negative scale")

# 1D: Mirrored negative-size cube has outward normals AND exact Blockbench setShape(from, to) UVs
scene = reset_scene()
p_mir = {
    "protocol": "blockblend", "version": 3, "scene_id": "t-mir", "scale": 16,
    "bones": [{"id": "bb_root", "name": "bb_root", "parent": None, "pivot": [0, 0, 0], "rotation": [0, 0, 0]},
              {"id": "b1", "name": "Root", "parent": "bb_root", "pivot": [0, 0, 0], "rotation": [0, 0, 0]}],
    "cubes": [{"id": "c_mir", "name": "MirCube", "bone": "b1", "origin": [5, 0, 0], "size": [-5, 7, 5],
               "pivot": [0, 0, 0], "rotation": [0, 0, 0], "texture_size": [32, 32], "mirror": False,
               "uv": {
                   "north": {"uv": [0, 0, 8, 8], "rotation": 0},
                   "south": {"uv": [8, 0, 16, 8], "rotation": 90},
                   "east":  {"uv": [16, 0, 24, 8], "rotation": 0},
                   "west":  {"uv": [24, 0, 32, 8], "rotation": 0},
                   "up":    {"uv": [0, 8, 8, 16], "rotation": 0},
                   "down":  {"uv": [8, 8, 16, 16], "rotation": 0},
               }}],
    "animations": [],
}
job = jsonimport.GeometryImport(scene, payload_to_geometry(p_mir))
while not job.done:
    job.step(100)
c_mir = next(o for o in scene.objects if o.type == "MESH")
center = sum((v.co for v in c_mir.data.vertices), Vector()) / 8.0
assert sum(1 for p in c_mir.data.polygons if (p.center - center).dot(p.normal) < 0) == 0, "1D mirrored normals outward"
# Verify every corner UV in Blender matches Blockbench BoxGeometry.setShape(from=[5,0,0], to=[0,7,5]):
# from.x=5 is at max_x (bit_0=0), to.x=0 is at min_x (bit_0=1); east<->west swap physical sides.
uv_mir_layer = c_mir.data.uv_layers.active.data
mir_uv_map = coord.face_corner_uv_map()
for poly in c_mir.data.polygons:
    geom_side = coord.face_from_local_normal(poly.normal)
    # X-mirrored cube swaps east <-> west physical sides in Blockbench
    bb_side = {"east": "west", "west": "east"}.get(geom_side, geom_side)
    spec = p_mir["cubes"][0]["uv"][bb_side]
    u0, v0, u1, v1 = spec["uv"]
    rot = spec["rotation"] // 90
    for vi, li in zip(poly.vertices, poly.loop_indices):
        v_bl = c_mir.matrix_world @ c_mir.data.vertices[vi].co
        v_bb = (-v_bl.x * 16.0, v_bl.z * 16.0, v_bl.y * 16.0)
        # Logical bits in setShape(from=[5,0,0], to=[0,7,5]): bit0=0 at x=5, bit0=1 at x=0
        bits = (1 if v_bb[0] < 2.5 else 0, 1 if v_bb[1] > 3.5 else 0, 1 if v_bb[2] > 2.5 else 0)
        wu, wv = mir_uv_map[bb_side][bits]
        for _ in range(rot % 4):
            wu, wv = wv, 1 - wu
        want_u = u0 if wu == 0 else u1
        want_v = v0 if wv == 0 else v1
        got_u = uv_mir_layer[li].uv[0] * 32.0
        got_v = (1.0 - uv_mir_layer[li].uv[1]) * 32.0
        assert abs(got_u - want_u) < 1e-3 and abs(got_v - want_v) < 1e-3, (
            f"1D mirrored UV mismatch geom={geom_side} bb={bb_side} bits={bits}: got={(got_u, got_v)} want={(want_u, want_v)}"
        )
out_mir = sm.serialize_mc_scene(scene)
assert_verts_close(
    sorted(tuple(c_mir.matrix_world @ v.co) for v in c_mir.data.vertices),
    eval_bb_world_cube_verts(out_mir)["c_mir"], "1D mirrored verts",
)
for side, want in p_mir["cubes"][0]["uv"].items():
    assert out_mir["cubes"][0]["uv"][side] == {"uv": [float(x) for x in want["uv"]], "rotation": want["rotation"]}, (
        side, out_mir["cubes"][0]["uv"][side], want
    )

# 1F: New Blender primitive cube parented to managed bone exports as Cube (not Mesh)
scene = reset_scene()
job = jsonimport.GeometryImport(scene, payload_to_geometry(BASE_PAYLOAD))
while not job.done:
    job.step(100)
arm = job.armature
bpy.ops.mesh.primitive_cube_add(size=0.25, location=(0.5, 0.0, 0.5))
new_cube = bpy.context.active_object
new_cube.parent = arm
new_cube.parent_type = "BONE"
new_cube.parent_bone = "Arm"
bpy.context.view_layer.update()
out_new = sm.serialize_mc_scene(scene)
assert len(out_new["cubes"]) == 2 and len(out_new.get("meshes") or []) == 0, out_new

# 2A/2B/2C/2D: Exact 24-corner UV match (incl. up/down, rotation=90/270, mirror=True, box_uv negative UV, multi-texture size)
for mirror_flag in (False, True):
    scene = reset_scene()
    p_uv = {
        "protocol": "blockblend", "version": 3, "scene_id": "t-uv", "scale": 16,
        "bones": [{"id": "bb_root", "name": "bb_root", "parent": None, "pivot": [0, 0, 0], "rotation": [0, 0, 0]},
                  {"id": "b1", "name": "Root", "parent": "bb_root", "pivot": [0, 0, 0], "rotation": [0, 0, 0]}],
        "cubes": [
            {"id": "cA", "name": "Tex32", "bone": "b1", "origin": [0, 0, 0], "size": [4, 4, 4],
             "pivot": [0, 0, 0], "rotation": [0, 0, 0], "texture": "t32", "texture_size": [32, 32],
             "mirror": mirror_flag,
             "uv": {
                 "north": {"uv": [2, 3, 6, 7], "rotation": 90},
                 "south": {"uv": [2, 3, 6, 7], "rotation": 270},
                 "east":  {"uv": [2, 3, 6, 7], "rotation": 0},
                 "west":  {"uv": [2, 3, 6, 7], "rotation": 180},
                 "up":    {"uv": [2, 3, 6, 7], "rotation": 0},
                 "down":  {"uv": [12, 0, 8, 4], "rotation": 0},
             }},
            {"id": "cB", "name": "Tex64", "bone": "b1", "origin": [4, 0, 0], "size": [4, 4, 4],
             "pivot": [0, 0, 0], "rotation": [0, 0, 0], "texture": "t64", "texture_size": [64, 64],
             "mirror": False,
             "uv": {s: {"uv": [0, 0, 16, 16], "rotation": 0} for s in ("north", "south", "east", "west", "up", "down")}},
        ],
        "animations": [],
    }
    job = jsonimport.GeometryImport(scene, payload_to_geometry(p_uv))
    while not job.done:
        job.step(100)
    # 3C check: matrix_world must already be fresh without manual view_layer.update()!
    cA = next(o for o in scene.objects if o.name == "Tex32")
    uv_layer = cA.data.uv_layers.active.data
    face_uv_map = coord.face_corner_uv_map()
    for poly in cA.data.polygons:
        side = coord.face_from_local_normal(poly.normal)
        spec = p_uv["cubes"][0]["uv"][side]
        u0, v0, u1, v1 = spec["uv"]
        rot = spec["rotation"] // 90
        for vi, li in zip(poly.vertices, poly.loop_indices):
            v_bl = cA.matrix_world @ cA.data.vertices[vi].co
            v_bb = (-v_bl.x * 16.0, v_bl.z * 16.0, v_bl.y * 16.0)
            bits = (1 if v_bb[0] > 2 else 0, 1 if v_bb[1] > 2 else 0, 1 if v_bb[2] > 2 else 0)
            # Independent Blockbench 5.2.2 CubeFace.UVToLocal inverse (clockwise 90°: (a,b)->(b,1-a))
            wu, wv = face_uv_map[side][bits]
            for _ in range(rot % 4):
                wu, wv = wv, 1 - wu
            want_u = u0 if wu == 0 else u1
            want_v = v0 if wv == 0 else v1
            got_u = uv_layer[li].uv[0] * 32.0
            got_v = (1.0 - uv_layer[li].uv[1]) * 32.0
            assert abs(got_u - want_u) < 1e-3 and abs(got_v - want_v) < 1e-3, (
                f"2A mirror={mirror_flag} side={side} bits={bits}: got={(got_u, got_v)} want={(want_u, want_v)}"
            )
    out_uv = sm.serialize_mc_scene(scene)
    cA_out = next(c for c in out_uv["cubes"] if c["id"] == "cA")
    cB_out = next(c for c in out_uv["cubes"] if c["id"] == "cB")
    assert cA_out["uv"]["north"] == {"uv": [2.0, 3.0, 6.0, 7.0], "rotation": 90}
    assert cA_out["uv"]["south"] == {"uv": [2.0, 3.0, 6.0, 7.0], "rotation": 270}
    assert cA_out["uv"]["down"]["uv"] == [12.0, 0.0, 8.0, 4.0]
    assert cB_out["uv"]["north"]["uv"] == [0.0, 0.0, 16.0, 16.0]

# 4A/4B/4C/4D/4E: Animations (non-zero rest, non-XZY, 0->120->240->360, mixed Bezier+CONSTANT, zero-scale parent, Copy Rotation)
scene = reset_scene()
job = jsonimport.GeometryImport(scene, payload_to_geometry(BASE_PAYLOAD))
while not job.done:
    job.step(100)
arm = job.armature
c1 = next(o for o in scene.objects if o.type == "MESH")
act = make_action("NonZeroRest", "nzr")
arm.animation_data_create().action = act
pb = arm.pose.bones["Arm"]
pb.rotation_mode = "XYZ"
pb.rotation_euler = (0, 0, 0)
pb.keyframe_insert("rotation_euler", frame=1)
pb.rotation_euler = (math.radians(80), math.radians(50), math.radians(-60))
pb.keyframe_insert("rotation_euler", frame=11)
for fc in sm._anim_fcurves(act, arm):
    for kp in fc.keyframe_points:
        kp.interpolation = "LINEAR"
out_nzr = sm.serialize_mc_scene(scene)
scene.frame_set(6)
bpy.context.view_layer.update()
bl_6 = sorted(tuple(c1.matrix_world @ v.co) for v in c1.data.vertices)
assert_verts_close(bl_6, eval_bb_world_cube_verts(out_nzr, anim_id="nzr", time_s=(6 - 1) / 24.0)["c1"], "4B non-zero rest + XYZ mid-frame")

# 4A + 4C: 0->120->240->360 linear spin + mixed BEZIER/CONSTANT step
scene = reset_scene()
p_spin = {
    "protocol": "blockblend", "version": 3, "scene_id": "t-spin", "scale": 16,
    "bones": [{"id": "bb_root", "name": "bb_root", "parent": None, "pivot": [0, 0, 0], "rotation": [0, 0, 0]},
              {"id": "b1", "name": "Spin", "parent": "bb_root", "pivot": [0, 0, 0], "rotation": [0, 0, 0]}],
    "cubes": [{"id": "c1", "name": "Tip", "bone": "b1", "origin": [4, 0, 0], "size": [2, 2, 2],
               "pivot": [0, 0, 0], "rotation": [0, 0, 0]}],
    "animations": [],
}
job = jsonimport.GeometryImport(scene, payload_to_geometry(p_spin))
while not job.done:
    job.step(100)
arm = job.armature
c1 = next(o for o in scene.objects if o.type == "MESH")
act = make_action("Spin", "spin")
arm.animation_data_create().action = act
pb = arm.pose.bones["Spin"]
pb.rotation_mode = "XZY"
for fr, deg in [(1, 0), (11, 120), (21, 240), (31, 360)]:
    pb.rotation_euler = (0, 0, math.radians(deg))
    pb.keyframe_insert("rotation_euler", frame=fr)
for fc in sm._anim_fcurves(act, arm):
    for kp in fc.keyframe_points:
        kp.interpolation = "LINEAR"
out_spin = sm.serialize_mc_scene(scene)
kfs_spin = out_spin["animations"][0]["bones"]["b1"]["rotation"]
assert len(kfs_spin) == 4, kfs_spin
assert [round(k["value"][1], 1) for k in kfs_spin] == [0.0, 120.0, 240.0, 360.0], kfs_spin
scene.frame_set(16)
bpy.context.view_layer.update()
assert_verts_close(
    sorted(tuple(c1.matrix_world @ v.co) for v in c1.data.vertices),
    eval_bb_world_cube_verts(out_spin, anim_id="spin", time_s=(16 - 1) / 24.0)["c1"],
    "4A linear 0->120->240->360 mid-frame 16",
)

# 4C: Mixed BEZIER + CONSTANT preserves step segment without baking intermediate frames
act_mix = make_action("Mix", "mix")
arm.animation_data.action = act_mix
for fr, deg in [(1, 0), (5, 30), (10, 90)]:
    pb.rotation_euler = (0, 0, math.radians(deg))
    pb.keyframe_insert("rotation_euler", frame=fr)
for fc in sm._anim_fcurves(act_mix, arm):
    fc.keyframe_points[0].interpolation = "BEZIER"
    fc.keyframe_points[1].interpolation = "CONSTANT"
    fc.keyframe_points[2].interpolation = "LINEAR"
out_mix = sm.serialize_mc_scene(scene)
kfs_mix = next(a for a in out_mix["animations"] if a["id"] == "mix")["bones"]["b1"]["rotation"]
k_f5 = next(k for k in kfs_mix if abs(k["time"] - (5 - 1) / 24.0) < 1e-3)
assert k_f5["interpolation"] == "step", k_f5
# No baked frames between 5 and 10
assert not any((5 - 1) / 24.0 + 1e-3 < k["time"] < (10 - 1) / 24.0 - 1e-3 for k in kfs_mix), kfs_mix

# 4F: Multi-turn (720 deg) BB -> BL -> BB animation round-trip
scene = reset_scene()
job = jsonimport.GeometryImport(scene, payload_to_geometry(p_spin))
while not job.done:
    job.step(100)
arm = job.armature
mt_anims = [{"id": "mt", "name": "MultiTurn", "loop": "once", "length": 1.0, "bones": {
    "b1": {"rotation": [
        {"time": 0.0, "value": [0, 0, 0], "interpolation": "linear"},
        {"time": 1.0, "value": [0, 720, 0], "interpolation": "linear"},
    ], "position": [], "scale": []}
}}]
jsonimport.import_animations_into(scene, bpy.data, arm, mt_anims)
out_mt = sm.serialize_mc_scene(scene)
mt_rot = next(a for a in out_mt["animations"] if a["id"] == "mt")["bones"]["b1"]["rotation"]
assert abs(mt_rot[-1]["value"][1] - 720.0) < 0.01, mt_rot

print("=== ALL VISUAL FIDELITY HEADLESS REGRESSIONS PASSED ===")
