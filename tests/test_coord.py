import math
from blender_addon.coord import (
    swizzle_xzy, pivot_from_translation, rotation_from_xzy_euler,
    cube_origin_from_pivot_size, cube_size_from_dims
)


def test_swizzle_xzy_reorders():
    assert swizzle_xzy((1.0, 2.0, 3.0)) == [1.0, 3.0, 2.0]


def test_pivot_from_translation():
    assert pivot_from_translation((1.0, 2.0, 3.0)) == [1.0, 3.0, 2.0]


def test_rotation_identity_is_zero():
    e = (0.0, 0.0, 0.0)
    assert rotation_from_xzy_euler(e) == [0.0, 0.0, 0.0]


def test_rotation_single_axis_x_90deg():
    e = (math.pi / 2, 0.0, 0.0)
    r = rotation_from_xzy_euler(e)
    assert abs(r[0] - 90.0) < 1e-6
    assert abs(r[1]) < 1e-6
    assert abs(r[2]) < 1e-6


def test_rotation_blender_z_maps_to_bedrock_neg_y():
    # mathutils Euler('XZY') 索引固定为 [X,Y,Z] 轴分量；绕 Blender Z 转 +90°
    # 对应 Bedrock 绕 Y 轴 -90°（mcblend 实证：Bedrock ry = -blender_z）
    e = (0.0, 0.0, math.pi / 2)
    r = rotation_from_xzy_euler(e)
    assert abs(r[0]) < 1e-6           # rx = bx = 0
    assert abs(r[1] - (-90.0)) < 1e-6 # ry = -bz = -90
    assert abs(r[2]) < 1e-6           # rz = by = 0


def test_rotation_blender_y_maps_to_bedrock_z():
    # 绕 Blender Y 转 +90° → Bedrock rz = by = 90
    e = (0.0, math.pi / 2, 0.0)
    r = rotation_from_xzy_euler(e)
    assert abs(r[0]) < 1e-6
    assert abs(r[1]) < 1e-6
    assert abs(r[2] - 90.0) < 1e-6


def test_cube_origin_from_pivot_size():
    pivot = [0.0, 8.0, 0.0]
    size = [16.0, 8.0, 16.0]
    assert cube_origin_from_pivot_size(pivot, size) == [-8.0, 4.0, -8.0]


def test_cube_size_from_dims():
    assert cube_size_from_dims((2.0, 3.0, 4.0), scale=1.0) == [2.0, 4.0, 3.0]


def test_cube_size_applies_scale():
    assert cube_size_from_dims((2.0, 2.0, 2.0), scale=2.0) == [4.0, 4.0, 4.0]
