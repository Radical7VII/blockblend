"""serialize_mc（mcblend 场景 → SyncPayload）离线测试。

mcblend 场景（armature + BONE parent + 不翻 X）的 BL→BB 几何序列化：读
jsonimport 存的原始 BB 值（blockblend_bb / blockblend_bb_bones），避免矩阵
反推（armature correction 使反推不精确，mcblend 同：存 mcpivot 导出）。
"""
from blender_addon.serialize_mc import serialize_mc_scene


class _FakeBone:
    def __init__(self, name, parent=None):
        self.name = name
        self.parent = parent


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


class _FakeCube:
    def __init__(self, name, bone, bb):
        self.type = 'MESH'
        self.name = name
        self.parent_type = 'BONE'
        self.parent_bone = bone
        self._custom = {"blockblend_bb": bb}

    def get(self, key, default=None):
        return self._custom.get(key, default)


def test_serialize_mc_empty_scene():
    out = serialize_mc_scene({"objects": [], "name": "x"}, 16.0)
    assert out["bones"][0]["id"] == "bb_root"
    assert out["cubes"] == [] and out["animations"] == []


def test_serialize_mc_reads_stored_values():
    """读 jsonimport 存的原始 BB 值 → 与输入 payload 一致（几何基线）。"""
    arm = _FakeArm(
        bones=[_FakeBone("Arm"), _FakeBone("Leg", parent=_FakeBone("Arm"))],
        stored={"blockblend_bb_bones": {
            "Arm": {"pivot": [0, 8, 0], "rotation": [0, 15, 0]},
            "Leg": {"pivot": [0, 4, 0], "rotation": [0, 0, -10]},
        }})
    hand = _FakeCube("Hand", "Arm", {
        "origin": [8, 0, 4], "size": [4, 4, 4], "pivot": [10, 2, 6],
        "rotation": [10, 20, 30], "inflate": 0.0,
        "uv": {"north": [0, 0, 8, 8]}, "texture_size": [16, 16],
        "texture": "skin"})
    foot = _FakeCube("Foot", "Leg", {
        "origin": [0, 0, 0], "size": [-4, 2, 2], "pivot": [2, 1, 1],
        "rotation": [0, 0, 0], "inflate": 0.0, "uv": None,
        "texture_size": None})
    out = serialize_mc_scene({"objects": [arm, hand, foot], "name": "x"}, 16.0)

    bones = {b["name"]: b for b in out["bones"]}
    assert bones["Arm"]["pivot"] == [0, 8, 0]
    assert bones["Arm"]["rotation"] == [0, 15, 0]
    assert bones["Arm"]["parent"] == "bb_root"
    assert bones["Leg"]["parent"] == "Arm"

    cubes = {c["name"]: c for c in out["cubes"]}
    assert cubes["Hand"]["bone"] == "Arm"
    assert cubes["Hand"]["origin"] == [8, 0, 4]
    assert cubes["Hand"]["size"] == [4, 4, 4]
    assert cubes["Hand"]["pivot"] == [10, 2, 6]
    assert cubes["Hand"]["rotation"] == [10, 20, 30]
    assert cubes["Hand"]["uv"]["north"] == {"uv": [0, 0, 8, 8], "rotation": 0}
    assert cubes["Hand"]["texture_size"] == [16, 16]
    assert cubes["Hand"]["texture"] == "skin"
    # 负尺寸（镜像）保留
    assert cubes["Foot"]["size"] == [-4, 2, 2]


def test_serialize_mc_skips_user_objects():
    """无存值的用户自建对象不参与同步（bone 无存值跳过、cube 无存值跳过）。"""
    arm = _FakeArm(bones=[_FakeBone("Custom")], stored={})
    plain = _FakeCube("Plain", "Custom", None)  # 无 blockblend_bb
    out = serialize_mc_scene({"objects": [arm, plain], "name": "x"}, 16.0)
    assert len(out["bones"]) == 1, "仅 bb_root"
    assert out["cubes"] == []
