import math
from blender_addon.coord import (
    to_bb_vec, pivot_from_translation, rotation_from_blender_euler,
    cube_origin_from_pivot_size, cube_origin_from_bbox, cube_size_from_dims,
    rotation_delta_near, to_bl_vec, rotation_to_blender_euler,
    dims_from_bb_size,
)


def test_to_bb_vec_maps_xyz_to_x_z_y():
    # (1,2,3) → [-1, 3, 2]（翻 X + swap：[-x, z, y]，保定向）
    assert to_bb_vec((1.0, 2.0, 3.0)) == [-1.0, 3.0, 2.0]


def test_pivot_from_translation():
    # scale 默认 1.0：位置向量同 to_bb_vec（翻 X）
    assert pivot_from_translation((1.0, 2.0, 3.0)) == [-1.0, 3.0, 2.0]


def test_pivot_from_translation_applies_scale():
    # 1m=16px：先轴映射 [-1,3,2] 再乘 16
    assert pivot_from_translation((1.0, 2.0, 3.0), scale=16.0) == [-16.0, 48.0, 32.0]


def test_rotation_identity_is_zero():
    assert rotation_from_blender_euler((0.0, 0.0, 0.0)) == [0.0, 0.0, 0.0]


def test_rotation_x_90_maps_to_neg_rx():
    # 绕 Blender X 转 +90° → BB rx = -90（翻 X：-deg(X)）
    r = rotation_from_blender_euler((math.pi / 2, 0.0, 0.0))
    assert abs(r[0] + 90.0) < 1e-6
    assert abs(r[1]) < 1e-6
    assert abs(r[2]) < 1e-6


def test_rotation_blender_z_maps_to_bb_y():
    # 绕 Blender Z（上方）转 +90° → BB ry = +90（翻 X：deg(Z) 保号到 BB Y）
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


def test_cube_origin_from_bbox_recovers_actual_corner():
    # 非中心 pivot（BB 角点 [0,8,-4]、pivot [4,16,0]、size 8）：
    # BB 偏移 [−4,−8,−4]..[4,0,4] 经 to_bl_vec（翻 X）映射后，
    # BL 空间 bound_box = [-4,-4,-8] .. [4,4,0]。
    bbox = [
        [-4.0, -4.0, -8.0], [4.0, -4.0, -8.0], [-4.0, 4.0, -8.0], [4.0, 4.0, -8.0],
        [-4.0, -4.0, 0.0], [4.0, -4.0, 0.0], [-4.0, 4.0, 0.0], [4.0, 4.0, 0.0],
    ]
    # 回推：8 顶点全映射回 BB 方向逐轴取 min → 角点−pivot；origin = pivot + min
    assert cube_origin_from_bbox(bbox, [4.0, 16.0, 0.0], 1.0) == [0.0, 8.0, -4.0]


def test_cube_origin_from_bbox_applies_scale():
    # 默认 scale=16：BL 空间盒子缩 1/16（mesh 单位米）
    bbox = [
        [-0.25, -0.25, -0.5], [0.25, -0.25, -0.5], [-0.25, 0.25, -0.5], [0.25, 0.25, -0.5],
        [-0.25, -0.25, 0.0], [0.25, -0.25, 0.0], [-0.25, 0.25, 0.0], [0.25, 0.25, 0.0],
    ]
    assert cube_origin_from_bbox(bbox, [4.0, 16.0, 0.0], 16.0) == [0.0, 8.0, -4.0]


def test_cube_origin_from_bbox_x_flip_uses_bb_min_not_bl_min():
    # to_bb_vec 翻 X：BL 最小角（x 最负）映射后是 BB 最大角。
    # 盒沿 X 不对称时，min 必须从映射后的 8 顶点取（防镜像角点误判）。
    # BL 盒 [-4,-4,-4]..[0,4,4]：BL x-min = -4 → BB x = +4（最大）；
    # BB 最小角来自 BL x-max = 0 → BB x = 0。pivot 原点时 origin.x = 0。
    bbox = [
        [-4.0, -4.0, -4.0], [0.0, -4.0, -4.0], [-4.0, 4.0, -4.0], [0.0, 4.0, -4.0],
        [-4.0, -4.0, 4.0], [0.0, -4.0, 4.0], [-4.0, 4.0, 4.0], [0.0, 4.0, 4.0],
    ]
    origin = cube_origin_from_bbox(bbox, [0.0, 0.0, 0.0], 1.0)
    # BB min 角 = (BL x-max→BB -0, BL y-min→BB z -4, BL z-min→BB y -4)
    assert origin == [0.0, -4.0, -4.0]


