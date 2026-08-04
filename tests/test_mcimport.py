"""mcimport（mcblend 导入移植）离线测试：解析层 + 纯函数。

bpy 相关（build_with_empties / CubePolygons.build / _set_uv）只能在真实 Blender
冒烟验证，见 /tmp/bb_mcimport_smoke.py。
"""
import math

import numpy as np

from blender_addon.mcimport import (
    CoordinatesConverter, CubePolygonsSolver, CubePolygon, CubePolygons,
    ErrorLevel, ImportGeometry, ImporterException, ModelLoader,
    cyclic_equiv, mc_rotation_components, mc_vec,
    pick_version_parser,
)


def _geometry(bones, identifier="geometry.test", tex=(64, 32)):
    return {
        "format_version": "1.16.0",
        "minecraft:geometry": [{
            "description": {"identifier": identifier,
                            "texture_width": tex[0],
                            "texture_height": tex[1]},
            "bones": bones,
        }],
    }


# ── 坐标纯函数（mcblend 映射） ────────────────────────────────────


def test_mc_vec_swap_flip_x():
    # BB → Blender：[-x, z, y]（X 翻号 + swap，用户决策 2026-08-04）
    assert mc_vec([1, 2, 3]) == (-1.0, 3.0, 2.0)
    assert mc_vec([-4, 16, 8]) == (4.0, 8.0, 16.0)
    assert mc_vec([0, 0, 0]) == (0.0, 0.0, 0.0)


def test_mc_rotation_components_swap_flip_x():
    # (rx, ry, rz) 度 → (-rad(rx), rad(rz), rad(ry))（X 翻号，用户决策 2026-08-04）
    r = mc_rotation_components([0, 45, 0])
    assert abs(r[0]) < 1e-12 and abs(r[1]) < 1e-12
    assert abs(r[2] - math.radians(45)) < 1e-12, "X 翻号后 Y 分量落到 Z 位"
    r2 = mc_rotation_components([30, 0, -20])
    assert abs(r2[0] + math.radians(30)) < 1e-12, "X 翻号"
    assert abs(r2[1] - math.radians(-20)) < 1e-12
    assert abs(r2[2]) < 1e-12


# ── CoordinatesConverter（MC 像素 UV → 0..1，V 翻转） ─────────────


def test_coordinates_converter_v_flip():
    conv = CoordinatesConverter(
        np.array([[0, 64], [0, 64]]), np.array([[0, 1], [1, 0]]))
    out = conv.convert((0, 0))
    assert out[0] == 0.0 and out[1] == 1.0, "MC 顶部 V=0 → Blender V=1"
    out = conv.convert((64, 64))
    assert out[0] == 1.0 and out[1] == 0.0
    out = conv.convert((16, 32))
    assert abs(out[0] - 0.25) < 1e-9 and abs(out[1] - 0.5) < 1e-9


# ── ModelLoader 解析 ─────────────────────────────────────────────


def test_loader_bones_defaults_and_cube_defaults():
    loader = ModelLoader(_geometry([{
        "name": "arm",
        "cubes": [{"origin": [0, 0, 0], "size": [4, 4, 4]}],
    }]))
    assert loader.description["identifier"] == "geometry.test"
    assert loader.description["texture_width"] == 64
    bone = loader.bones[0]
    assert bone["name"] == "arm"
    assert bone["parent"] is None, "parent 默认 None"
    assert bone["pivot"] == [0, 0, 0]
    assert bone["rotation"] == [0, 0, 0]
    assert bone["mirror"] is False
    cube = bone["cubes"][0]
    assert cube["origin"] == [0, 0, 0], "来自 JSON 的 list"
    assert cube["size"] == [4, 4, 4]
    assert cube["pivot"] == (0, 0, 0), "未提供 → 默认 tuple"
    assert cube["inflate"] == 0.0, "inflate 默认 = bone 的 inflate 0"
    assert cube["mirror"] is False, "mirror 默认 = bone 的 mirror"
    # 无 uv → 按尺寸生成 Bedrock 默认展开
    assert cube["uv"]["north"] == {"uv_size": (4, 4), "uv": (4, 4)}
    assert cube["uv"]["east"] == {"uv_size": (4, 4), "uv": (0, 4)}
    assert cube["uv"]["up"] == {"uv_size": (4, 4), "uv": (4, 0)}


