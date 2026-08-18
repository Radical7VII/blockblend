"""建模规范校验：纯函数（validate.py）+ 面板/算子接线（ui.py）。

validate.py 不 import bpy，可离线全覆盖；ui.py 顶层 import bpy，注入最小 fake。
"""
import math
import sys
import types
from unittest import mock

import pytest

from blender_addon.validate import (
    KIND_GRID, KIND_LOOSE_PARTS, KIND_MESH_ACTION, KIND_NOT_BOX,
    box_center_pivot_offset_bb, check_cube_object, check_cube_object_kinds,
    has_real_problem, snap_value,
)


def _kinds(**over):
    """默认参数 = 一个干净的 1m 立方体（16px 整数尺寸、无动画、单连通）。"""
    kw = dict(name="Cube", vert_count=8, poly_count=6, dims=(1.0, 1.0, 1.0),
              scale=16.0, has_action=False, loose_parts=1)
    kw.update(over)
    return [k for k, _m in check_cube_object_kinds(**kw)]


# ── 干净对象：不该有任何噪声 ──────────────────────────────────────


def test_clean_box_has_no_issues():
    assert _kinds() == []


def test_check_cube_object_returns_messages_not_kinds():
    msgs = check_cube_object(name="Sphere", vert_count=482, poly_count=480,
                             dims=(1.0, 1.0, 1.0), scale=16.0, has_action=False)
    assert len(msgs) == 1
    assert isinstance(msgs[0], str)
    assert "Sphere" in msgs[0]


# ── 规则 1：非盒子网格 ────────────────────────────────────────────


def test_non_box_vert_count_flagged():
    assert KIND_NOT_BOX in _kinds(vert_count=482, poly_count=480)


def test_box_poly_count_alone_flagged():
    # 顶点数凑巧是 8 但只有 5 个面（少一面的开口盒）：同样按包围盒近似
    assert KIND_NOT_BOX in _kinds(poly_count=5)


def test_box_vert_count_alone_flagged():
    assert KIND_NOT_BOX in _kinds(vert_count=9)


def test_message_says_bounding_box_replacement():
    msgs = check_cube_object(name="Sphere", vert_count=482, poly_count=480,
                             dims=(1.0, 1.0, 1.0), scale=16.0, has_action=False)
    # 措辞必须说清「会发生什么」，否则用户无从判断要不要改
    assert "包围盒" in msgs[0]


# ── 规则 2：多个分离部分 ──────────────────────────────────────────


def test_single_part_not_flagged():
    assert KIND_LOOSE_PARTS not in _kinds(loose_parts=1)


def test_multiple_loose_parts_flagged():
    kinds = _kinds(loose_parts=3)
    assert KIND_LOOSE_PARTS in kinds


def test_loose_parts_count_in_message():
    msgs = check_cube_object(name="Merged", vert_count=24, poly_count=18,
                             dims=(1.0, 1.0, 1.0), scale=16.0,
                             has_action=False, loose_parts=3)
    assert any("3" in m for m in msgs)


def test_zero_loose_parts_not_flagged():
    # 空网格：parts=0，不该冒出「含 0 个分离部分」的胡话
    assert KIND_LOOSE_PARTS not in _kinds(loose_parts=0)


# ── 规则 3：mesh 动画 ─────────────────────────────────────────────


def test_mesh_action_flagged():
    assert KIND_MESH_ACTION in _kinds(has_action=True)


def test_no_action_not_flagged():
    assert KIND_MESH_ACTION not in _kinds(has_action=False)


def test_mesh_action_message_mentions_bedrock_limit():
    msgs = check_cube_object(name="Anim", vert_count=8, poly_count=6,
                             dims=(1.0, 1.0, 1.0), scale=16.0, has_action=True)
    assert "忽略" in msgs[0]


# ── 规则 4：像素网格对齐（提示，非错误）──────────────────────────


def test_aligned_dims_not_flagged():
    # 1.0m * 16 = 16px 整数
    assert KIND_GRID not in _kinds(dims=(1.0, 0.5, 0.25))


def test_unaligned_dims_flagged():
    # 0.7m * 16 = 11.2px
    assert KIND_GRID in _kinds(dims=(0.7, 1.0, 1.0))


def test_grid_check_uses_all_three_axes():
    # 只有 Z 轴偏离也要抓到
    assert KIND_GRID in _kinds(dims=(1.0, 1.0, 0.7))


def test_grid_tolerance_absorbs_float_noise():
    # 浮点累积误差（<1e-3 px）不该刷屏
    assert KIND_GRID not in _kinds(dims=(1.0 + 1e-6, 1.0, 1.0))


