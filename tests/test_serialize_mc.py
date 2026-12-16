"""serialize_mc（mcblend 场景 → SyncPayload）离线测试。

阶段 2 编辑检测（2026-08-21）：序列化**从 Blender 当前状态反推** BB 值——
round-trip（payload → jsonimport 构建 → serialize_mc 反推）全等；移动/旋转/
缩放对象后反推出变化值（BB 端按 id diff 更新）。用户自建对象（无存值）跳过。

fake 用 jsonimport 的纯函数（_mc_vec/_mc_set_size_positions/
_mc_translate_delta + loader 的 _flip_*）模拟导入后的真实 Blender 状态，
反推与构建互逆。
"""
import math
import types

import numpy as np
import pytest

from blender_addon.serialize_mc import (serialize_mc_scene, _pivot_from_bl,
                                        _select_armature,
                                        _solve_mc_face_uv,
                                        _expanded_bake_frames,
                                        _action_sampling_slot,
                                        _rotation_from_euler_xzy,
                                        _size_origin_from_verts,
                                        _mat_to_euler_xzy,
                                        serialize_pose_preview,
                                        reset_pose_tracking,
                                        clear_rest_cache, clear_size_cache)
from blender_addon.loader import _flip_origin, _flip_pivot, _flip_rotation
from blender_addon.jsonimport import (_mc_vec, _mc_set_size_positions,
                                       _mc_translate_delta,
                                       BONE_TAIL_LENGTH)


@pytest.fixture(autouse=True)
def _reset_serialize_mc_state():
    """serialize_mc 模块级状态（pose 归零跟踪/rest 缓存/size 缓存）测试间隔离。"""
    reset_pose_tracking()
    clear_rest_cache()
    clear_size_cache()
    yield
    reset_pose_tracking()
    clear_rest_cache()
    clear_size_cache()


# ── fake（模拟 jsonimport 构建后的 Blender 对象）───────────────────


def _euler_xzy_matrix(e):
    """Euler('XZY') 弧度 → 旋转矩阵（Blender intrinsic：Rx @ Rz @ Ry）。"""
    ax, az, ay = e

    def rx(a):
        return np.array([[1, 0, 0], [0, math.cos(a), -math.sin(a)],
                         [0, math.sin(a), math.cos(a)]])

    def rz(a):
        return np.array([[math.cos(a), -math.sin(a), 0],
                         [math.sin(a), math.cos(a), 0], [0, 0, 1]])

    def ry(a):
        return np.array([[math.cos(a), 0, math.sin(a)], [0, 1, 0],
                         [-math.sin(a), 0, math.cos(a)]])
    return rx(ax) @ rz(az) @ ry(ay)


class _FakeBone:
    def __init__(self, name, parent=None, head=(0.0, 0.0, 0.0),
                 matrix=None):
        self.name = name
        self.parent = parent
        self.head_local = tuple(float(x) for x in head)
        self.matrix_local = matrix


class _FakeArmData:
    def __init__(self, bones):
        self.bones = bones


class _FakeArm:
    type = 'ARMATURE'
    name = "Armature"

    def __init__(self, bones, stored, pose_bones=None, animation_data=None):
        self.data = _FakeArmData(bones)
        self._custom = stored
        self.pose = _FakePose(pose_bones or [])
        self.animation_data = animation_data

    def get(self, key, default=None):
        return self._custom.get(key, default)


class _FakeVert:
    def __init__(self, co):
        self.co = tuple(float(x) for x in co)


class _FakeMesh:
    def __init__(self, verts):
        self.vertices = [_FakeVert(v) for v in verts]


class _FakeCube:
    def __init__(self, name, bone, bb, loc, rot_euler, verts,
                 scale=(1.0, 1.0, 1.0), rotation_mode='XZY'):
        self.type = 'MESH'
        self.name = name
        self.parent_type = 'BONE'
        self.parent_bone = bone
        self.location = tuple(float(x) for x in loc)
        self.rotation_euler = tuple(float(x) for x in rot_euler)
        self.rotation_mode = rotation_mode
        self.scale = tuple(float(x) for x in scale)
        self.data = _FakeMesh(verts)
        self._custom = {"blockblend_bb": bb}

    def get(self, key, default=None):
        return self._custom.get(key, default)


# ── 构建辅助（模拟 jsonimport，payload 内部约定 → Blender 状态）─────


def _build_cube(payload_cube):
    """payload cube（内部）→ (loc, rotation_euler, verts)（jsonimport 构建）。

    loc 模拟真实 Blender 的 BONE-space location：jsonimport 的 keep-transform
    + head−tail 校正会在 location 残留 −tail（bone-local Y，实测恒 −0.3，
    与骨旋转轴无关，2026-08-22 真机验证）。serialize_mc 反推 pivot 前补回
    （BONE_TAIL_LENGTH），round-trip 全等依赖此补偿。
    """
    origin, size = payload_cube['origin'], payload_cube['size']
    pivot, rot = payload_cube['pivot'], payload_cube['rotation']
    inflate = payload_cube.get('inflate', 0.0)
    origin_geo = _flip_origin(origin, size)
    pivot_geo = _flip_pivot(pivot)
    rot_geo = _flip_rotation(rot)
    loc = _mc_vec(pivot_geo)
    # jsonimport _P_CORRECT（T(head−tail)）残留：bone-local Y −0.3
    from blender_addon.jsonimport import BONE_TAIL_LENGTH
    loc = (loc[0], loc[1] - BONE_TAIL_LENGTH, loc[2])
    delta = _mc_translate_delta(origin_geo, size, pivot_geo)
    verts = [(np.array(p) + np.array(delta)).tolist()
             for p in _mc_set_size_positions(size, inflate)]
    # obj.rotation_euler（rotation_mode='XZY'）：_mc_rotation(rot_geo)
    e = (math.radians(rot_geo[0]), math.radians(rot_geo[2]),
         -math.radians(rot_geo[1]))
    return loc, e, verts


def _build_bone(payload_bone):
    """payload bone（内部）→ (head, matrix_local)（jsonimport 构建）。"""
    pivot, rot = payload_bone['pivot'], payload_bone['rotation']
    pivot_geo = _flip_pivot(pivot)
    rot_geo = _flip_rotation(rot)
    head = _mc_vec(pivot_geo)
    e = (math.radians(rot_geo[0]), math.radians(rot_geo[2]),
         -math.radians(rot_geo[1]))
    m = np.eye(4)
    m[:3, :3] = _euler_xzy_matrix(e)
    m[:3, 3] = head
    return head, m


def _payload(bones, cubes):
    return {"protocol": "blockblend", "version": 3, "source": "blender",
            "scene_id": "s1", "scale": 16.0, "bones": bones,
            "cubes": cubes, "animations": []}


def _scene(arm, cubes):
    return {"objects": [arm] + cubes, "name": "x"}


def test_select_armature_prefers_explicit_scene_model():
    """多模型场景必须按显式活动模型序列化，不能依赖对象列表顺序。"""
    first = _FakeArm([], stored={"blockblend_bb_bones": {}})
    second = _FakeArm([], stored={"blockblend_bb_bones": {}})
    scene = types.SimpleNamespace(blockblend_active_armature=second)
    assert _select_armature(scene, [first, second], [first, second],
                            [first, second]) is second


def test_select_armature_falls_back_to_active_then_managed():
    """失效的显式选择安全回退活动模型，再回退首个受管理模型。"""
    first = _FakeArm([], stored={"blockblend_bb_bones": {}})
    second = _FakeArm([], stored={"blockblend_bb_bones": {}})
    scene = types.SimpleNamespace(blockblend_active_armature=None)
    assert _select_armature(scene, [first, second], [first, second],
                            [first, second], active=second) is second
    assert _select_armature(scene, [first, second], [first, second],
                            [first, second], active=None) is first


def test_mc_uv_inverse_of_importer_set_uv():
    """mcblend cube UV 反推恢复像素矩形，不读导入时旧存值。"""
    rect = [2.0, 3.0, 6.0, 7.0]
    w = h = 16.0
    values = [
        (rect[0] / w, 1.0 - rect[3] / h),
        (rect[2] / w, 1.0 - rect[3] / h),
        (rect[2] / w, 1.0 - rect[1] / h),
        (rect[0] / w, 1.0 - rect[1] / h),
    ]
    assert _solve_mc_face_uv(values, w, h) == {
        "uv": rect, "rotation": 0,
    }


def test_mc_uv_inverse_rejects_distorted_face():
    """任意扭曲的 UV 不应近似覆盖 Blockbench 的既有 UV。"""
    values = [(0.0, 0.0), (0.5, 0.0), (0.7, 0.7), (0.0, 0.5)]
    assert _solve_mc_face_uv(values, 16.0, 16.0) is None


def test_baked_animation_frames_include_integer_samples_and_subframes():
    """Bezier 等不可直接映射通道必须真的加入整数采样帧。"""
    assert _expanded_bake_frames({1.25, 3.75}) == {1.25, 2, 3, 3.75}
    assert _expanded_bake_frames({2.0}) == {2.0}


def test_action_sampling_slot_prefers_explicit_slot_then_first_slot():
    first, second = object(), object()
    action = types.SimpleNamespace(slots=[first, second])
    assert _action_sampling_slot(action) is first
    assert _action_sampling_slot(action, second) is second


# ── 纯函数反推数学 ────────────────────────────────────────────────


def test_pivot_from_bl_matches_flip_mc_vec():
    """_pivot_from_bl 是 _mc_vec∘_flip_pivot 的逆（X 翻号链路）。"""
    pivot = [10.0, 2.0, 6.0]
    loc = _mc_vec(_flip_pivot(pivot))
    assert _pivot_from_bl(loc) == [10.0, 2.0, 6.0]


def test_rotation_from_euler_xzy_matches_mc_rotation():
    """_rotation_from_euler_xzy 是 _mc_rotation∘_flip_rotation 的逆。"""
    rot = [10.0, 20.0, 30.0]
    rot_geo = _flip_rotation(rot)
    e = (math.radians(rot_geo[0]), math.radians(rot_geo[2]),
         -math.radians(rot_geo[1]))
    out = _rotation_from_euler_xzy(e)
    assert all(abs(out[i] - rot[i]) < 1e-9 for i in range(3)), out


