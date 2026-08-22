"""serialize_mc（mcblend 场景 → SyncPayload）离线测试。

阶段 2 编辑检测（2026-08-21）：序列化**从 Blender 当前状态反推** BB 值——
round-trip（payload → jsonimport 构建 → serialize_mc 反推）全等；移动/旋转/
缩放对象后反推出变化值（BB 端按 id diff 更新）。用户自建对象（无存值）跳过。

fake 用 jsonimport 的纯函数（_mc_vec/_mc_set_size_positions/
_mc_translate_delta + loader 的 _flip_*）模拟导入后的真实 Blender 状态，
反推与构建互逆。
"""
import math

import numpy as np

from blender_addon.serialize_mc import (serialize_mc_scene, _pivot_from_bl,
                                        _rotation_from_euler_xzy,
                                        _size_origin_from_verts,
                                        _mat_to_euler_xzy)
from blender_addon.loader import _flip_origin, _flip_pivot, _flip_rotation
from blender_addon.jsonimport import (_mc_vec, _mc_set_size_positions,
                                       _mc_translate_delta,
                                       BONE_TAIL_LENGTH)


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

    def __init__(self, bones, stored):
        self.data = _FakeArmData(bones)
        self._custom = stored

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
    leg_world = torso_m @ leg_m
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