def test_loader_bone_mirror_and_inflate_defaults_propagate():
    loader = ModelLoader(_geometry([{
        "name": "b", "mirror": True, "inflate": 1.0,
        "cubes": [{"origin": [0, 0, 0], "size": [2, 2, 2]},
                  {"origin": [0, 0, 0], "size": [2, 2, 2], "mirror": False}],
    }]))
    bone = loader.bones[0]
    assert bone["mirror"] is True
    # cube mirror 默认 = bone mirror；显式覆盖生效
    assert bone["cubes"][0]["mirror"] is True
    assert bone["cubes"][1]["mirror"] is False
    assert bone["cubes"][0]["inflate"] == 1.0
    # mirror 时 east/west 面交换（_create_default_uv）
    c0 = bone["cubes"][0]["uv"]
    # face1 = (depth,height)@(0, depth)，face3 = (depth,height)@(depth+width, depth)
    assert c0["east"]["uv"] == (4, 2), "mirror: east 用 face3"
    assert c0["west"]["uv"] == (0, 2), "mirror: west 用 face1"


def test_loader_per_face_uv():
    loader = ModelLoader(_geometry([{
        "name": "b",
        "cubes": [{"origin": [0, 0, 0], "size": [8, 8, 8],
                   "uv": {"north": {"uv": [16, 0], "uv_size": [8, 8]}}}],
    }]))
    uv = loader.bones[0]["cubes"][0]["uv"]
    assert uv["north"] == {"uv": [16, 0], "uv_size": [8, 8]}
    # 缺省面 → 纹理外（uv (0,-1) 表示不可见）
    assert uv["east"] == {"uv_size": (0, 0), "uv": (0, -1)}


def test_loader_legacy_two_tuple_uv():
    loader = ModelLoader(_geometry([{
        "name": "b",
        "cubes": [{"origin": [0, 0, 0], "size": [8, 8, 8], "uv": [0, 0]}],
    }]))
    uv = loader.bones[0]["cubes"][0]["uv"]
    assert uv["north"]["uv"] == (8, 8), "legacy (0,0) 展开后 north 起点 (depth, depth)"


def test_loader_locators_list_and_dict_forms():
    loader = ModelLoader(_geometry([{
        "name": "b",
        "locators": {
            "l1": [0, 16, 0],
            "l2": {"offset": [1, 2, 3], "rotation": [0, 90, 0]},
        },
    }]))
    loc = loader.bones[0]["locators"]
    assert loc["l1"] == {"offset": [0, 16, 0], "rotation": [0, 0, 0]}
    assert loc["l2"] == {"offset": [1, 2, 3], "rotation": [0, 90, 0]}


def test_loader_poly_mesh_tri_list():
    loader = ModelLoader(_geometry([{
        "name": "b",
        "poly_mesh": {
            "normalized_uvs": True,
            "positions": [[0, 0, 0], [1, 0, 0], [0, 1, 0]] * 2,
            "normals": [[0, 0, 1]] * 6,
            "uvs": [[0, 0], [1, 0], [0, 1]] * 2,
            "polys": "tri_list",
        },
    }]))
    pm = loader.bones[0]["poly_mesh"]
    assert pm["normalized_uvs"] is True
    assert len(pm["positions"]) == 6
    assert pm["polys"][0] == [[0, 0, 0], [1, 1, 1], [2, 2, 2]], \
        "tri_list 每 3 组一个三角形（v, n, uv 同索引）"
    assert len(pm["polys"]) == 2


def test_loader_format_versions_and_errors():
    # 无 format_version 但有 minecraft:geometry → 1.16.0
    loader = ModelLoader({"minecraft:geometry": [{
        "description": {"identifier": "geometry.x"},
        "bones": []}]})
    assert loader.parser_version == "1.16.0"
    # 1.8.0（geometry. 前缀的顶层键）
    loader = ModelLoader({"geometry.old": {"bones": []}})
    assert loader.parser_version == "1.8.0"
    assert loader.description["identifier"] == "geometry.old"
    # 未知格式版本（比已知都旧）→ 异常
    try:
        ModelLoader({"format_version": "1.5.0",
                     "minecraft:geometry": []})
        raise AssertionError("应抛 ImporterException")
    except ImporterException as e:
        assert "Unsupported format version" in str(e)
    # 缺 minecraft:geometry → 异常
    try:
        ModelLoader({"format_version": "1.16.0"})
        raise AssertionError("应抛 ImporterException")
    except ImporterException as e:
        assert "missing properties" in str(e)


