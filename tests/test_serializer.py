import math
from blender_addon.serializer import serialize_scene


class FakeMatrix:
    """模拟 mathutils.Matrix，仅暴露本插件用到的方法。"""
    def __init__(self, translation, eul_xzy=(0.0, 0.0, 0.0)):
        self._t = translation
        self._e = eul_xzy
    def to_translation(self):
        return self._t
    def to_euler(self, order):
        assert order == 'XZY'
        return self._e


class FakeObj:
    def __init__(self, name, uuid, otype, matrix, dims=(1.0, 1.0, 1.0), parent=None):
        self.name = name
        self.blockblend_id = uuid   # _obj_id 优先读此属性
        self.type = otype
        self.matrix_world = matrix
        self.dimensions = dims
        self.parent = parent


def test_empty_scene_has_only_root_bone():
    scene = {"objects": [], "name": "untitled"}
    payload = serialize_scene(scene, scale=1.0)
    assert payload["protocol"] == "blockblend"
    assert payload["version"] == 1
    assert payload["scene_id"] == "untitled"
    assert payload["bones"] == [{
        "id": "bb_root", "name": "bb_root", "parent": None,
        "pivot": [0.0, 0.0, 0.0], "rotation": [0.0, 0.0, 0.0]
    }]
    assert payload["cubes"] == []


def test_single_cube_at_origin():
    cube = FakeObj("Cube", "u1", 'MESH', FakeMatrix((0.0, 0.0, 0.0)), dims=(1.0, 1.0, 1.0))
    scene = {"objects": [cube], "name": "x"}
    payload = serialize_scene(scene, scale=1.0)
    assert len(payload["cubes"]) == 1
    c = payload["cubes"][0]
    assert c["id"] == "u1"
    assert c["name"] == "Cube"
    assert c["bone"] == "bb_root"
    # 原点在 (0,0,0)，size [1,1,1] → origin [-0.5,-0.5,-0.5]
    assert c["size"] == [1.0, 1.0, 1.0]
    assert c["origin"] == [-0.5, -0.5, -0.5]
    assert c["pivot"] == [0.0, 0.0, 0.0]


def test_cube_parented_to_empty_uses_empty_bone():
    empty = FakeObj("Body", "uE", 'EMPTY', FakeMatrix((0.0, 8.0, 0.0)))
    cube = FakeObj("Head", "uC", 'MESH', FakeMatrix((0.0, 8.0, 0.0)), parent=empty)
    scene = {"objects": [empty, cube], "name": "x"}
    payload = serialize_scene(scene, scale=1.0)
    bones = {b["id"]: b for b in payload["bones"]}
    assert "uE" in bones and bones["uE"]["parent"] == "bb_root"
    cube_payload = payload["cubes"][0]
    assert cube_payload["bone"] == "uE"


def test_non_mesh_non_empty_skipped():
    cam = FakeObj("Cam", "uX", 'CAMERA', FakeMatrix((0.0, 0.0, 0.0)))
    scene = {"objects": [cam], "name": "x"}
    payload = serialize_scene(scene, scale=1.0)
    assert payload["cubes"] == []
    assert len(payload["bones"]) == 1  # only bb_root


def test_nested_empty_parent_chain():
    parent = FakeObj("Root", "uP", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    child = FakeObj("Child", "uC", 'EMPTY', FakeMatrix((1.0, 2.0, 3.0)), parent=parent)
    scene = {"objects": [parent, child], "name": "x"}
    payload = serialize_scene(scene, scale=1.0)
    bones = {b["id"]: b for b in payload["bones"]}
    assert bones["uP"]["parent"] == "bb_root"
    assert bones["uC"]["parent"] == "uP"


def test_parent_cycle_does_not_crash():
    a = FakeObj("A", "uA", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)))
    b = FakeObj("B", "uB", 'EMPTY', FakeMatrix((0.0, 0.0, 0.0)), parent=a)
    a.parent = b  # 制造循环
    scene = {"objects": [a, b], "name": "x"}
    # 不应抛异常
    serialize_scene(scene, scale=1.0)