def test_grid_just_outside_tolerance_flagged():
    # 16px 上偏 2e-3 px：超过 GRID_EPS
    assert KIND_GRID in _kinds(dims=(1.0 + 2e-3 / 16.0, 1.0, 1.0))


def test_grid_check_skipped_when_scale_non_positive():
    # scale<=0 没有网格可言，不能凭空报「不在网格上」
    assert KIND_GRID not in _kinds(dims=(0.7, 0.7, 0.7), scale=0.0)
    assert KIND_GRID not in _kinds(dims=(0.7, 0.7, 0.7), scale=-16.0)


def test_grid_check_skipped_when_dims_missing():
    assert KIND_GRID not in _kinds(dims=None)
    assert KIND_GRID not in _kinds(dims=(1.0, 1.0))


def test_grid_check_skipped_for_non_finite_dims():
    assert KIND_GRID not in _kinds(dims=(float("inf"), 1.0, 1.0))
    assert KIND_GRID not in _kinds(dims=(float("nan"), 1.0, 1.0))


def test_grid_message_is_a_hint_not_an_error():
    msgs = check_cube_object(name="Odd", vert_count=8, poly_count=6,
                             dims=(0.7, 1.0, 1.0), scale=16.0, has_action=False)
    # README：「cube 的 size 保留小数，不强制取整」——措辞不能写成报错
    assert "提示不是" in msgs[0]
    assert "错误" in msgs[0]


# ── 规则叠加与严重度 ─────────────────────────────────────────────


def test_all_rules_can_fire_together():
    kinds = _kinds(vert_count=482, poly_count=480, loose_parts=2,
                   has_action=True, dims=(0.7, 0.7, 0.7))
    assert set(kinds) == {KIND_NOT_BOX, KIND_LOOSE_PARTS, KIND_MESH_ACTION,
                          KIND_GRID}


def test_has_real_problem_false_for_grid_hint_only():
    kinds = check_cube_object_kinds(name="Odd", vert_count=8, poly_count=6,
                                    dims=(0.7, 1.0, 1.0), scale=16.0,
                                    has_action=False)
    assert has_real_problem(kinds) is False


def test_has_real_problem_true_for_shape_change():
    kinds = check_cube_object_kinds(name="Sphere", vert_count=482,
                                    poly_count=480, dims=(1.0, 1.0, 1.0),
                                    scale=16.0, has_action=False)
    assert has_real_problem(kinds) is True


def test_empty_name_does_not_crash():
    msgs = check_cube_object(name="", vert_count=482, poly_count=480,
                             dims=(1.0, 1.0, 1.0), scale=16.0, has_action=False)
    assert msgs and "(未命名)" in msgs[0]


# ── snap_value ───────────────────────────────────────────────────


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


# ── ui.py 接线：面板便宜扫描 + 两个算子 ──────────────────────────


@pytest.fixture
def ui():
    """ui.py 顶层 import bpy：注入最小 fake。

    Panel/Operator 必须是真类（MagicMock 实例不能当基类），偏好设置留空
    让 `_scale()` 走 16.0 回退分支。

    必须走 conftest 的 isolated_addon_import：只 pop sys.modules 不够，
    `from blender_addon import ui` 会优先取包属性上残留的旧模块（绑着别的
    测试文件的 bpy 桩，`_scale()` 返回 MagicMock）——整套跑时才暴露。
    """
    from conftest import isolated_addon_import
    fake = types.ModuleType("bpy")
    fake.types = types.SimpleNamespace(
        Panel=type("Panel", (), {}), Operator=type("Operator", (), {}))
    # BlockBlendInflateOperator 的类注解（value: bpy.props.FloatProperty）
    # 在类体求值：桩缺了 import ui 直接炸，全部 operator 用例 collection 失败
    #（2026-08-13 inflate 功能加了 operator，桩没跟上，基线即红）。
    fake.props = types.SimpleNamespace(
        FloatProperty=lambda **kw: mock.MagicMock())
    fake.context = types.SimpleNamespace(
        preferences=types.SimpleNamespace(addons={}))
    fake.utils = types.SimpleNamespace(
        register_class=lambda c: None, unregister_class=lambda c: None)
    with isolated_addon_import(fake, "blender_addon.ui") as mods:
        yield mods["ui"]


def _obj(name, *, verts=8, polys=6, dims=(1.0, 1.0, 1.0), loc=(0.0, 0.0, 0.0),
         otype='MESH', action=None):
    mesh = types.SimpleNamespace(vertices=[None] * verts,
                                 polygons=[None] * polys)
    anim = types.SimpleNamespace(action=action) if action is not None else None
    return types.SimpleNamespace(name=name, type=otype, data=mesh, mode='OBJECT',
                                 dimensions=list(dims), location=list(loc),
                                 animation_data=anim)