def test_loader_geometry_name_selection():
    data = {"format_version": "1.16.0",
            "minecraft:geometry": [
                {"description": {"identifier": "geometry.a"}, "bones": []},
                {"description": {"identifier": "geometry.b"}, "bones": []}]}
    loader = ModelLoader(data, "b")
    assert loader.description["identifier"] == "geometry.b"
    loader = ModelLoader(data, "geometry.b")
    assert loader.description["identifier"] == "geometry.b"
    try:
        ModelLoader(data, "nope")
        raise AssertionError("应抛 ImporterException")
    except ImporterException as e:
        assert "Unable to find geometry" in str(e)


def test_loader_warnings_for_bad_values():
    loader = ModelLoader(_geometry([{
        "name": "b",
        "pivot": [0, 0],  # 长度错 → 警告 + 默认值
        "cubes": [{"origin": [0, 0, 0], "size": [1, 1, 1],
                   "uv": {"north": {"uv": [0, 0, 0]}}}],
    }]))
    assert loader.bones[0]["pivot"] == [0, 0, 0], "坏 pivot 用默认值"
    assert len(loader.warnings) >= 2


def test_pick_version_parser():
    assert pick_version_parser(('1.16.0', '1.12.0', '1.8.0'), '1.14.0') == '1.12.0'
    assert pick_version_parser(('1.16.0', '1.12.0', '1.8.0'), '1.16.0') == '1.16.0'
    assert pick_version_parser(('1.16.0', '1.12.0', '1.8.0'), '1.17.0') == '1.16.0'


# ── CubePolygonsSolver（bound_box 求解六面 + MC 循环序） ───────────


class _FakePolygon:
    def __init__(self, vertices):
        self.vertices = vertices


def _unit_cube_polygons():
    """标准 1×1×1 立方体（原点中心），六面顶点顺序按 mcblend FACE_PATTERNS。"""
    # 顶点命名：0 ---、1 --+、2 -+-、3 -++、4 +--、5 +-+、6 ++-、7 +++
    faces = [
        [0, 4, 5, 1],  # north: ---, +--, +-+, --+
        [1, 3, 2, 0],  # east:  --+, -++, -+-, ---
        [3, 7, 6, 2],  # south: -++, +++, ++-, -+-
        [4, 6, 7, 5],  # west:  +--, ++-, +++, +-+
        [1, 5, 7, 3],  # up:    --+, +-+, +++, -++
        [2, 6, 4, 0],  # down:  -+-, ++-, +--, ---
    ]
    return [_FakePolygon(f) for f in faces]


def test_cube_polygons_solver_solves_all_six_faces():
    polys = _unit_cube_polygons()
    names = ['---', '--+', '-+-', '-++', '+--', '+-+', '++-', '+++']
    # 顶点与 bound_box 角重合 → 唯一候选
    p_options = [[names[i]] for i in range(8)]
    solver = CubePolygonsSolver(p_options, polys)
    assert solver.solve()
    cp = solver.get_cube_polygons(mirror=False)
    assert set(cp._fields) == {'east', 'north', 'west', 'south', 'up', 'down'}
    # 非镜像映射顺序（mcblend MC_MAPPING_UV_ORDERS）：
    # east: (-+- → --- → --+ → -++) 在 complete_face ['--+','-++','-+-','---'] 中
    assert cp.east.order == (2, 3, 0, 1)
    # north: (--- → +-- → +-+ → --+) 在 ['---','+--','+-+','--+'] 中
    assert cp.north.order == (0, 1, 2, 3)


def test_cyclic_equiv():
    assert cyclic_equiv(['a', 'b', 'c', 'd'], ['c', 'd', 'a', 'b'])
    assert not cyclic_equiv(['a', 'b', 'c', 'd'], ['a', 'b', 'd', 'c'])
    assert not cyclic_equiv(['a', 'b'], ['a', 'b', 'c'])


def test_import_geometry_init_collects_bones():
    loader = ModelLoader(_geometry([{
        "name": "arm", "parent": "body", "pivot": [0, 16, 0],
        "cubes": [{"origin": [0, 0, 0], "size": [4, 4, 4]}],
    }, {
        "name": "body",
    }]))
    geo = ImportGeometry(loader)
    assert set(geo.bones) == {'arm', 'body'}
    assert geo.bones['arm'].parent == 'body'
    assert geo.bones['arm'].pivot == (0, 16, 0)
    assert len(geo.bones['arm'].cubes) == 1
    assert geo.texture_width == 64 and geo.texture_height == 32