def test_size_origin_from_verts_roundtrip():
    """jsonimport 构建的顶点 → 反推 size/origin 复原（inflate 扣除、负号保持）。"""
    import numpy as np
    for c in (
        {"origin": [8, 0, 4], "size": [4, 4, 4], "pivot": [10, 2, 6],
         "rotation": [0, 0, 0], "inflate": 0.0},
        {"origin": [1, -3, 7], "size": [2, 6, 3], "pivot": [0, 5, -2],
         "rotation": [10, 20, 30], "inflate": 0.5},
        {"origin": [2, 0, 0], "size": [-6, 3, 4], "pivot": [-1, 2, 0],
         "rotation": [0, 0, 0], "inflate": 0.0},
        {"origin": [2, 0, 0], "size": [-1.25, -1.25, -3], "pivot": [-1, 2, 0],
         "rotation": [0, 0, 0], "inflate": -0.1},
    ):
        loc, _e, verts = _build_cube(c)
        # 与 serialize_mc 相同的补偿：location 含 jsonimport 校正残留
        # （bone-local Y −BONE_TAIL_LENGTH），反推前补回
        pivot = _pivot_from_bl(
            (loc[0], loc[1] + BONE_TAIL_LENGTH, loc[2]))
        sign = [1 if x >= 0 else -1 for x in c["size"]]
        size, origin = _size_origin_from_verts(verts, (1, 1, 1), pivot,
                                               sign, c["inflate"])
        assert all(abs(size[i] - c["size"][i]) < 1e-6 for i in range(3)), \
            f"size {size} != {c['size']}"
        assert all(abs(origin[i] - c["origin"][i]) < 1e-6 for i in range(3)), \
            f"origin {origin} != {c['origin']}"


# ── 懒算缓存（2026-08-23 BL 稳定性）───────────────────────────────


def test_rest_cache_reuses_identical_and_misses_on_change():
    """rest 缓存：内容不变复用（共享基准），rest 矩阵变化自动 miss。

    2026-08-23 BL 稳定性：_collect_bone_rest 是几何/pose/动画公共大头，
    内容指纹一致时跳过全量重算；bones 列表每次重建（调用方会 append）。
    """
    from blender_addon import serialize_mc as smc
    arm_head, arm_m = _build_bone({"pivot": [0, 8, 0], "rotation": [0, 15, 0]})
    arm = _FakeArm(
        bones=[_FakeBone("Arm", None, head=arm_head, matrix=arm_m)],
        stored={"blockblend_bb_bones": {
            "Arm": {"id": "b1", "pivot": [0, 8, 0], "rotation": [0, 15, 0]}}})
    sb = arm.get("blockblend_bb_bones")
    o1 = smc._collect_bone_rest(arm, sb, True)
    # 同一内容第二次 → 命中缓存（同一 rest dict 对象），bones 列表重建
    o2 = smc._collect_bone_rest(arm, sb, True)
    assert o2[1] is o1[1], "内容未变必须命中缓存（共享基准 dict）"
    assert o2[0] is not o1[0], "bones 列表必须每次重建（调用方 append）"
    # rest 矩阵变化（Edit Mode 移动骨骼）→ key 变 → 重算
    arm2 = _FakeArm(
        bones=[_FakeBone("Arm", None, head=arm_head, matrix=np.eye(4))],
        stored={"blockblend_bb_bones": {
            "Arm": {"id": "b1", "pivot": [0, 8, 0], "rotation": [0, 15, 0]}}})
    o3 = smc._collect_bone_rest(arm2, arm2.get("blockblend_bb_bones"), True)
    assert o3[1] is not o1[1], "rest 矩阵变化必须 miss"
    # head 变化同样 miss（几何 pivot 反推依赖 head）
    arm3 = _FakeArm(
        bones=[_FakeBone("Arm", None, head=(1.0, 2.0, 3.0), matrix=arm_m)],
        stored={"blockblend_bb_bones": {
            "Arm": {"id": "b1", "pivot": [0, 8, 0], "rotation": [0, 15, 0]}}})
    o4 = smc._collect_bone_rest(arm3, arm3.get("blockblend_bb_bones"), True)
    assert o4[1] is not o1[1], "head 变化必须 miss"


def test_size_cache_hit_until_mesh_clear():
    """几何 size 缓存：内容不变命中；顶点编辑需 clear_size_cache 才重算
    （真实 Blender 由 watcher 在 MESH depsgraph 事件时清空，与 UV 缓存同
    契约）；obj 级变化（缩放）进 key 自动 miss。

    2026-08-23 BL 稳定性：verts 导入后静态，命中跳过 8 verts 读取 + numpy
    min/max（937 cube 每事件 ≈10ms → ≈1ms）。key 不含 verts 内容（读 verts
    会吃掉缓存收益），顶点编辑的失效完全依赖 MESH 事件清缓存。
    """
    c = {"origin": [8, 0, 4], "size": [4, 4, 4], "pivot": [10, 2, 6],
         "rotation": [0, 0, 0], "inflate": 0.0, "uv": None,
         "texture_size": None}
    loc, e, verts = _build_cube(c)
    arm = _FakeArm([_FakeBone("Arm")], stored={"blockblend_bb_bones": {
        "Arm": {"pivot": [0, 0, 0], "rotation": [0, 0, 0]}}})
    cube = _FakeCube("Hand", "Arm", dict(c), loc, e, verts)
    out1 = serialize_mc_scene(_scene(arm, [cube]), 16.0)
    assert out1["cubes"][0]["size"] == [4.0, 4.0, 4.0]
    # 顶点编辑（min-x 角拉伸 −0.5 BL = 8 BB 单位）→ key 不含 verts → 命中
    # 旧值；真实 Blender 的 MESH 事件已清缓存，这里显式清验证重算正确
    min_idx = min(range(8), key=lambda i: verts[i][0])
    cube.data.vertices[min_idx].co = (verts[min_idx][0] - 0.5,
                                      verts[min_idx][1], verts[min_idx][2])
    out2 = serialize_mc_scene(_scene(arm, [cube]), 16.0)
    assert out2["cubes"][0]["size"][0] == 4.0, "key 不含 verts → 命中旧值"
    clear_size_cache()
    out3 = serialize_mc_scene(_scene(arm, [cube]), 16.0)
    assert out3["cubes"][0]["size"][0] == 12.0, "清缓存后重算反映顶点变化"
    # obj 级变化（缩放）→ key 变 → 自动重算（无需 clear）
    cube.scale = (1.0, 2.0, 1.0)
    out4 = serialize_mc_scene(_scene(arm, [cube]), 16.0)
    assert out4["cubes"][0]["size"][2] == 8.0, "缩放进 key，自动 miss"


def test_mat_to_euler_xzy_numpy_matches_mathutils_semantics():
    """numpy 提取的 Euler('XZY') 与构建矩阵互逆（非万向锁）。"""
    e = (0.3, -0.4, 0.8)
    m = np.eye(4)
    m[:3, :3] = _euler_xzy_matrix(e)
    out = _mat_to_euler_xzy(m)
    assert out is not None
    assert all(abs(out[i] - e[i]) < 1e-9 for i in range(3)), out


# ── serialize_mc_scene ────────────────────────────────────────────


def test_serialize_mc_empty_scene():
    out = serialize_mc_scene({"objects": [], "name": "x"}, 16.0)
    assert out["bones"][0]["id"] == "bb_root"
    assert out["cubes"] == [] and out["animations"] == []


def test_serialize_mc_skips_user_objects():
    """无存值的用户自建对象不参与同步（bone 无存值跳过、cube 无存值跳过）。"""
    arm = _FakeArm(bones=[_FakeBone("Custom")], stored={})
    plain = _FakeCube("Plain", "Custom", None, (0, 0, 0), (0, 0, 0), [])
    out = serialize_mc_scene({"objects": [arm, plain], "name": "x"}, 16.0)
    assert len(out["bones"]) == 1, "仅 bb_root"
    assert out["cubes"] == []