def test_cube_origin_from_pivot_size_matches_bbox_when_centered():
    # 中心 pivot：bound_box 反推与 pivot−size/2 一致（回归 guard）。
    # BL 空间盒子 = BB 偏移 ±4（±size/2）经 to_bl_vec（翻 X）映射。
    pivot = [4.0, 8.0, 0.0]
    size = [8.0, 8.0, 8.0]
    offsets = [(-4, -4, -4), (4, -4, -4), (-4, 4, -4), (4, 4, -4),
               (-4, -4, 4), (4, -4, 4), (-4, 4, 4), (4, 4, 4)]
    bbox = [to_bl_vec(o) for o in offsets]
    assert cube_origin_from_bbox(bbox, pivot, 1.0) == cube_origin_from_pivot_size(pivot, size)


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


def test_to_bl_vec_is_inverse_of_to_bb_vec():
    v = (1.0, 2.0, 3.0)
    assert to_bl_vec(to_bb_vec(v)) == [1.0, 2.0, 3.0]


def test_to_bl_vec_applies_scale_division():
    # BB 像素 (16, 32, 8) @ 16px/m → [-1, 0.5, 2] 米（翻 X：[-x, z, y]/scale）
    assert to_bl_vec((16.0, 32.0, 8.0), scale=16.0) == [-1.0, 0.5, 2.0]


def test_to_bl_vec_roundtrips_pivot_from_translation():
    t = (1.0, -2.0, 3.0)
    p = pivot_from_translation(t, scale=16.0)
    r = to_bl_vec(p, scale=16.0)
    assert all(abs(a - b) < 1e-9 for a, b in zip(r, t))


def test_to_bl_vec_default_scale_is_one():
    # scale 默认 1.0：[-x, z, y]，(-3,4,5) → [3, 5, 4]（X 翻号）
    assert to_bl_vec((-3.0, 4.0, 5.0)) == [3.0, 5.0, 4.0]


def test_rotation_to_blender_euler_is_inverse_of_forward():
    e = (math.pi / 2, 0.0, math.pi / 4)
    bb = rotation_from_blender_euler(e)
    bl = rotation_to_blender_euler(bb)
    assert all(abs(a - b) < 1e-9 for a, b in zip(bl, e))


def test_rotation_to_blender_euler_maps_axes():
    # BB (rx, ry, rz) = (30, 0, 45) → Blender (-rad(30), rad(45), 0)（反向：(-rad(rx), rad(rz), rad(ry))）
    r = rotation_to_blender_euler((30.0, 0.0, 45.0))
    assert abs(r[0] + math.radians(30)) < 1e-9
    assert abs(r[1] - math.radians(45)) < 1e-9
    assert abs(r[2]) < 1e-9


def test_rotation_to_blender_euler_identity():
    assert rotation_to_blender_euler((0.0, 0.0, 0.0)) == [0.0, 0.0, 0.0]


def test_dims_from_bb_size_swaps_without_sign_flip():
    # size 是长度，不翻号：[s0, s2, s1] 各除 scale
    assert dims_from_bb_size((16.0, 8.0, 32.0), scale=16.0) == [1.0, 2.0, 0.5]


def test_dims_from_bb_size_roundtrips_cube_size_from_dims():
    d = (2.0, 3.0, 4.0)
    s = cube_size_from_dims(d, scale=16.0)
    r = dims_from_bb_size(s, scale=16.0)
    assert all(abs(a - b) < 1e-9 for a, b in zip(r, d))


def test_rotation_delta_near_full_turn():
    """单圈以上缠绕:pose 370°、rest 10° → 0°。"""
    d = rotation_delta_near((370.0, 0.0, 0.0), (10.0, 0.0, 0.0))
    assert abs(d[0]) < 1e-9
