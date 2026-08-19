"""jsonimport（mcblend 原版离线导入）纯函数测试。

验证坐标系统与 mcblend 一致（**不翻 X**）：位置 `[x, z, y] / 16`、
旋转 `(rx, rz, -ry)`、平移 `(origin − pivot + size/2)`、尺寸 `±(size/2)/16`。
这些函数是 mcblend build_with_empties 的 `_mc_pivot/_mc_rotate/
_mc_translate/_mc_set_size` 逐行复刻（Nusiq/mcblend importer.py，MIT）。
"""
import math

from blender_addon.jsonimport import (_mc_vec, _mc_rotation,
                                      _mc_translate_delta,
                                      _mc_set_size_positions)


def test_mc_vec_no_x_flip():
    """mcblend 位置 `[x, z, y] / 16`：**不翻 X**（与同步路径 to_bl_vec 相反）。"""
    assert _mc_vec([8, 4, 2]) == (0.5, 0.125, 0.25)
    assert _mc_vec([-8, 0, 0]) == (-0.5, 0.0, 0.0), "X 保持原号（不镜像）"
    assert _mc_vec([0, 16, 8]) == (0.0, 0.5, 1.0)


def test_mc_rotation_no_x_flip():
    """mcblend 旋转 `(rx, rz, -ry)` 弧度（Euler XZY）：Y 反号、X 不反。"""
    r = _mc_rotation([10, 20, 30])
    assert r == (math.radians(10), math.radians(30), -math.radians(20))
    r2 = _mc_rotation([-10, 0, 0])
    assert r2 == (-math.radians(10), 0.0, 0.0), "X 保持原号（不镜像）"


def test_mc_translate_delta_no_x_flip():
    """mcblend 平移 `(origin − pivot + size/2)` swap /16，**不翻 X**。"""
    d = _mc_translate_delta([8, 0, 4], [4, 4, 4], [10, 2, 6])
    # origin swap (8,4,0) - pivot swap (10,6,2) + size/2 swap (2,2,2) 全部 /16
    assert d == ((8 - 10 + 2) / 16, (4 - 6 + 2) / 16, (0 - 2 + 2) / 16)
    assert d == (0.0, 0.0, 0.0)


def test_mc_set_size_positions():
    """mcblend 尺寸：±(size[[0,2,1]]/2)/16，**不翻 X**。"""
    pos = _mc_set_size_positions([8, 4, 16])
    # swap (8,16,4)/2/16 = (0.25, 0.5, 0.125)
    assert pos[0] == (-0.25, -0.5, -0.125)
    assert pos[7] == (0.25, 0.5, 0.125)
    assert len(pos) == 8


def test_mc_set_size_positions_inflate():
    """inflate 均匀外扩（与 mcblend 原版一致）。"""
    pos = _mc_set_size_positions([8, 8, 8], inflate=1.0)
    # (8,8,8) swap /2 + 1 → 5/16 = 0.3125
    assert abs(pos[0][0] + 0.3125) < 1e-9 and abs(pos[0][1] + 0.3125) < 1e-9


def test_cube_world_box_matches_mcblend():
    """完整 cube 世界盒（无父、无旋转）= origin..origin+size swap /16。

    模拟 mcblend：location = pivot swap/16，顶点 = size±/2 + (origin−pivot+size/2)。
    世界盒 = origin swap/16 .. (origin+size) swap/16（**不翻 X**）。
    """
    origin = [8, 0, 4]
    size = [4, 4, 4]
    pivot = [10, 2, 6]
    loc = _mc_vec(pivot)
    delta = _mc_translate_delta(origin, size, pivot)
    verts = [tuple(loc[j] + p[j] + delta[j] for j in range(3))
             for p in _mc_set_size_positions(size)]
    mn = tuple(min(v[i] for v in verts) for i in range(3))
    mx = tuple(max(v[i] for v in verts) for i in range(3))
    # 期望：origin swap /16 .. (origin+size) swap /16 = (0.5,0.25,0)..(0.75,0.5,0.25)
    assert mn == (8 / 16, 4 / 16, 0.0) and mx == (12 / 16, 8 / 16, 4 / 16), (mn, mx)