def test_serialize_mc_roundtrip_unedited():
    """payload → jsonimport 构建 → serialize_mc 反推：全等（无编辑基线）。"""
    arm_bone = {"id": "b1", "name": "Arm", "parent": None,
                "pivot": [0, 8, 0], "rotation": [0, 15, 0]}
    leg_bone = {"id": "b2", "name": "Leg", "parent": "b1",
                "pivot": [0, 4, 0], "rotation": [0, 0, -10]}
    hand = {"id": "c1", "name": "Hand", "bone": "b1", "origin": [8, 0, 4],
            "size": [4, 4, 4], "pivot": [10, 2, 6], "rotation": [10, 20, 30],
            "inflate": 0.0, "uv": {"north": [0, 0, 8, 8]},
            "texture_size": [16, 16], "texture": "skin"}
    foot = {"id": "c2", "name": "Foot", "bone": "b2", "origin": [0, 0, 0],
            "size": [-4, 2, 2], "pivot": [2, 1, 1], "rotation": [0, 0, 0],
            "inflate": 0.0, "uv": None, "texture_size": None}

    bones = []
    id_to_name = {"b1": "Arm", "b2": "Leg"}
    matrix_by_name: dict = {}
    for b in (arm_bone, leg_bone):
        head, m = _build_bone(b)
        # 真实 jsonimport：edit_bone.matrix = empty.matrix_world（keep-transform
        # 子 world 含父旋转）→ 子矩阵 = 父矩阵 @ 子局部。反推用父逆左乘消掉
        # 父旋转后恢复子局部（2026-08-21 修「父旋转污染子」）。
        if b["parent"]:
            m = matrix_by_name[id_to_name[b["parent"]]] @ m
        matrix_by_name[b["name"]] = m
        bones.append(_FakeBone(b["name"],
                               parent=None if b["parent"] is None
                               else _FakeBone("Arm"),
                               head=head, matrix=m))
    cubes = []
    for c in (hand, foot):
        loc, e, verts = _build_cube(c)
        # parent_bone 是 Blender bone 名（不是 payload id）
        cubes.append(_FakeCube(c["name"], id_to_name[c["bone"]], {
            "id": c["id"],
            "origin": c["origin"], "size": c["size"], "pivot": c["pivot"],
            "rotation": c["rotation"], "inflate": c.get("inflate", 0.0),
            "uv": c["uv"], "texture_size": c["texture_size"],
            "texture": c.get("texture")}, loc, e, verts))

    out = serialize_mc_scene(_scene(_FakeArm(bones, stored={
        "blockblend_bb_bones": {
            "Arm": {"id": "b1", "pivot": [0, 8, 0], "rotation": [0, 15, 0]},
            "Leg": {"id": "b2", "pivot": [0, 4, 0], "rotation": [0, 0, -10]}}}), cubes),
        16.0)

    obones = {b["name"]: b for b in out["bones"]}
    assert obones["Arm"]["id"] == "b1", "bone id 沿用拉取 payload（增量引用命中）"
    assert obones["Leg"]["id"] == "b2"
    assert all(abs(obones["Arm"]["pivot"][i] - [0, 8, 0][i]) < 1e-6
               for i in range(3))
    assert all(abs(obones["Arm"]["rotation"][i] - [0, 15, 0][i]) < 1e-6
               for i in range(3))
    assert obones["Arm"]["parent"] == "bb_root"
    assert obones["Leg"]["parent"] == "b1", \
        "bone parent 是父 bone 的 id（resolveBone 按 id 解析，非名字）"

    ocubes = {c["name"]: c for c in out["cubes"]}
    assert ocubes["Hand"]["id"] == "c1", "cube id 沿用拉取 payload"
    assert ocubes["Foot"]["id"] == "c2"
    assert ocubes["Hand"]["bone"] == "b1", "cube.bone 是 bone id（applier 按 id 解析）"
    assert ocubes["Foot"]["bone"] == "b2"
    for key in ("origin", "size", "pivot", "rotation"):
        got = ocubes["Hand"][key]
        assert all(abs(got[i] - hand[key][i]) < 1e-6 for i in range(3)), \
            f"{key}: {got} != {hand[key]}"
    assert ocubes["Hand"]["uv"]["north"] == {"uv": [0, 0, 8, 8],
                                             "rotation": 0}
    assert ocubes["Hand"]["texture_size"] == [16, 16]
    assert ocubes["Hand"]["texture"] == "skin"
    # 负尺寸（镜像）保留
    assert all(abs(ocubes["Foot"]["size"][i] - [-4, 2, 2][i]) < 1e-6
               for i in range(3))


def test_serialize_mc_inflate_roundtrip():
    """inflate>0：顶点范围含膨胀，反推扣除后 size 复原。"""
    c = {"origin": [1, -3, 7], "size": [2, 6, 3], "pivot": [0, 5, -2],
         "rotation": [-15, 45, 10], "inflate": 0.5, "uv": None,
         "texture_size": None}
    loc, e, verts = _build_cube(c)
    cube = _FakeCube("C", "Arm", dict(c), loc, e, verts)
    out = serialize_mc_scene(_scene(
        _FakeArm([_FakeBone("Arm")], stored={"blockblend_bb_bones": {
            "Arm": {"pivot": [0, 0, 0], "rotation": [0, 0, 0]}}}),
        [cube]), 16.0)
    oc = out["cubes"][0]
    assert all(abs(oc["size"][i] - c["size"][i]) < 1e-6 for i in range(3)), \
        oc["size"]
    assert all(abs(oc["origin"][i] - c["origin"][i]) < 1e-6
               for i in range(3)), oc["origin"]


def test_serialize_mc_visibility_follows_native_hide():
    """按 H 隐藏（hide_viewport/hide_get）→ payload visibility=false。

    2026-09-03：可见性同步是核心行为，serialize_mc 从当前状态反推
    visibility（不再恒 True）；与 watcher 的 _on_vis_poll 共用 _cube_visible
    判据，按 H → 轮询置脏 → 增量只 upsert 该对象。
    """
    c = {"origin": [8, 0, 4], "size": [4, 4, 4], "pivot": [10, 2, 6],
         "rotation": [0, 0, 0], "inflate": 0.0, "uv": None,
         "texture_size": None}
    loc, e, verts = _build_cube(c)
    arm = _FakeArm([_FakeBone("Arm")], stored={"blockblend_bb_bones": {
        "Arm": {"pivot": [0, 0, 0], "rotation": [0, 0, 0]}}})

    cube = _FakeCube("C", "Arm", dict(c), loc, e, verts)
    out = serialize_mc_scene(_scene(arm, [cube]), 16.0)
    assert out["cubes"][0]["visibility"] is True, "可见对象必须同步为可见"

    # 按 H 隐藏（hide_viewport = 显示器图标）→ BB 不可见
    cube.hide_viewport = True
    out2 = serialize_mc_scene(_scene(arm, [cube]), 16.0)
    assert out2["cubes"][0]["visibility"] is False,         "隐藏对象必须同步为不可见"

    # 恢复可见 → 回到 True（不残留）
    cube.hide_viewport = False
    out3 = serialize_mc_scene(_scene(arm, [cube]), 16.0)
    assert out3["cubes"][0]["visibility"] is True


def test_serialize_mc_move_cube_reflected_in_pivot():
    """移动 cube（obj.location 变）→ payload pivot 反映（BB 端更新）。"""
    c = {"origin": [8, 0, 4], "size": [4, 4, 4], "pivot": [10, 2, 6],
         "rotation": [0, 0, 0], "inflate": 0.0, "uv": None,
         "texture_size": None}
    loc, e, verts = _build_cube(c)
    loc = (loc[0] + 0.5, loc[1], loc[2])  # BL x +0.5
    cube = _FakeCube("Hand", "Arm", dict(c), loc, e, verts)
    out = serialize_mc_scene(_scene(
        _FakeArm([_FakeBone("Arm")], stored={"blockblend_bb_bones": {
            "Arm": {"pivot": [0, 0, 0], "rotation": [0, 0, 0]}}}),
        [cube]), 16.0)
    oc = out["cubes"][0]
    # BL x 正方向 = BB 内部 x 负方向（翻 X 链路），0.5*16 = 8
    assert oc["pivot"][0] == 2.0, oc["pivot"]


def test_serialize_mc_rotate_cube_reflected_in_rotation():
    """旋转 cube（rotation_euler 变）→ payload rotation 反映。"""
    c = {"origin": [8, 0, 4], "size": [4, 4, 4], "pivot": [10, 2, 6],
         "rotation": [0, 0, 0], "inflate": 0.0, "uv": None,
         "texture_size": None}
    loc, _e, verts = _build_cube(c)
    e = (math.radians(5), 0.0, 0.0)  # 用户绕 BL x 转 5°
    cube = _FakeCube("Hand", "Arm", dict(c), loc, e, verts)
    out = serialize_mc_scene(_scene(
        _FakeArm([_FakeBone("Arm")], stored={"blockblend_bb_bones": {
            "Arm": {"pivot": [0, 0, 0], "rotation": [0, 0, 0]}}}),
        [cube]), 16.0)
    oc = out["cubes"][0]
    assert abs(oc["rotation"][0] - (-5.0)) < 1e-6, oc["rotation"]


def test_serialize_mc_edit_verts_reflected_in_size_origin():
    """编辑模式改顶点 → size/origin 反映（用户拉伸 cube）。"""
    c = {"origin": [8, 0, 4], "size": [4, 4, 4], "pivot": [10, 2, 6],
         "rotation": [0, 0, 0], "inflate": 0.0, "uv": None,
         "texture_size": None}
    loc, e, verts = _build_cube(c)
    # 沿 BL x 拉伸一个角 0.5 单位 = 8 BB 单位 → size.x 4 → 12
    verts[0] = (verts[0][0] - 0.5, verts[0][1], verts[0][2])
    cube = _FakeCube("Hand", "Arm", dict(c), loc, e, verts)
    out = serialize_mc_scene(_scene(
        _FakeArm([_FakeBone("Arm")], stored={"blockblend_bb_bones": {
            "Arm": {"pivot": [0, 0, 0], "rotation": [0, 0, 0]}}}),
        [cube]), 16.0)
    oc = out["cubes"][0]
    assert oc["size"][0] == 12.0, oc["size"]


def test_serialize_mc_scale_cube_reflected_in_size():
    """S 缩放 cube 对象（obj.scale 变）→ size 反映（顶点不变）。"""
    c = {"origin": [8, 0, 4], "size": [4, 4, 4], "pivot": [10, 2, 6],
         "rotation": [0, 0, 0], "inflate": 0.0, "uv": None,
         "texture_size": None}
    loc, e, verts = _build_cube(c)
    cube = _FakeCube("Hand", "Arm", dict(c), loc, e, verts,
                     scale=(1.0, 2.0, 1.0))
    out = serialize_mc_scene(_scene(
        _FakeArm([_FakeBone("Arm")], stored={"blockblend_bb_bones": {
            "Arm": {"pivot": [0, 0, 0], "rotation": [0, 0, 0]}}}),
        [cube]), 16.0)
    oc = out["cubes"][0]
    # BL y 轴 = 内部 z 轴：scale.y=2 → size.z ×2
    assert oc["size"][2] == 8.0, oc["size"]


def test_serialize_mc_bone_rotation_is_local():
    """bone rotation 是相对父的局部旋转——父旋转不污染子。

    回归（2026-08-21）：直接用 matrix_local（世界）旋转反推，父转 18° 时
    子 world 含父旋转 → 子也被写 18° → BB 端父子叠加持续弯曲。修复：父矩阵
    逆左乘自身（M_parent⁻¹ @ M_self）消掉父旋转，恢复子局部旋转。
    """
    arm_rot = [0, 15, 0]
    arm_head, arm_m = _build_bone({"pivot": [0, 8, 0], "rotation": arm_rot})
    leg_head = (0.0, 0.25, 0.0)
    leg_self = np.eye(4)
    leg_self[:3, 3] = leg_head  # 子自身 0 旋转（局部），只平移
    leg_m = arm_m @ leg_self  # world 含父旋转（真实 jsonimport 语义）
    arm = _FakeArm(
        bones=[_FakeBone("Arm", None, head=arm_head, matrix=arm_m),
               _FakeBone("Leg", _FakeBone("Arm"), head=leg_head,
                         matrix=leg_m)],
        stored={"blockblend_bb_bones": {
            "Arm": {"id": "b1", "pivot": [0, 8, 0], "rotation": arm_rot},
            "Leg": {"id": "b2", "pivot": [0, 4, 0],
                    "rotation": [0, 0, 0]}}})
    out = serialize_mc_scene({"objects": [arm], "name": "x"}, 16.0)
    ob = {b["name"]: b for b in out["bones"]}
    got_arm = ob["Arm"]["rotation"]
    assert all(abs(got_arm[i] - arm_rot[i]) < 1e-6 for i in range(3)), \
        f"Arm: {got_arm}"
    # Leg 自身 0 旋转：反推必须 0（不被父 15° 污染）
    got_leg = ob["Leg"]["rotation"]
    assert all(abs(got_leg[i]) < 1e-6 for i in range(3)), f"Leg: {got_leg}"


