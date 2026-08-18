"""mcimport 纯函数离线测试：坐标映射 + CubePolygonsSolver + UV 转换。

bpy 相关（CubePolygons.build / _set_uv / _mc_*）只能在真实 Blender 冒烟验证。
"""
import math

import numpy as np

from blender_addon.mcimport import (
    CoordinatesConverter, CubePolygonsSolver,
    cyclic_equiv, mc_rotation_components, mc_vec, _mcblend_swap,
    _mc_set_size, _mc_translate_delta,
)



def _to_bl(v):
    # BB → Blender：[-x, z, y] / 16（与 _mc_translate 的 mc_vec 同口径）
    return [-v[0] / 16.0, v[2] / 16.0, v[1] / 16.0]


def test_mc_translate_box_position_x_flip():
    """回归 2026-08-16：mc_vec 翻 X 后 size 半偏移的 X 必须取负。

    box（BL）必须从 to_bl(origin−pivot) 落到 to_bl(origin+size−pivot)。
    旧实现 `+ size/2` 不翻号 → box 整体偏移 +size_x（forward 序列化的
    origin X 比真实值偏一个宽度，BB 里所有带 uv 的 cube 错位）。
    """
    size = [3.0, 2.0, 3.0]
    origin = [-1.5, 26.8, -1.525]
    pivot = [-0.5, 7.7, 0.0]
    delta = _mc_translate_delta(origin, size, pivot)
    # _mc_set_size 把顶点放 ±size/2（BL），_mc_translate 平移 delta
    half = np.array(size)[[0, 2, 1]] / 2 / 16.0
    corners = []
    for sign in [(-1, -1, -1), (-1, -1, 1), (-1, 1, -1), (-1, 1, 1),
                 (1, -1, -1), (1, -1, 1), (1, 1, -1), (1, 1, 1)]:
        corners.append([delta[i] + float(half[i]) * s for i, s in enumerate(sign)])
    lo = _to_bl([origin[0] - pivot[0], origin[1] - pivot[1], origin[2] - pivot[2]])
    hi = _to_bl([origin[0] + size[0] - pivot[0],
                 origin[1] + size[1] - pivot[1],
                 origin[2] + size[2] - pivot[2]])
    mn = [min(c[i] for c in corners) for i in range(3)]
    mx = [max(c[i] for c in corners) for i in range(3)]
    for i in range(3):
        assert abs(mn[i] - min(lo[i], hi[i])) < 1e-6, (i, mn, lo, hi)
        assert abs(mx[i] - max(lo[i], hi[i])) < 1e-6, (i, mx, lo, hi)



def test_mc_translate_yz_matches_mcblend_source():
    """mcblend `_mc_translate` 原文：swap(origin−pivot+size/2)/16，不翻号。

    我们只在 X 上再翻一次（BB 内部坐标 vs geo.json）。BL Y（= MC Z）和
    BL Z（= MC Y）必须与 mcblend 逐分量相同——否则就是 +Z/−Y 偏移。
    """
    origin = [-1.5, 26.8, -1.525]
    size = [3.0, 2.0, 3.0]
    pivot = [-0.5, 7.7, 0.0]
    # mcblend 原文三个 vector 相加减
    mcblend = (
        np.array(_mcblend_swap(origin))
        - np.array(_mcblend_swap(pivot))
        + np.array(_mcblend_swap(size)) / 2.0
    ) / 16.0
    ours = _mc_translate_delta(origin, size, pivot)
    assert abs(ours[0] + mcblend[0]) < 1e-12, (ours[0], mcblend[0])  # X 对翻
    assert abs(ours[1] - mcblend[1]) < 1e-12, (ours[1], mcblend[1])  # Y 相同
    assert abs(ours[2] - mcblend[2]) < 1e-12, (ours[2], mcblend[2])  # Z 相同


# ── 坐标纯函数（mcblend 映射） ────────────────────────────────────


def test_mc_vec_swap_flip_x():
    # BB → Blender：[-x, z, y]（X 翻号 + swap，用户决策 2026-08-04）
    assert mc_vec([1, 2, 3]) == (-1.0, 3.0, 2.0)
    assert mc_vec([-4, 16, 8]) == (4.0, 8.0, 16.0)
    assert mc_vec([0, 0, 0]) == (0.0, 0.0, 0.0)


def test_mc_rotation_components_swap_flip_x():
    # (rx, ry, rz) 度 → (-rad(rx), rad(rz), rad(ry))（X 翻号，用户决策 2026-08-04）
    r = mc_rotation_components([0, 45, 0])
    assert abs(r[0]) < 1e-12
    assert abs(r[1]) < 1e-12
    r2 = mc_rotation_components([90, 0, 0])
    assert abs(r2[0] + math.pi / 2) < 1e-12
    assert abs(r2[1]) < 1e-12
    assert abs(r2[2]) < 1e-12


# ── CoordinatesConverter（MC 像素 UV → 0..1，V 翻转） ─────────────

def test_coordinates_converter_v_flip():
    conv = CoordinatesConverter(
        np.array([[0, 64], [0, 32]]),
        np.array([[0, 1], [1, 0]]))
    out = conv.convert((16, 16))
    # 像素 (16,16) → UV (0.25, 0.5)
    assert abs(out[0] - 0.25) < 1e-9 and abs(out[1] - 0.5) < 1e-9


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
