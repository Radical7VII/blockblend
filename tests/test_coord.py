import math
from blender_addon.coord import (
    to_bb_vec, pivot_from_translation, rotation_from_blender_euler,
    cube_origin_from_pivot_size, cube_size_from_dims, rotation_delta_near,
)


def test_to_bb_vec_maps_xyz_to_neg_x_z_y():
    # (1,2,3) → [-1, 3, 2]
    assert to_bb_vec((1.0, 2.0, 3.0)) == [-1.0, 3.0, 2.0]


def test_pivot_from_translation():
    # scale 默认 1.0：位置向量同 to_bb_vec
    assert pivot_from_translation((1.0, 2.0, 3.0)) == [-1.0, 3.0, 2.0]


def test_pivot_from_translation_applies_scale():
    # 1m=16px：先轴映射 [-1,3,2] 再乘 16
    assert pivot_from_translation((1.0, 2.0, 3.0), scale=16.0) == [-16.0, 48.0, 32.0]


def test_rotation_identity_is_zero():
    assert rotation_from_blender_euler((0.0, 0.0, 0.0)) == [0.0, 0.0, 0.0]


def test_rotation_x_90_maps_to_neg_rx():
    # 绕 Blender X 转 +90° → BB rx = -90（X 轴翻号）
    r = rotation_from_blender_euler((math.pi / 2, 0.0, 0.0))
    assert abs(r[0] - (-90.0)) < 1e-6
    assert abs(r[1]) < 1e-6
    assert abs(r[2]) < 1e-6


def test_rotation_blender_z_maps_to_bb_y():
    # 绕 Blender Z（上方）转 +90° → BB 绕 Y（上方）= +90
    r = rotation_from_blender_euler((0.0, 0.0, math.pi / 2))
    assert abs(r[0]) < 1e-6
    assert abs(r[1] - 90.0) < 1e-6
    assert abs(r[2]) < 1e-6


def test_rotation_blender_y_maps_to_bb_z():
    # 绕 Blender Y 转 +90° → BB rz = +90
    r = rotation_from_blender_euler((0.0, math.pi / 2, 0.0))
    assert abs(r[0]) < 1e-6
    assert abs(r[1]) < 1e-6
    assert abs(r[2] - 90.0) < 1e-6


def test_cube_origin_from_pivot_size():
    pivot = [0.0, 8.0, 0.0]
    size = [16.0, 8.0, 16.0]
    assert cube_origin_from_pivot_size(pivot, size) == [-8.0, 4.0, -8.0]


def test_cube_size_from_dims_swaps_only():
    # size 是长度，不翻号：[dx, dy, dz] → [dx, dz, dy]
    assert cube_size_from_dims((2.0, 3.0, 4.0), scale=1.0) == [2.0, 4.0, 3.0]


def test_cube_size_applies_scale():
    assert cube_size_from_dims((2.0, 2.0, 2.0), scale=2.0) == [4.0, 4.0, 4.0]


def test_rotation_delta_near_wraps_360():
    """pose 350°、rest 10° → delta 应 -20°(就近),不是 340°。"""
    d = rotation_delta_near((350.0, 0.0, 0.0), (10.0, 0.0, 0.0))
    assert abs(d[0] - (-20.0)) < 1e-6


def test_rotation_delta_near_simple():
    """pose 45°、rest 10° → delta 35°。"""
    d = rotation_delta_near((45.0, 0.0, 0.0), (10.0, 0.0, 0.0))
    assert abs(d[0] - 35.0) < 1e-6


def test_rotation_delta_near_no_wrap_needed():
    """负向小角度无需缠绕。"""
    d = rotation_delta_near((-5.0, 0.0, 0.0), (0.0, 0.0, 0.0))
    assert abs(d[0] - (-5.0)) < 1e-6


def test_rotation_delta_near_multi_axis():
    """多轴各自就近。"""
    d = rotation_delta_near((350.0, 190.0, 0.0), (0.0, 0.0, 0.0))
    assert abs(d[0] - (-10.0)) < 1e-6
    assert abs(d[1] - (-170.0)) < 1e-6


def test_rotation_delta_near_boundary_180():
    """d=±180 时取 −180(等价表示,钉住实际行为)。"""
    d = rotation_delta_near((180.0, 0.0, 0.0), (0.0, 0.0, 0.0))
    assert abs(d[0] - (-180.0)) < 1e-9


def test_rotation_delta_near_identity():
    """pose == rest → 全 0。"""
    d = rotation_delta_near((30.0, -45.0, 90.0), (30.0, -45.0, 90.0))
    assert all(abs(v) < 1e-9 for v in d)


def test_rotation_delta_near_full_turn():
    """单圈以上缠绕:pose 370°、rest 10° → 0°。"""
    d = rotation_delta_near((370.0, 0.0, 0.0), (10.0, 0.0, 0.0))
    assert abs(d[0]) < 1e-9