def test_serialize_mc_move_bone_reflected_in_pivot():
    """移动 bone（Edit Mode，head 变）→ bone pivot 反映。"""
    bone = {"id": "b1", "name": "Arm", "parent": None, "pivot": [0, 8, 0],
            "rotation": [0, 0, 0]}
    head, m = _build_bone(bone)
    head = (head[0] + 0.25, head[1], head[2])  # BL x +0.25 = BB x −4
    fb = _FakeBone("Arm", None, head=head, matrix=m)
    out = serialize_mc_scene(_scene(_FakeArm([fb], stored={
        "blockblend_bb_bones": {"Arm": {"pivot": [0, 8, 0],
                                        "rotation": [0, 0, 0]}}}), []),
        16.0)
    ob = {b["name"]: b for b in out["bones"]}["Arm"]
    assert ob["pivot"][0] == -4.0, ob["pivot"]


def test_serialize_mc_centered_grid_roundtrip():
    """角点原点工程（Java，centered_grid=false）反推 round-trip：对称 +8。

    F2.6（2026-08-23）：拉取时 loader 把 origin/pivot X/Z −8 居中
    （test_loader 覆盖），jsonimport 在 armature 记 blockblend_centered_grid=
    False。serialize_mc 反推必须对称 +8 回 BB 内部——否则「拉取 Java 工程 →
    编辑 → 推回」每轮整体偏移 8px（BB 角点原点 vs BL 居中），diff 恒判变化。
    """
    from blender_addon.loader import _center_offset
    # BB 内部（Java，角点原点 0..16）
    java_cube = {"origin": [0, 0, 0], "size": [16, 16, 16],
                 "pivot": [8, 8, 8], "rotation": [0, 0, 0], "inflate": 0.0,
                 "uv": None, "texture_size": None}
    java_bone_pivot = [0, 8, 0]
    # 导入后 BL 场景：坐标已居中（loader −8 X/Z），armature 带标记
    centered_cube = {"origin": _center_offset(java_cube["origin"]),
                     "size": java_cube["size"],
                     "pivot": _center_offset(java_cube["pivot"]),
                     "rotation": java_cube["rotation"], "inflate": 0.0,
                     "uv": None, "texture_size": None}
    loc, e, verts = _build_cube(centered_cube)
    cube = _FakeCube("Box", "Root", dict(centered_cube, id="c1"), loc, e,
                     verts)
    head = _mc_vec(_flip_pivot(_center_offset(java_bone_pivot)))
    m = np.eye(4)
    m[:3, 3] = head
    arm = _FakeArm(
        bones=[_FakeBone("Root", None, head=head, matrix=m)],
        stored={"blockblend_bb_bones": {
            "Root": {"id": "b1", "pivot": _center_offset(java_bone_pivot),
                     "rotation": [0, 0, 0]}},
            "blockblend_centered_grid": False})
    out = serialize_mc_scene(_scene(arm, [cube]), 16.0)
    oc = out["cubes"][0]
    assert all(abs(oc["pivot"][i] - java_cube["pivot"][i]) < 1e-6
               for i in range(3)), f"pivot 必须 +8 回 BB 内部: {oc['pivot']}"
    assert all(abs(oc["origin"][i] - java_cube["origin"][i]) < 1e-6
               for i in range(3)), f"origin 随 pivot +8: {oc['origin']}"
    assert all(abs(oc["size"][i] - java_cube["size"][i]) < 1e-6
               for i in range(3)), f"size 不受平移影响: {oc['size']}"
    ob = {b["name"]: b for b in out["bones"]}["Root"]
    assert all(abs(ob["pivot"][i] - java_bone_pivot[i]) < 1e-6
               for i in range(3)), f"bone pivot +8: {ob['pivot']}"


# ── 动画（阶段 3：pose bone，2026-08-23）──────────────────────────


class _FakeKeyframe:
    def __init__(self, frame, value, interpolation='LINEAR'):
        self.co = (float(frame), float(value))
        self.interpolation = interpolation


class _FakeFCurve:
    def __init__(self, data_path, frames, interpolation='LINEAR'):
        self.data_path = data_path
        self.array_index = 0
        self.keyframe_points = [_FakeKeyframe(f, v, interpolation)
                                for f, v in frames]


class _FakeAction:
    def __init__(self, name, fcurves, use_cyclic=False, frame_range=None,
                 anim_id=None):
        self.name = name
        self.fcurves = fcurves
        self.use_cyclic = use_cyclic
        self.frame_range = frame_range
        self._custom = {"blockblend_id": anim_id} if anim_id else {}

    def __getitem__(self, k):
        return self._custom[k]

    def __setitem__(self, k, v):
        self._custom[k] = v


class _FakeAnimData:
    def __init__(self, action):
        self.action = action
        self.action_slot = None


class _FakePoseBone:
    def __init__(self, name, parent=None, matrix=None, scale=(1.0, 1.0, 1.0)):
        self.name = name
        self.parent = parent
        self.matrix = matrix
        self.scale = tuple(float(x) for x in scale)


class _FakePose:
    def __init__(self, bones):
        self.bones = {b.name: b for b in bones}


class _FakeScene:
    """带帧切换的 fake 场景（动画测试）：frame_set 按表切 pose 矩阵。

    只存 armature 空间 rest 矩阵 + (帧, bone) → pose 矩阵；frame_set(f)
    时把每个 bone 的 matrix 切到 f 帧的 pose（无表项 = rest 静态）。
    """

    def __init__(self, arm, cubes, rest_matrices=None, frame_start=1,
                 frame_end=250, fps=24):
        self._arm = arm
        self.objects = [arm] + cubes
        self.name = "x"
        self.render = types.SimpleNamespace(fps=fps)
        self.frame_start = frame_start
        self.frame_end = frame_end
        self.frame_current = 1
        # rest = pose bone 构造时的静态矩阵（与 armature 空间 rest 一致）
        if rest_matrices is None:
            rest_matrices = {b.name: b.matrix for b in arm.pose.bones.values()}
        self._rest = dict(rest_matrices or {})
        self._pose_at = {}

    def set_pose(self, frame, bname, matrix):
        self._pose_at[(int(frame), bname)] = matrix

    def frame_set(self, f):
        f = int(f)
        self.frame_current = f
        for bname, rest_m in self._rest.items():
            self._arm.pose.bones[bname].matrix = \
                self._pose_at.get((f, bname), rest_m)


def _pose_world(rot_deg, head, parent_world):
    """BB 内部度（相对父局部）→ armature 空间 pose 矩阵（jsonimport 约定）。"""
    rot_geo = _flip_rotation(rot_deg)
    e = (math.radians(rot_geo[0]), math.radians(rot_geo[2]),
         -math.radians(rot_geo[1]))
    m = np.eye(4)
    m[:3, :3] = _euler_xzy_matrix(e)
    m[:3, 3] = head
    return parent_world @ m


def _anim_scene(arm, cubes=None, **kw):
    return _FakeScene(arm, cubes or [], **kw)


def test_serialize_mc_pose_rotation_delta_and_parent_isolation():
    """pose rotation delta 反推：相对 rest 的增量，父动画不污染子。

    F3（2026-08-23）：Arm rest [0,15,0]，pose 帧 30 转 [0,25,0] → delta
    [0,10,0]；Leg 自身不动但父 Arm 也动画 → Leg delta 必须 0（M_parent⁻¹
    @ M_self 相消，与几何反推同式）。
    """
    arm_head, arm_m = _build_bone({"pivot": [0, 8, 0], "rotation": [0, 15, 0]})
    leg_head, leg_m = _build_bone({"pivot": [0, 4, 0], "rotation": [0, 0, 10]})
    leg_rest_world = arm_m @ leg_m
    action = _FakeAction("Walk", [
        _FakeFCurve('pose.bones["Arm"].rotation_euler', [(1, 0), (30, 0)]),
        _FakeFCurve('pose.bones["Leg"].rotation_euler', [(1, 0), (30, 0)]),
    ], use_cyclic=True, anim_id="a1")
    pb_arm = _FakePoseBone("Arm", None, matrix=arm_m)
    arm = _FakeArm(
        bones=[_FakeBone("Arm", None, head=arm_head, matrix=arm_m),
               _FakeBone("Leg", _FakeBone("Arm"), head=leg_head,
                         matrix=leg_rest_world)],
        stored={"blockblend_bb_bones": {
            "Arm": {"id": "b1", "pivot": [0, 8, 0], "rotation": [0, 15, 0]},
            "Leg": {"id": "b2", "pivot": [0, 4, 0], "rotation": [0, 0, 10]}}},
        pose_bones=[
            pb_arm,
            _FakePoseBone("Leg", pb_arm, matrix=leg_rest_world),
        ],
        animation_data=_FakeAnimData(action))
    scene = _anim_scene(arm)
    # Arm pose：内部 [0,25,0]（相对 rest [0,15,0] 的 delta [0,10,0]）
    arm_pose_world = _pose_world([0, 25, 0], arm_head, np.eye(4))
    scene.set_pose(30, "Arm", arm_pose_world)
    # Leg pose：自身 rel 不变（leg_m），仅父 pose 作用 → world = 父pose @ own
    scene.set_pose(30, "Leg", arm_pose_world @ leg_m)
    out = serialize_mc_scene(scene, 16.0)
    assert len(out["animations"]) == 1
    anim = out["animations"][0]
    assert anim["id"] == "a1" and anim["name"] == "Walk"
    assert anim["loop"] == "loop", "use_cyclic → loop"
    assert anim["fps"] == 24
    bones = anim["bones"]
    assert set(bones.keys()) == {"b1", "b2"}, "bone id 与几何一致（透传 id）"
    # Arm: 帧 1 = rest → delta 0；帧 30 = +10°（内部 Y）
    rot = {kf["time"]: kf["value"] for kf in bones["b1"]["rotation"]}
    assert all(abs(rot[0.0][i]) < 1e-6 for i in range(3)), rot[0.0]
    d30 = rot[1.2083]
    assert abs(d30[0]) < 1e-6 and abs(d30[1] - 10.0) < 1e-6 \
        and abs(d30[2]) < 1e-6, f"Arm delta: {d30}"
    # Leg: 父动画不污染 → delta 恒 0
    lrot = {kf["time"]: kf["value"] for kf in bones["b2"]["rotation"]}
    assert all(abs(lrot[1.2083][i]) < 1e-6 for i in range(3)), \
        f"Leg delta 必须 0（父 pose 相消）: {lrot[1.2083]}"