def _scene(objs):
    return types.SimpleNamespace(objects=objs, blockblend_validation="")


def _run(op, scene, selected=()):
    reports = []
    op.report = lambda level, msg: reports.append((set(level), msg))
    ctx = types.SimpleNamespace(scene=scene, selected_objects=list(selected))
    return op.execute(ctx), reports


def test_scan_cheap_flags_non_box_and_skips_non_mesh(ui):
    scene = _scene([_obj("Sphere", verts=482, polys=480),
                    _obj("Bone", otype='EMPTY'),
                    _obj("Good")])
    msgs = ui._scan_cheap(scene, 16.0)
    assert len(msgs) == 1 and "Sphere" in msgs[0]


def test_scan_cheap_is_bounded(ui):
    # draw() 每次重绘都跑，必须有上界，否则大场景拖慢视口
    scene = _scene([_obj(f"S{i}", verts=482, polys=480) for i in range(10)])
    assert len(ui._scan_cheap(scene, 16.0, limit=3)) == 3


def test_scan_cheap_never_reports_loose_parts(ui):
    # 连通分量要遍历边（贵），便宜扫描一律按 1 传，不能在 draw 里冒出来
    scene = _scene([_obj("Merged", verts=16, polys=12)])
    msgs = ui._scan_cheap(scene, 16.0)
    assert all("互不相连" not in m for m in msgs)


def test_loose_parts_degrades_to_one_without_bmesh(ui):
    # 离线无 bmesh：少报不误报，且不能把整次校验炸掉
    assert ui._loose_parts(_obj("Cube")) == 1


def test_validate_operator_stores_result_and_warns(ui):
    scene = _scene([_obj("Sphere", verts=482, polys=480), _obj("Good")])
    result, reports = _run(ui.BlockBlendValidateOperator(), scene)
    assert result == {'FINISHED'}
    assert "1/2" in scene.blockblend_validation
    assert "Sphere" in scene.blockblend_validation
    assert reports[0][0] == {'WARNING'}


def test_validate_operator_grid_hint_is_info_not_warning(ui):
    # README：size 保留小数不强制取整——只有网格提示时不该报成警告
    scene = _scene([_obj("Odd", dims=(0.7, 1.0, 1.0))])
    _result, reports = _run(ui.BlockBlendValidateOperator(), scene)
    assert reports[0][0] == {'INFO'}


def test_validate_operator_clean_scene_reports_ok(ui):
    scene = _scene([_obj("Good")])
    _result, reports = _run(ui.BlockBlendValidateOperator(), scene)
    assert reports[0][0] == {'INFO'}
    assert "均正常" in scene.blockblend_validation


def test_validate_operator_uses_loose_parts(ui, monkeypatch):
    # 完整扫描必须真的花钱算连通分量（便宜扫描看不见这条）
    monkeypatch.setattr(ui, "_loose_parts", lambda obj: 3)
    scene = _scene([_obj("Merged")])
    _result, reports = _run(ui.BlockBlendValidateOperator(), scene)
    assert "互不相连" in scene.blockblend_validation
    assert reports[0][0] == {'WARNING'}


def test_snap_operator_snaps_selected_only(ui):
    target = _obj("A", dims=(0.7, 1.0, 1.0), loc=(0.3, 0.0, 0.0))
    other = _obj("B", dims=(0.7, 1.0, 1.0), loc=(0.3, 0.0, 0.0))
    scene = _scene([target, other])
    result, reports = _run(ui.BlockBlendSnapOperator(), scene, selected=[target])
    assert result == {'FINISHED'}
    assert target.dimensions[0] == pytest.approx(11.0 / 16.0)
    assert target.location[0] == pytest.approx(5.0 / 16.0)
    assert other.dimensions[0] == 0.7  # 未选中不动
    assert "选中" in reports[0][1]


def test_snap_operator_falls_back_to_whole_scene(ui):
    obj = _obj("A", dims=(0.7, 1.0, 1.0))
    scene = _scene([obj, _obj("Bone", otype='EMPTY')])
    _result, reports = _run(ui.BlockBlendSnapOperator(), scene)
    assert obj.dimensions[0] == pytest.approx(11.0 / 16.0)
    assert "全场景" in reports[0][1]


def test_snap_operator_never_collapses_a_dimension_to_zero(ui):
    # 0.02m*16=0.32px → round 到 0：吸附成 0 会把对象压成一个面且吸不回来
    obj = _obj("Thin", dims=(0.02, 1.0, 1.0))
    _result, _reports = _run(ui.BlockBlendSnapOperator(), _scene([obj]))
    assert obj.dimensions[0] == 0.02


