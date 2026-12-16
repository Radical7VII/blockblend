import math
import pytest
from blender_addon.coord import (
    to_bb_vec, pivot_from_translation, rotation_from_blender_euler,
    cube_origin_from_pivot_size, cube_origin_from_bbox, cube_size_from_dims,
    rotation_delta_near, to_bl_vec, rotation_to_blender_euler,
    dims_from_bb_size, snap_value,
    effective_fps, frame_to_time, time_to_frame, animation_length,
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


def test_cube_origin_from_bbox_applies_object_scale():
    """物体缩放必须作用到角点：bound_box 不含缩放，dimensions 含。

    回归（2026-08-13）：size 走 obj.dimensions（含物体缩放），origin 走
    obj.bound_box（局部原始网格，不含缩放）。只缩 size 不缩角点 → 用 S
    缩放物体后盒子尺寸对、最小角不动，BB 里整体偏移（缩放 2 倍偏 +half）。
    """
    # 默认 2m 立方体、原点在几何中心：bound_box = ±1（不含缩放）
    bbox = [
        [-1.0, -1.0, -1.0], [1.0, -1.0, -1.0], [-1.0, 1.0, -1.0], [1.0, 1.0, -1.0],
        [-1.0, -1.0, 1.0], [1.0, -1.0, 1.0], [-1.0, 1.0, 1.0], [1.0, 1.0, 1.0],
    ]
    pivot = [0.0, 0.0, 0.0]
    # 缩放 1：角点 ±1
    assert cube_origin_from_bbox(bbox, pivot, 1.0, (1.0, 1.0, 1.0)) == [-1.0, -1.0, -1.0]
    # 缩放 2：dimensions=4 → size=4，角点必须同步到 ±2（盒子仍以 pivot 居中）
    assert cube_origin_from_bbox(bbox, pivot, 1.0, (2.0, 2.0, 2.0)) == [-2.0, -2.0, -2.0]
    # 缩放 0.5
    assert cube_origin_from_bbox(bbox, pivot, 1.0, (0.5, 0.5, 0.5)) == [-0.5, -0.5, -0.5]


def test_cube_origin_from_bbox_non_uniform_scale_maps_per_axis():
    """非等比缩放：各轴独立换算，且经 to_bb_vec 轴映射后仍对应正确的 BB 轴。"""
    bbox = [
        [-1.0, -1.0, -1.0], [1.0, -1.0, -1.0], [-1.0, 1.0, -1.0], [1.0, 1.0, -1.0],
        [-1.0, -1.0, 1.0], [1.0, -1.0, 1.0], [-1.0, 1.0, 1.0], [1.0, 1.0, 1.0],
    ]
    # BL 缩放 (2,3,4) → BB 轴序 [-x, z, y] → BB 半长 (2, 4, 3)
    assert cube_origin_from_bbox(bbox, [0.0, 0.0, 0.0], 1.0, (2.0, 3.0, 4.0)) == [-2.0, -4.0, -3.0]


def test_cube_origin_from_bbox_negative_scale_takes_true_min():
    """负缩放（镜像）：带符号相乘后取 min 仍是真实最小角，不会取反。"""
    bbox = [
        [-1.0, -1.0, -1.0], [1.0, -1.0, -1.0], [-1.0, 1.0, -1.0], [1.0, 1.0, -1.0],
        [-1.0, -1.0, 1.0], [1.0, -1.0, 1.0], [-1.0, 1.0, 1.0], [1.0, 1.0, 1.0],
    ]
    # 对称盒子镜像后仍对称：最小角不变
    assert cube_origin_from_bbox(bbox, [0.0, 0.0, 0.0], 1.0, (-2.0, 2.0, 2.0)) == [-2.0, -2.0, -2.0]


def test_scaled_cube_stays_centered_on_pivot():
    """不变量：pivot 在几何中心时，任意缩放下 origin + size/2 == pivot。

    这是「用 S 缩放物体，BB 里盒子大小跟着变且不跑位」的核心契约。
    """
    bbox = [
        [-1.0, -1.0, -1.0], [1.0, -1.0, -1.0], [-1.0, 1.0, -1.0], [1.0, 1.0, -1.0],
        [-1.0, -1.0, 1.0], [1.0, -1.0, 1.0], [-1.0, 1.0, 1.0], [1.0, 1.0, 1.0],
    ]
    pivot = [4.0, 16.0, -8.0]
    for sc in (0.25, 0.5, 1.0, 2.0, 3.7):
        origin = cube_origin_from_bbox(bbox, pivot, 16.0, (sc, sc, sc))
        size = cube_size_from_dims((2.0 * sc, 2.0 * sc, 2.0 * sc), 16.0)
        center = [origin[i] + size[i] / 2.0 for i in range(3)]
        assert all(abs(center[i] - pivot[i]) < 1e-9 for i in range(3)), \
            f"缩放 {sc} 下盒子偏离 pivot：center={center} pivot={pivot}"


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


# ── snap_value（吸附像素网格算子核心；原 validate.py 迁入 2026-08-22）──────


def test_snap_rounds_to_pixel_grid():
    assert snap_value(0.7, 16.0) == pytest.approx(11.0 / 16.0)


def test_snap_is_idempotent_on_aligned_value():
    assert snap_value(0.25, 16.0) == pytest.approx(0.25)
    assert snap_value(snap_value(0.7, 16.0), 16.0) == pytest.approx(11.0 / 16.0)


def test_snap_handles_negative_values():
    # 负坐标同样按 1/scale 步长吸附，不能只对正值生效
    assert snap_value(-0.7, 16.0) == pytest.approx(-11.0 / 16.0)


def test_snap_zero_stays_zero():
    assert snap_value(0.0, 16.0) == 0.0


def test_snap_small_negative_collapses_to_zero():
    assert snap_value(-0.01, 16.0) == pytest.approx(0.0)


def test_snap_scale_non_positive_returns_original():
    # scale<=0：无网格，原值返回而不是除零崩溃
    assert snap_value(0.7, 0.0) == 0.7
    assert snap_value(0.7, -16.0) == 0.7


def test_snap_non_finite_inputs_survive():
    assert math.isnan(snap_value(float("nan"), 16.0))
    assert math.isinf(snap_value(float("inf"), 16.0))
    assert snap_value(0.7, float("inf")) == 0.7
    assert snap_value(0.7, float("nan")) == 0.7


def test_snap_non_numeric_returns_input():
    assert snap_value(None, 16.0) is None


def test_snap_with_scale_one_rounds_to_meters():
    assert snap_value(1.4, 1.0) == pytest.approx(1.0)
    assert snap_value(1.6, 1.0) == pytest.approx(2.0)


def test_frame_to_time_is_mcblend_frame_minus_one_over_fps():
    """mcblend：帧 1 = 0s。不必 24fps：30fps 帧 31 = 1s。"""
    assert frame_to_time(1, 24) == 0.0
    assert abs(frame_to_time(25, 24) - 1.0) < 1e-9
    assert abs(frame_to_time(31, 30) - 1.0) < 1e-9
    assert frame_to_time(0, 24) == 0.0  # 负秒 clamp
    assert abs(time_to_frame(1.0, 30) - 31.0) < 1e-9
    assert time_to_frame(.2083333, 24) == 6
    assert time_to_frame(.2083333, 24, 11) == 16
    assert time_to_frame(.12, 24) == 3.88
    assert time_to_frame(.45, 24) == 11.8
    assert time_to_frame(.20833, 24) != 6
    assert abs(animation_length(250, 24) - 249.0 / 24.0) < 1e-9


def test_effective_fps_divides_fps_base():
    scene = type("S", (), {"render": type("R", (), {"fps": 24, "fps_base": 1.001})()})()
    assert abs(effective_fps(scene) - 24 / 1.001) < 1e-12
    scene24 = type("S", (), {"render": type("R", (), {"fps": 24})()})()
    assert effective_fps(scene24) == 24.0


def test_rot_uv_corner_matches_blockbench_uv_to_local_clockwise():
    """Verify rot_uv_corner is the exact inverse of Blockbench CubeFace.UVToLocal.

    In Blockbench, UVToLocal rotates UV->3D via [lx, ly] = [1 - ly, lx] per 90°
    (clockwise texture rotation on the 3D face). Therefore 3D->UV must satisfy
    UVToLocal(rot_uv_corner(face_corner, q), q) == face_corner for every corner and q.
    """
    from blender_addon.coord import rot_uv_corner

    def bb_uv_to_local(uv_corner, q):
        lx, ly = uv_corner
        for _ in range(q % 4):
            lx, ly = 1 - ly, lx
        return (lx, ly)

    for q in range(4):
        for face_corner in ((0, 0), (1, 0), (1, 1), (0, 1)):
            uv_c = rot_uv_corner(face_corner, q)
            assert bb_uv_to_local(uv_c, q) == face_corner
    # Explicit spot check: at 90° CW, 3D TL (0,0) samples UV SW (0,1); at 270°, UV NE (1,0).
    assert rot_uv_corner((0, 0), 1) == (0, 1)
    assert rot_uv_corner((0, 0), 3) == (1, 0)


def test_camera_preview_coordinates_follow_the_model_origin():
    from blender_addon.coord import camera_from_bb, camera_to_bb

    for centered, offset in ((True, 0), (False, 8)):
        eye = (1.5, 2, -3)
        target = (0.25, -0.5, 1.5)
        camera = camera_to_bb(eye, target, True, centered_grid=centered, zoom=2, fov=55)
        assert camera["position"] == [offset - 24, -48, offset + 32]
        assert camera["target"] == [offset - 4, 24, offset - 8]
        assert (camera["ortho"], camera["zoom"], camera["fov"]) == (True, 2, 55)
        assert camera_from_bb(camera, centered_grid=centered) == (eye, target)