def test_serialize_mc_pose_quaternion_fcurves_map_to_rotation():
    """rotation_quaternion 通道必须进 rotation（骨骼默认四元数，I 插的是 quat）。

    用户导出 ArmatureAction 只有 position/scale 恒等、无 rotation：quat
    fcurve 被旧 regex 丢掉，再叠加未求值 pose → 全 rest。
    """
    arm_head, arm_m = _build_bone({"pivot": [0, 8, 0], "rotation": [0, 0, 0]})
    action = _FakeAction("Walk", [
        _FakeFCurve('pose.bones["Arm"].rotation_quaternion',
                    [(1, 0), (30, 0)]),
    ], anim_id="aq")
    arm = _FakeArm(
        bones=[_FakeBone("Arm", None, head=arm_head, matrix=arm_m)],
        stored={"blockblend_bb_bones": {
            "Arm": {"id": "b1", "pivot": [0, 8, 0], "rotation": [0, 0, 0]}}},
        pose_bones=[_FakePoseBone("Arm", None, matrix=arm_m)],
        animation_data=_FakeAnimData(action))
    scene = _anim_scene(arm)
    arm_pose = _pose_world([0, 25, 0], arm_head, np.eye(4))
    scene.set_pose(30, "Arm", arm_pose)
    out = serialize_mc_scene(scene, 16.0)
    rot = out["animations"][0]["bones"]["b1"]["rotation"]
    assert len(rot) == 30  # Quaternion interpolation baked at scene-frame resolution
    d30 = {kf["time"]: kf["value"] for kf in rot}[1.2083]
    assert abs(d30[1] - 25.0) < 1e-6, f"quat 通道必须采到旋转 delta: {d30}"


def test_serialize_mc_pose_position_and_scale_delta():
    """position/scale delta：相对 rest 的差 / 相对 1 的比值（swap 内部序）。"""
    arm_head, arm_m = _build_bone({"pivot": [0, 8, 0], "rotation": [0, 0, 0]})
    action = _FakeAction("Move", [
        _FakeFCurve('pose.bones["Arm"].location', [(1, 0), (20, 0)]),
        _FakeFCurve('pose.bones["Arm"].scale', [(1, 1), (20, 1)]),
    ], anim_id="a2")
    arm = _FakeArm(
        bones=[_FakeBone("Arm", None, head=arm_head, matrix=arm_m)],
        stored={"blockblend_bb_bones": {
            "Arm": {"id": "b1", "pivot": [0, 8, 0], "rotation": [0, 0, 0]}}},
        pose_bones=[_FakePoseBone("Arm", None, matrix=arm_m)],
        animation_data=_FakeAnimData(action))
    scene = _anim_scene(arm, frame_end=120, fps=30)
    # pose 帧 20：head 移到 BL (0.25, 0.5, 0)（= 内部 pivot [−4, 8, 0]?），
    # scale (1, 2, 1)（BL y 翻倍 = 内部 z ×2）
    head20 = (0.25, 0.5, 0.0)
    m20 = np.eye(4)
    m20[:3, 3] = head20
    scene.set_pose(20, "Arm", m20)
    scene._arm.pose.bones["Arm"].scale = (1.0, 2.0, 1.0)
    out = serialize_mc_scene(scene, 16.0)
    anim = out["animations"][0]
    bones = anim["bones"]["b1"]
    # position delta：pivot(20) − rest pivot。rest pivot [0,8,0]；
    # head20 = (0.25,0.5,0) → _pivot_from_bl = (−4, 0, 8) → delta (−4,−8,8)
    pos = {kf["time"]: kf["value"] for kf in bones["position"]}
    d = pos[round(19 / 30, 4)]
    assert all(abs(d[i] - [-4, -8, 8][i]) < 1e-6 for i in range(3)), f"pos: {d}"
    # scale delta：swap [sx, sz, sy] = [1, 1, 2]
    scl = {kf["time"]: kf["value"] for kf in bones["scale"]}
    assert all(abs(scl[round(19 / 30, 4)][i] - [1, 1, 2][i]) < 1e-6
               for i in range(3)), f"scale: {scl}"


def test_serialize_mc_pose_interpolation_maps_constant_to_step():
    """插值映射 CONSTANT → step；时间 = (frame−1)/fps 秒。"""
    arm_head, arm_m = _build_bone({"pivot": [0, 8, 0], "rotation": [0, 0, 0]})
    action = _FakeAction("Walk", [
        _FakeFCurve('pose.bones["Arm"].rotation_euler', [(10, 0), (20, 0)],
                    interpolation='CONSTANT'),
    ], anim_id="a3")
    arm = _FakeArm(
        bones=[_FakeBone("Arm", None, head=arm_head, matrix=arm_m)],
        stored={"blockblend_bb_bones": {
            "Arm": {"id": "b1", "pivot": [0, 8, 0], "rotation": [0, 0, 0]}}},
        pose_bones=[_FakePoseBone("Arm", None, matrix=arm_m)],
        animation_data=_FakeAnimData(action))
    scene = _anim_scene(arm, frame_start=5, fps=24)
    kfs = serialize_mc_scene(scene, 16.0)["animations"][0]["bones"]["b1"]["rotation"]
    assert kfs[0]["interpolation"] == "step", "CONSTANT → step"
    assert abs(kfs[0]["time"] - round(9 / 24, 4)) < 1e-9, kfs[0]
    assert abs(kfs[1]["time"] - round(19 / 24, 4)) < 1e-9, kfs[1]


def test_serialize_mc_pose_time_is_mcblend_frame_to_t():
    """秒 = (frame−1)/场景 fps，不必 24fps；length=(frame_end−1)/fps。

    mcblend frame_to_t：30fps 帧 31 = 1.0s。frame_start 不进换算。
    """
    arm_head, arm_m = _build_bone({"pivot": [0, 8, 0], "rotation": [0, 0, 0]})
    action = _FakeAction("Walk", [
        _FakeFCurve('pose.bones["Arm"].rotation_euler', [(1, 0), (31, 0)]),
    ], anim_id="t1")
    arm = _FakeArm(
        bones=[_FakeBone("Arm", None, head=arm_head, matrix=arm_m)],
        stored={"blockblend_bb_bones": {
            "Arm": {"id": "b1", "pivot": [0, 8, 0], "rotation": [0, 0, 0]}}},
        pose_bones=[_FakePoseBone("Arm", None, matrix=arm_m)],
        animation_data=_FakeAnimData(action))
    scene = _anim_scene(arm, frame_start=10, frame_end=250, fps=30)
    out = serialize_mc_scene(scene, 16.0)
    anim = out["animations"][0]
    times = [kf["time"] for kf in anim["bones"]["b1"]["rotation"]]
    assert times[0] == 0.0, times
    assert abs(times[1] - 1.0) < 1e-9, times
    assert abs(anim["length"] - 249.0 / 30.0) < 1e-4, anim["length"]
    assert anim["fps"] == 30.0


def test_serialize_mc_pose_animation_lazy_cache():
    """懒算：anim_dirty=False 且绑定结构不变 → 复用上次输出（不采样）。"""
    arm_head, arm_m = _build_bone({"pivot": [0, 8, 0], "rotation": [0, 0, 0]})
    action = _FakeAction("Walk", [
        _FakeFCurve('pose.bones["Arm"].rotation_euler', [(1, 0), (30, 0)]),
    ], anim_id="a4")
    arm = _FakeArm(
        bones=[_FakeBone("Arm", None, head=arm_head, matrix=arm_m)],
        stored={"blockblend_bb_bones": {
            "Arm": {"id": "b1", "pivot": [0, 8, 0], "rotation": [0, 0, 0]}}},
        pose_bones=[_FakePoseBone("Arm", None, matrix=arm_m)],
        animation_data=_FakeAnimData(action))
    scene = _anim_scene(arm)
    scene.set_pose(30, "Arm", _pose_world([0, 10, 0], arm_head, np.eye(4)))
    out1 = serialize_mc_scene(scene, 16.0, anim_dirty=True)
    d1 = out1["animations"][0]["bones"]["b1"]["rotation"][1]["value"]
    assert abs(d1[1] - 10.0) < 1e-6
    # 结构不变（帧集/data_path 同），anim_dirty=False → 复用，即使 pose 变了
    scene.set_pose(30, "Arm", _pose_world([0, 99, 0], arm_head, np.eye(4)))
    out2 = serialize_mc_scene(scene, 16.0, anim_dirty=False)
    d2 = out2["animations"][0]["bones"]["b1"]["rotation"][1]["value"]
    assert abs(d2[1] - 10.0) < 1e-6, "懒算复用旧结果（几何编辑不重算动画）"
    # anim_dirty=True → 重算，反映新 pose
    out3 = serialize_mc_scene(scene, 16.0, anim_dirty=True)
    d3 = out3["animations"][0]["bones"]["b1"]["rotation"][1]["value"]
    assert abs(d3[1] - 99.0) < 1e-6, "标脏后重算"