def test_snap_operator_rejects_non_positive_scale(ui, monkeypatch):
    monkeypatch.setattr(ui, "_scale", lambda: 0.0)
    obj = _obj("A", dims=(0.7, 1.0, 1.0))
    result, reports = _run(ui.BlockBlendSnapOperator(), _scene([obj]))
    assert result == {'CANCELLED'}
    assert obj.dimensions[0] == 0.7
    assert reports[0][0] == {'ERROR'}


def test_new_operators_are_registered(ui):
    # 忘记进 _classes = 面板按钮点了报 "operator not found"
    assert ui.BlockBlendValidateOperator in ui._classes
    assert ui.BlockBlendSnapOperator in ui._classes


class _CubeObj(dict):
    """支持 obj["key"] 的最小 mesh 对象桩（真实 bpy 对象即 dict-like）。"""
    def __init__(self, name):
        super().__init__()
        self.name = name
        self.type = 'MESH'


def test_inflate_operator_sets_property_on_selected(ui):
    """inflate 写对象自定义属性（serializer 正向读它发给 BB）。

    没有这个入口的话 inflate 字段用户根本改不到，正向同步等于摆设。
    """
    op = ui.BlockBlendInflateOperator()
    op.value = 2.5
    x, y = _CubeObj("A"), _CubeObj("B")
    result, _ = _run(op, _scene([x, y]), selected=[x, y])
    assert result == {'FINISHED'}
    assert x["blockblend_inflate"] == 2.5
    assert y["blockblend_inflate"] == 2.5


def test_inflate_operator_requires_mesh_selection(ui):
    """没有 mesh 可作用时明确报错，而不是静默什么都不做。"""
    op = ui.BlockBlendInflateOperator()
    op.value = 1.0
    ctx = types.SimpleNamespace(scene=_scene([]), selected_objects=[], object=None)
    reports = []
    op.report = lambda level, msg: reports.append((set(level), msg))
    assert op.execute(ctx) == {'CANCELLED'}
    assert reports[0][0] == {'ERROR'}


def test_inflate_operator_is_registered(ui):
    assert ui.BlockBlendInflateOperator in ui._classes

# ── box_center_pivot_offset_bb：盒体中心相对枢轴偏移 ───────────────


def _aabb(mn, mx):
    """BL 轴序 AABB 的 8 角（与 bpy bound_box 同构：原点在对象 origin）。"""
    x0, y0, z0 = mn
    x1, y1, z1 = mx
    return [(x0, y0, z0), (x1, y0, z0), (x0, y1, z0), (x1, y1, z0),
            (x0, y0, z1), (x1, y0, z1), (x0, y1, z1), (x1, y1, z1)]


def test_pivot_at_box_center_is_zero_offset():
    # 盒体以原点为中心：pivot 就在盒体中心
    assert box_center_pivot_offset_bb(_aabb((-1, -1, -1), (1, 1, 1)), 16.0) == [0.0, 0.0, 0.0]


def test_box_above_pivot_maps_to_bb_y():
    # 盒体在 BL Z 正侧（BB Y 正侧），中心在 z=1 → BB y = +16px
    assert box_center_pivot_offset_bb(_aabb((-2, -1, 0), (2, 1, 2)), 16.0) == [0.0, 16.0, 0.0]


def test_box_below_pivot_negative_bb_y():
    # 盒体在 BL z 负侧（BB y 负侧），中心 z=-1 → BB y = -16px
    assert box_center_pivot_offset_bb(_aabb((-2, -1, -2), (2, 1, 0)), 16.0) == [0.0, -16.0, 0.0]


def test_box_positive_bl_x_maps_to_negative_bb_x():
    # BL x 正侧 → BB x 翻号（-x）
    assert box_center_pivot_offset_bb(_aabb((2, -1, -1), (4, 1, 1)), 16.0) == [-48.0, 0.0, 0.0]


def test_box_positive_bl_y_maps_to_bb_z():
    # BL y 正侧 → BB z 正侧（中心 y=1 → BB z=16px）
    assert box_center_pivot_offset_bb(_aabb((-1, 0, -1), (1, 2, 1)), 16.0) == [0.0, 0.0, 16.0]


def test_offset_respects_scale():
    assert box_center_pivot_offset_bb(_aabb((-1, -1, 0), (1, 1, 2)), 8.0) == [0.0, 8.0, 0.0]


def test_offset_none_for_empty_bound_box():
    assert box_center_pivot_offset_bb(None) is None
    assert box_center_pivot_offset_bb([]) is None


def test_degenerate_sheet_still_computes_center():
    # z=0 薄片：该轴中心 0，其余轴正常
    assert box_center_pivot_offset_bb(_aabb((-2, -1, 0), (2, 1, 0)), 16.0) == [0.0, 0.0, 0.0]