def test_serialize_mc_pose_animation_skips_unknown_bone_and_counts_mesh():
    """未同步 bone 的通道跳过；mesh 挂 action 计数 ignored（面板警告）。"""
    arm_head, arm_m = _build_bone({"pivot": [0, 8, 0], "rotation": [0, 0, 0]})
    action = _FakeAction("Walk", [
        _FakeFCurve('pose.bones["Arm"].rotation_euler', [(1, 0), (30, 0)]),
        _FakeFCurve('pose.bones["Custom"].rotation_euler', [(1, 0), (30, 0)]),
    ], anim_id="a5")
    arm = _FakeArm(
        bones=[_FakeBone("Arm", None, head=arm_head, matrix=arm_m),
               _FakeBone("Custom", None)],
        stored={"blockblend_bb_bones": {
            "Arm": {"id": "b1", "pivot": [0, 8, 0], "rotation": [0, 0, 0]}}},
        pose_bones=[_FakePoseBone("Arm", None, matrix=arm_m),
                    _FakePoseBone("Custom", None, matrix=np.eye(4))],
        animation_data=_FakeAnimData(action))
    mesh = _FakeCube("M", "Arm", {"id": "c1"}, (0, 0, 0), (0, 0, 0), [],
                     rotation_mode='XZY')
    mesh.animation_data = _FakeAnimData(_FakeAction("MeshAnim", []))
    scene = _anim_scene(arm, [mesh])
    payload, ignored = serialize_mc_scene(scene, 16.0, return_ignored=True)
    assert ignored == 1, "mesh 挂 action → 警告计数"
    bones = payload["animations"][0]["bones"]
    assert set(bones.keys()) == {"b1"}, \
        f"未同步 bone（Custom）的通道必须跳过: {list(bones.keys())}"


def test_serialize_mc_pose_animation_no_action():
    """无 action → animations 空 + ignored 0（几何照常）。"""
    arm_head, arm_m = _build_bone({"pivot": [0, 8, 0], "rotation": [0, 0, 0]})
    arm = _FakeArm(
        bones=[_FakeBone("Arm", None, head=arm_head, matrix=arm_m)],
        stored={"blockblend_bb_bones": {
            "Arm": {"id": "b1", "pivot": [0, 8, 0], "rotation": [0, 0, 0]}}},
        pose_bones=[_FakePoseBone("Arm", None, matrix=arm_m)])
    out = serialize_mc_scene(_anim_scene(arm), 16.0)
    assert out["animations"] == []


def test_pose_position_delta_is_parent_space():
    """position delta 是**父空间**位移——父旋转不产生子 position。

    回归（2026-08-23 用户实测「转父骨骼子 cube 跟着飘」）：绝对 head 差
    会把父旋转造成的世界位移当子自身移动。父空间差：子局部没动 → 0。
    """
    arm_head, arm_m = _build_bone({"pivot": [0, 8, 0], "rotation": [0, 0, 0]})
    leg_head, leg_m = _build_bone({"pivot": [0, 4, 0], "rotation": [0, 0, 0]})
    leg_rest_world = arm_m @ leg_m
    pb_arm = _FakePoseBone("Arm", None, matrix=arm_m)
    arm = _FakeArm(
        bones=[_FakeBone("Arm", None, head=arm_head, matrix=arm_m),
               _FakeBone("Leg", _FakeBone("Arm"), head=leg_head,
                         matrix=leg_rest_world)],
        stored={"blockblend_bb_bones": {
            "Arm": {"id": "b1", "pivot": [0, 8, 0], "rotation": [0, 0, 0]},
            "Leg": {"id": "b2", "pivot": [0, 4, 0], "rotation": [0, 0, 0]}}},
        pose_bones=[pb_arm,
                    _FakePoseBone("Leg", pb_arm, matrix=leg_rest_world)])
    scene = _anim_scene(arm)
    # 转父（Arm）30°，Leg 自身不动 → Leg position delta 必须 0
    arm_pose = _pose_world([0, 30, 0], arm_head, np.eye(4))
    scene.set_pose(30, "Arm", arm_pose)
    scene.set_pose(30, "Leg", arm_pose @ leg_m)
    scene.frame_set(30)
    out = serialize_pose_preview(scene, 16.0)
    assert out is not None
    bones = out["bones"]
    assert set(bones.keys()) == {"b1"}, \
        f"父旋转只应发 b1（Leg position delta 必须 0 不触发）: {list(bones.keys())}"
    d = bones["b1"]["rotation"]
    assert abs(d[1] - 30.0) < 1e-6, f"Arm delta: {d}"
    # Leg 自身移动（父空间 head 局部 BL x +0.25）→ 非 0，正常检测
    leg_m2 = leg_m.copy()
    leg_m2[0][3] += 0.25
    scene.set_pose(30, "Leg", arm_pose @ leg_m2)
    scene.frame_set(30)  # 刷新 pose bone matrix（fake 语义）
    out2 = serialize_pose_preview(scene, 16.0)
    bones2 = out2["bones"]
    assert "b2" in bones2, "Leg 自身移动必须触发"
    assert abs(bones2["b2"]["position"][0] - (-4.0)) < 1e-6, \
        f"Leg 自身移动 position delta（BL x +0.25 = BB x −4）: {bones2['b2']['position']}"


def test_pose_preview_zero_reset_after_esc():
    """ESC/复位（delta 全 0）→ 发送归零让 BB 恢复（2026-08-23 用户实测）。

    回归：旧逻辑全 0 返回 None 不发送 → BB 保持最后一次非 0 姿势。
    现在：上次发过非 0 → 全 0 时发归零 payload；连续全 0 不再发。
    """
    arm_head, arm_m = _build_bone({"pivot": [0, 8, 0], "rotation": [0, 0, 0]})
    arm = _FakeArm(
        bones=[_FakeBone("Arm", None, head=arm_head, matrix=arm_m)],
        stored={"blockblend_bb_bones": {
            "Arm": {"id": "b1", "pivot": [0, 8, 0], "rotation": [0, 0, 0]}}},
        pose_bones=[_FakePoseBone("Arm", None, matrix=arm_m)])
    scene = _anim_scene(arm)
    # 1) 转 arm 30° → 发送非 0
    scene.set_pose(30, "Arm", _pose_world([0, 30, 0], arm_head, np.eye(4)))
    scene.frame_set(30)
    out = serialize_pose_preview(scene, 16.0)
    assert out is not None and set(out["bones"].keys()) == {"b1"}
    # 2) ESC 复位（rest）→ 发送归零（rotation [0,0,0]，BB 恢复 rest）
    scene.set_pose(30, "Arm", arm_m)
    scene.frame_set(30)
    out2 = serialize_pose_preview(scene, 16.0)
    assert out2 is not None, "ESC 复位必须发送归零（BB 恢复 rest）"
    assert out2["bones"]["b1"]["rotation"] == [0.0, 0.0, 0.0]
    assert out2["bones"]["b1"]["position"] == [0.0, 0.0, 0.0]
    # 3) 再次全 0 → 无变化不发送
    out3 = serialize_pose_preview(scene, 16.0)
    assert out3 is None, "连续全 0 不再发送"


def test_pose_preview_partial_reset():
    """部分复位（A 回 0、B 仍非 0）→ A 发归零、B 保持（操作粒度 + 归零）。"""
    arm_head, arm_m = _build_bone({"pivot": [0, 8, 0], "rotation": [0, 0, 0]})
    leg_head, leg_m = _build_bone({"pivot": [0, 4, 0], "rotation": [0, 0, 0]})
    leg_rest_world = arm_m @ leg_m
    pb_arm = _FakePoseBone("Arm", None, matrix=arm_m)
    arm = _FakeArm(
        bones=[_FakeBone("Arm", None, head=arm_head, matrix=arm_m),
               _FakeBone("Leg", _FakeBone("Arm"), head=leg_head,
                         matrix=leg_rest_world)],
        stored={"blockblend_bb_bones": {
            "Arm": {"id": "b1", "pivot": [0, 8, 0], "rotation": [0, 0, 0]},
            "Leg": {"id": "b2", "pivot": [0, 4, 0], "rotation": [0, 0, 0]}}},
        pose_bones=[pb_arm,
                    _FakePoseBone("Leg", pb_arm, matrix=leg_rest_world)])
    scene = _anim_scene(arm)
    # 转 Arm 30° + Leg 自身移动 → b1 + b2 都发
    arm_pose = _pose_world([0, 30, 0], arm_head, np.eye(4))
    leg_m2 = leg_m.copy()
    leg_m2[0][3] += 0.25
    scene.set_pose(30, "Arm", arm_pose)
    scene.set_pose(30, "Leg", arm_pose @ leg_m2)
    scene.frame_set(30)
    out = serialize_pose_preview(scene, 16.0)
    assert set(out["bones"].keys()) == {"b1", "b2"}
    # 复位 Arm（回 rest），Leg 世界随父联动、自身移动保持
    # （真实 Blender：Leg 挂 Arm 下，父复位时世界自动跟随）
    scene.set_pose(30, "Arm", arm_m)
    scene.set_pose(30, "Leg", arm_m @ leg_m2)
    scene.frame_set(30)
    out2 = serialize_pose_preview(scene, 16.0)
    bones2 = out2["bones"]
    assert set(bones2.keys()) == {"b1", "b2"}
    assert bones2["b1"]["rotation"] == [0.0, 0.0, 0.0], \
        f"复位的 Arm 必须发归零: {bones2['b1']}"
    assert abs(bones2["b2"]["position"][0] - (-4.0)) < 1e-6, \
        f"Leg 保持非 0: {bones2['b2']}"


def test_serialize_pose_preview_delta():
    """不插帧的 pose 移动 → 当前帧 delta（无 action 也能同步，纯预览）。

    2026-08-23（BL Pose 操作同步）：serialize_pose_preview 不依赖
    action/keyframe——Pose Mode 摆动骨骼（不插帧）→ BB 动画模式纯预览。
    """
    arm_head, arm_m = _build_bone({"pivot": [0, 8, 0], "rotation": [0, 15, 0]})
    arm = _FakeArm(
        bones=[_FakeBone("Arm", None, head=arm_head, matrix=arm_m)],
        stored={"blockblend_bb_bones": {
            "Arm": {"id": "b1", "pivot": [0, 8, 0], "rotation": [0, 15, 0]}}},
        pose_bones=[_FakePoseBone("Arm", None, matrix=arm_m)])
    # 无 animation_data/action：预览与 keyframe 无关
    scene = _anim_scene(arm)
    scene.set_pose(30, "Arm", _pose_world([0, 25, 0], arm_head, np.eye(4)))
    scene.frame_set(30)
    out = serialize_pose_preview(scene, 16.0)
    assert out is not None
    assert out["frame"] == 30
    assert out["time"] == round(29 / 24, 4), "BL 当前帧驱动（frame 模式）"
    d = out["bones"]["b1"]["rotation"]
    assert abs(d[1] - 10.0) < 1e-6, f"rotation delta（25−15）: {d}"
    assert all(abs(d[i]) < 1e-6 for i in (0, 2))
    assert "position" in out["bones"]["b1"]
    assert "scale" in out["bones"]["b1"]
    assert out["bones"]["b1"]["scale"] == [1.0, 1.0, 1.0]


def test_serialize_pose_preview_no_armature():
    """无 armature → None（不发送）。"""
    assert serialize_pose_preview({"objects": [], "name": "x"}, 16.0) is None


def test_serialize_pose_preview_skips_unknown_bone():
    """未同步 bone 不进 pose 预览（bone_id_by_name 过滤）。"""
    arm_head, arm_m = _build_bone({"pivot": [0, 8, 0], "rotation": [0, 0, 0]})
    arm = _FakeArm(
        bones=[_FakeBone("Arm", None, head=arm_head, matrix=arm_m),
               _FakeBone("Custom", None)],
        stored={"blockblend_bb_bones": {
            "Arm": {"id": "b1", "pivot": [0, 8, 0], "rotation": [0, 0, 0]}}},
        pose_bones=[_FakePoseBone("Arm", None, matrix=arm_m),
                    _FakePoseBone("Custom", None, matrix=np.eye(4))])
    scene = _anim_scene(arm)
    # 转 arm（非 0 delta）→ 只发 b1；Custom 即使转也不发（未同步）
    scene.set_pose(30, "Arm", _pose_world([0, 10, 0], arm_head, np.eye(4)))
    scene.set_pose(30, "Custom", _pose_world([0, 99, 0], (0, 0, 0), np.eye(4)))
    scene.frame_set(30)
    out = serialize_pose_preview(scene, 16.0)
    assert out is not None
    assert set(out["bones"].keys()) == {"b1"}, \
        f"未同步 bone（Custom）必须跳过: {list(out['bones'].keys())}"


def test_serialize_pose_preview_all_zero_returns_none():
    """全 0（无变化）→ None 不发送（操作粒度：子节点 delta=0 不触发）。"""
    arm_head, arm_m = _build_bone({"pivot": [0, 8, 0], "rotation": [0, 0, 0]})
    arm = _FakeArm(
        bones=[_FakeBone("Arm", None, head=arm_head, matrix=arm_m)],
        stored={"blockblend_bb_bones": {
            "Arm": {"id": "b1", "pivot": [0, 8, 0], "rotation": [0, 0, 0]}}},
        pose_bones=[_FakePoseBone("Arm", None, matrix=arm_m)])
    out = serialize_pose_preview(_anim_scene(arm), 16.0)
    assert out is None, "全 0（未操作）→ 不发送，BB 端不碰任何 bone"


def test_serialize_pose_preview_float_noise_is_zero():
    """float32 噪声级 delta（~1e-7）→ 视为 0 不发送（空场景不刷屏）。

    回归（2026-08-23 用户实测「BL 无内容时同步刷屏」）：静止 armature 的
    evaluated pose 与 rest 同值也有 ~1e-7 浮点噪声（position 偏差实测
    1.19e-07/1.60e-07/5.96e-08），旧 1e-9 阈值把 3 个噪声 bone 当「变化」→
    每 50ms 发一次 pose 预览 + 回声日志。_POSE_DELTA_EPS=1e-6 相对阈值吞掉。
    """
    arm_head, arm_m = _build_bone({"pivot": [0, 8, 0], "rotation": [0, 0, 0]})
    arm = _FakeArm(
        bones=[_FakeBone("Arm", None, head=arm_head, matrix=arm_m)],
        stored={"blockblend_bb_bones": {
            "Arm": {"id": "b1", "pivot": [0, 8, 0], "rotation": [0, 0, 0]}}},
        pose_bones=[_FakePoseBone("Arm", None, matrix=arm_m)])
    scene = _anim_scene(arm)
    # 模拟 evaluated pose 的 float32 噪声：head 平移 1e-8（BL 单位）→
    # BB 内部 1.6e-7（实测噪声 1.19e-07/1.60e-07/5.96e-08 同级）
    noisy = arm_m.copy()
    noisy[0][3] += 1e-8
    scene.set_pose(30, "Arm", noisy)
    scene.frame_set(30)
    out = serialize_pose_preview(scene, 16.0)
    assert out is None, f"噪声级 delta 必须视为 0（否则空场景每 50ms 刷屏）: {out}"


def test_serialize_pose_preview_small_real_move_detected():
    """真实微移（0.01 BL 单位）必须检测到——阈值只吞 float32 噪声。"""
    arm_head, arm_m = _build_bone({"pivot": [0, 8, 0], "rotation": [0, 0, 0]})
    arm = _FakeArm(
        bones=[_FakeBone("Arm", None, head=arm_head, matrix=arm_m)],
        stored={"blockblend_bb_bones": {
            "Arm": {"id": "b1", "pivot": [0, 8, 0], "rotation": [0, 0, 0]}}},
        pose_bones=[_FakePoseBone("Arm", None, matrix=arm_m)])
    scene = _anim_scene(arm)
    moved = arm_m.copy()
    moved[0][3] += 0.01
    scene.set_pose(30, "Arm", moved)
    scene.frame_set(30)
    out = serialize_pose_preview(scene, 16.0)
    assert out is not None, "0.01 单位微移必须触发（pose 预览）"
    assert abs(out["bones"]["b1"]["position"][0] - (-0.16)) < 1e-6, \
        f"0.01 BL 单位 = BB 内部 0.16（×16 翻 X）: {out['bones']['b1']}"


def test_serialize_mc_rotation_mode_not_xzy_falls_back():
    """rotation_mode 非 'XZY'（用户手改/旧对象）→ rotation 回退存值。"""
    c = {"origin": [8, 0, 4], "size": [4, 4, 4], "pivot": [10, 2, 6],
         "rotation": [0, 0, 0], "inflate": 0.0, "uv": None,
         "texture_size": None}
    loc, _e, verts = _build_cube(c)
    cube = _FakeCube("Hand", "Arm", dict(c), loc, (0.3, 0.0, 0.0), verts,
                     rotation_mode='XYZ')
    out = serialize_mc_scene(_scene(
        _FakeArm([_FakeBone("Arm")], stored={"blockblend_bb_bones": {
            "Arm": {"pivot": [0, 0, 0], "rotation": [0, 0, 0]}}}),
        [cube]), 16.0)
    assert out["cubes"][0]["rotation"] == [0, 0, 0]


def test_serialize_mc_cube_reparent_roundtrip():
    """BB 重挂 cube 到另一 bone → 拉取 → 推回：bone 换新父 id、局部值原样。

    BB 端拖拽重挂（moveOutlinerSelectionTo 的 adjust_position 补偿）后，
    payload cube 的 pivot/origin/rotation 已是**新父 bone 空间**的值（世界
    姿态不变，仅表示换父）。BL 端 jsonimport 按新父构建（parent_bone = 新父
    名），serialize_mc 读 parent_bone 反推——必须原样回到新父空间
    （bone = 新父 id、pivot 等与新父下构建互逆），BB 端 diff 才判定「无
    变化」。否则「BB 重挂 → 拉取 → 推回」每轮都因换父表示被当更新重写，
    重挂后任何 BL 编辑都会把 cube 在新旧父之间来回拖（D1 F1.3 对账）。
    """
    # BB 重挂后的 payload：cube 从 b1（Arm）换到 b2（Leg），值是 Leg 空间
    reparented = {"id": "c1", "name": "Hand", "bone": "b2",
                  "origin": [5, -3, 2], "size": [4, 4, 4],
                  "pivot": [7, -1, 4], "rotation": [-5, 12, 3],
                  "inflate": 0.0, "uv": None, "texture_size": None}
    # jsonimport 构建：parent_bone 是 bone **名**（不是 payload id）
    loc, e, verts = _build_cube(reparented)
    cube = _FakeCube("Hand", "Leg", dict(reparented), loc, e, verts)
    out = serialize_mc_scene(_scene(_FakeArm(
        bones=[_FakeBone("Leg")],
        stored={"blockblend_bb_bones": {
            "Leg": {"id": "b2", "pivot": [0, 4, 0],
                    "rotation": [0, 0, -10]}}}),
        [cube]), 16.0)
    oc = out["cubes"][0]
    assert oc["bone"] == "b2", \
        f"重挂后 cube.bone 必须是新父 id（resolveBone 按 id 解析）: {oc['bone']}"
    for key in ("origin", "size", "pivot", "rotation"):
        got, want = oc[key], reparented[key]
        assert all(abs(got[i] - want[i]) < 1e-6 for i in range(3)), \
            f"重挂后 {key} 必须原样（新父空间）: {got} != {want}"


def test_serialize_mc_bone_reparent_roundtrip():
    """BB 重挂 bone 到另一父 → 拉取 → 推回：parent 是新父 id、rotation 相对新父。

    Leg 从 Arm 下重挂到 Torso 下（BB moveOutlinerSelectionTo 补偿：世界姿态
    不变、rotation 改为相对 Torso）。BL 端 edit_bone.matrix = empty.matrix_world
    （world 含新父旋转），反推必须用**新父**矩阵逆左乘（M_torso⁻¹ @ M_self）
    恢复 Leg 自身局部旋转——用旧父/世界矩阵会把 Torso 的 −5° 当成 Leg 的
    旋转写回，BB 端父子叠加持续弯曲（2026-08-21「left arm z-18」同源 bug 的
    reparent 变体，D1 F1.3）。
    """
    arm_rot = [0, 15, 0]
    torso_rot = [0, -5, 0]
    leg_rot = [0, 0, 10]
    arm_head, arm_m = _build_bone({"pivot": [0, 8, 0], "rotation": arm_rot})
    torso_head, torso_m = _build_bone({"pivot": [0, 12, 0],
                                       "rotation": torso_rot})
    leg_head, leg_m = _build_bone({"pivot": [0, 4, 0], "rotation": leg_rot})
    # 真实 jsonimport：edit_bone.matrix = empty.matrix_world → world 含新父旋转
    keep_inverse = np.eye(4)
    keep_inverse[:3, 3] = -np.array(torso_head)
    leg_world = torso_m @ keep_inverse @ leg_m
    arm = _FakeArm(
        bones=[_FakeBone("Arm", None, head=arm_head, matrix=arm_m),
               _FakeBone("Torso", None, head=torso_head, matrix=torso_m),
               _FakeBone("Leg", _FakeBone("Torso"), head=leg_head,
                         matrix=leg_world)],
        stored={"blockblend_bb_bones": {
            "Arm": {"id": "b1", "pivot": [0, 8, 0], "rotation": arm_rot},
            "Torso": {"id": "b3", "pivot": [0, 12, 0], "rotation": torso_rot},
            "Leg": {"id": "b2", "pivot": [0, 4, 0], "rotation": leg_rot}}})
    out = serialize_mc_scene({"objects": [arm], "name": "x"}, 16.0)
    ob = {b["name"]: b for b in out["bones"]}
    assert ob["Leg"]["parent"] == "b3", \
        f"重挂后 bone parent 必须是新父 id: {ob['Leg']['parent']}"
    got = ob["Leg"]["rotation"]
    assert all(abs(got[i] - leg_rot[i]) < 1e-6 for i in range(3)), \
        f"Leg rotation 必须相对新父 Torso（不被 −5° 污染）: {got}"
    got_p = ob["Leg"]["pivot"]
    assert all(abs(got_p[i] - [0, 4, 0][i]) < 1e-6 for i in range(3)), \
        f"bone pivot 是绝对模型坐标，重挂不变: {got_p}"


def test_serialize_mc_anim_loop_priority():
    """动画 loop：action 自定义属性 blockblend_loop(once/loop/hold) 优先，
    缺省回落 use_cyclic。hold 随同步发给 BB（面板写入 > 旧 use_cyclic）。"""
    from blender_addon.serialize_mc import _anim_loop
    # hold（动画管理面板写入）优先于 use_cyclic
    a = _FakeAction("A", [], use_cyclic=False)
    a["blockblend_loop"] = "hold"
    assert _anim_loop(a) == "hold"
    # once 显式覆盖旧 use_cyclic=True 环路
    b = _FakeAction("B", [], use_cyclic=True)
    b["blockblend_loop"] = "once"
    assert _anim_loop(b) == "once"
    # loop 显式
    c = _FakeAction("C", [], use_cyclic=False)
    c["blockblend_loop"] = "loop"
    assert _anim_loop(c) == "loop"
    # 无面板属性 → 回落 use_cyclic
    assert _anim_loop(_FakeAction("D", [], use_cyclic=True)) == "loop"
    assert _anim_loop(_FakeAction("E", [], use_cyclic=False)) == "once"
    assert _anim_loop(_FakeAction("F", [])) == "once"


def test_bone_tail_offset_uses_length_and_relative_parent():
    from types import SimpleNamespace
    from blender_addon.serialize_mc import bone_tail_offset, BONE_TAIL_LENGTH

    b_norm = SimpleNamespace(name="Norm", length=1.25, use_relative_parent=False)
    b_rel = SimpleNamespace(name="Rel", length=1.25, use_relative_parent=True)
    b_ht = SimpleNamespace(name="HT", head=(0, 0, 0), tail=(0, 0.75, 0), use_relative_parent=False)
    arm = SimpleNamespace(data=SimpleNamespace(bones=[b_norm, b_rel, b_ht]))
    assert abs(bone_tail_offset(arm, "Norm") - 1.25) < 1e-6
    assert bone_tail_offset(arm, "Rel") == 0.0
    assert abs(bone_tail_offset(arm, "HT") - 0.75) < 1e-6
    assert abs(bone_tail_offset(arm, "Missing") - BONE_TAIL_LENGTH) < 1e-6


def test_get_set_cube_inflate_updates_metadata_and_vertices():
    from types import SimpleNamespace
    from blender_addon.serialize_mc import get_cube_inflate, set_cube_inflate

    class _Vert:
        def __init__(self, co):
            self.co = tuple(co)

    class _FakeMeshObj:
        def __init__(self):
            self._props = {"blockblend_bb": {"id": "c1", "inflate": 0.0}}
            verts = [_Vert((x, y, z)) for x in (-0.25, 0.25) for y in (-0.25, 0.25) for z in (-0.25, 0.25)]
            self.data = SimpleNamespace(vertices=verts, update=lambda: None)

        def get(self, k, d=None):
            return self._props.get(k, d)

        def __getitem__(self, k):
            return self._props[k]

        def __setitem__(self, k, v):
            self._props[k] = v

    obj = _FakeMeshObj()
    assert get_cube_inflate(obj) == 0.0
    assert set_cube_inflate(obj, 1.0) is True
    assert get_cube_inflate(obj) == 1.0
    assert obj["blockblend_inflate"] == 1.0
    xs = sorted({round(v.co[0], 6) for v in obj.data.vertices})
    assert xs == [-0.3125, 0.3125], xs
    assert set_cube_inflate(obj, 0.0) is True
    assert obj["blockblend_inflate"] == 0.0
    xs2 = sorted({round(v.co[0], 6) for v in obj.data.vertices})
    assert xs2 == [-0.25, 0.25], xs2


def test_solve_mc_face_uv_accepts_negative_uv_size():
    from blender_addon.serialize_mc import _solve_mc_face_uv

    # Blockbench box_uv down face: u0=12, v0=0, u1=8, v1=4 (negative u_size = -4)
    # _set_uv logical order: left_down(u0,v1), right_down(u1,v1), right_up(u1,v0), left_up(u0,v0)
    w, h = 64.0, 64.0
    vals = [
        (12.0 / w, 1.0 - 4.0 / h),
        (8.0 / w, 1.0 - 4.0 / h),
        (8.0 / w, 1.0 - 0.0 / h),
        (12.0 / w, 1.0 - 0.0 / h),
    ]
    res = _solve_mc_face_uv(vals, w, h)
    assert res is not None, "Negative uv_size (box_uv/mirrored face) must not return None"
    assert res["uv"] == [12.0, 0.0, 8.0, 4.0]
    assert res["rotation"] == 0


def test_mc_texture_size_prefers_stored_uv_space_unless_material_swapped():
    from types import SimpleNamespace
    from blender_addon.serialize_mc import _mc_texture_size

    img_node = SimpleNamespace(image=SimpleNamespace(size=(64, 64)))
    mat = SimpleNamespace(name="skin", node_tree=SimpleNamespace(nodes=[img_node]))
    obj = SimpleNamespace(data=SimpleNamespace(materials=[mat]))
    # Same material name: preserve UV-space stored size [16, 16] (HD texture / flipbook)
    assert _mc_texture_size(obj, stored=[16, 16], stored_tex="skin") == [16, 16]
    # Swapped material name: pick new material image size [64, 64]
    assert _mc_texture_size(obj, stored=[16, 16], stored_tex="old_skin") == [64, 64]
    # Missing stored size: fall back to image size
    assert _mc_texture_size(obj, stored=None, stored_tex=None) == [64, 64]


def test_pose_rotation_delta_guards_zero_scale_parent():
    from types import SimpleNamespace
    from blender_addon.serialize_mc import _pose_rotation_delta

    zero_parent = SimpleNamespace(matrix=np.zeros((4, 4)), parent=None)
    child = SimpleNamespace(matrix=np.eye(4), parent=zero_parent)
    assert _pose_rotation_delta(child, {"Child": [10.0, 20.0, 30.0]}, "Child") == [0.0, 0.0, 0.0]


def test_apply_rig_transform_reparents_bb_root_cubes():
    from types import SimpleNamespace
    from blender_addon.serialize_mc import _apply_rig_transform, BB_ROOT

    class _FakeQuat:
        angle = 0.5
        def to_euler(self, _order):
            return (0.0, 0.0, 0.5)

    class _FakeMat:
        def decompose(self):
            return (0.2, 0.0, 0.0), _FakeQuat(), (1.0, 1.0, 1.0)

    arm = SimpleNamespace(name="Arm", matrix_world=_FakeMat(),
                          get=lambda k, d=None: "rig_1" if k == "blockblend_rig_id" else d)
    payload = {
        "bones": [{"id": BB_ROOT, "name": BB_ROOT, "parent": None, "pivot": [0, 0, 0], "rotation": [0, 0, 0]}],
        "cubes": [{"id": "c_root", "name": "RootCube", "bone": BB_ROOT,
                   "origin": [0, 0, 0], "size": [4, 4, 4], "pivot": [0, 0, 0],
                   "rotation": [0, 0, 0], "inflate": 0.0}],
        "meshes": [], "animations": [],
    }
    _apply_rig_transform(payload, arm, True)
    assert payload["cubes"][0]["bone"] == "rig_1"


def test_scoped_pose_can_compare_against_animation_and_does_not_change_legacy_tracking():
    head, rest = _build_bone({"pivot": [0, 8, 0], "rotation": [0, 0, 0]})
    arm = _FakeArm(
        bones=[_FakeBone("Arm", None, head=head, matrix=rest)],
        stored={"blockblend_bb_bones": {"Arm": {"id": "b1"}}},
        pose_bones=[_FakePoseBone("Arm", None, matrix=rest)],
    )
    scene = _anim_scene(arm)
    scene.set_pose(30, "Arm", _pose_world([0, 30, 0], head, np.eye(4)))
    scene.frame_set(30)
    assert abs(serialize_pose_preview(scene, scoped=True)["bones"]["b1"]["rotation"][1] - 30) < 1e-6

    scene.set_pose(30, "Arm", rest)
    scene.frame_set(30)
    scene.frame_current_final = 30.5
    sampled = serialize_pose_preview(scene, scoped=True)
    assert sampled["frame"] == 30.5
    assert sampled["bones"]["b1"]["rotation"] == [0, 0, 0]
    assert serialize_pose_preview(scene) is None
