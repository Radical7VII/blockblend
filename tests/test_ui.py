"""ui.py 接线：吸附像素网格 + inflate 算子（fake bpy 注入）。

ui.py 顶层 import bpy，注入最小 fake。检查模型（validate）功能已移除
（2026-08-22），这里只保留仍在用的算子接线。
"""
import math
import types
from unittest import mock

import pytest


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
        Panel=type("Panel", (), {}),
        Operator=type("Operator", (), {}),
        UIList=type("UIList", (), {}),
        Scene=type("Scene", (), {}),
    )
    # BlockBlendInflateOperator / BlockBlendPushOperator / register() 的属性桩
    fake.props = types.SimpleNamespace(
        FloatProperty=lambda **kw: mock.MagicMock(),
        StringProperty=lambda **kw: mock.MagicMock(),
        BoolProperty=lambda **kw: mock.MagicMock(),
        IntProperty=lambda **kw: mock.MagicMock(),
    )
    fake.context = types.SimpleNamespace(
        preferences=types.SimpleNamespace(addons={}))
    fake.utils = types.SimpleNamespace(
        register_class=lambda c: None, unregister_class=lambda c: None)
    with isolated_addon_import(fake, "blender_addon.ui") as mods:
        yield mods["ui"]


def _obj(name, *, dims=(1.0, 1.0, 1.0), loc=(0.0, 0.0, 0.0), otype='MESH'):
    mesh = types.SimpleNamespace(vertices=[None] * 8, polygons=[None] * 6)
    return types.SimpleNamespace(name=name, type=otype, data=mesh, mode='OBJECT',
                                 dimensions=list(dims), location=list(loc),
                                 animation_data=None)


def _scene(objs):
    return types.SimpleNamespace(objects=objs)


def _run(op, scene, selected=()):
    reports = []
    op.report = lambda level, msg: reports.append((set(level), msg))
    ctx = types.SimpleNamespace(scene=scene, selected_objects=list(selected))
    return op.execute(ctx), reports


# ── 吸附像素网格 ──────────────────────────────────────────────────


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


def test_snap_operator_is_registered(ui):
    # 忘记进 _classes = 面板按钮点了报 "operator not found"
    assert ui.BlockBlendSnapOperator in ui._classes


# ── 推送到 Blockbench（手动全量推送，2026-08-22）───────────────────


def _stub_watcher(monkeypatch, suspend=0):
    """把 blender_addon.watcher 换成最小桩（operator 内 `from . import watcher`）。

    conftest 的 isolated_addon_import 会在 fixture 退出时 purge 掉 sys.modules
    里的 blender_addon.*，monkeypatch 还原时条目可能已被清掉——setitem/setattr
    的还原宽容处理（try/except）。
    """
    import sys
    import types
    import blender_addon
    stub = types.ModuleType("blender_addon.watcher")
    stub._suspend_depth = suspend
    calls = []
    stub.sync_now = lambda manual=False, full=False: calls.append((manual, full))
    try:
        monkeypatch.setitem(sys.modules, "blender_addon.watcher", stub)
    except KeyError:
        pass
    try:
        monkeypatch.setattr(blender_addon, "watcher", stub)
    except AttributeError:
        pass
    return calls


def test_push_operator_calls_sync_now_full(ui, monkeypatch):
    """手动推送 = 全量对齐（sync_now(manual=True)），与开关状态无关。"""
    calls = _stub_watcher(monkeypatch)
    result, reports = _run(ui.BlockBlendPushOperator(), _scene([]))
    assert result == {'FINISHED'}
    assert calls == [(True, True)], "必须走 sync_now 全量推送路径（manual=True）"
    assert reports[0][0] == {'INFO'}


def test_push_operator_cancels_while_import_in_flight(ui, monkeypatch):
    """导入进行中（suspend）推送会被取消：半成品覆盖 BB 比不推更糟。"""
    calls = _stub_watcher(monkeypatch, suspend=1)
    result, reports = _run(ui.BlockBlendPushOperator(), _scene([]))
    assert result == {'CANCELLED'}
    assert calls == []
    assert reports[0][0] == {'WARNING'}


def test_push_operator_is_registered(ui):
    assert ui.BlockBlendPushOperator in ui._classes


# ── inflate 算子 ──────────────────────────────────────────────────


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


# ── File > Import 菜单（2026-08-23：离线导入不再占 N 面板按钮）────────


def test_import_operator_is_registered(ui):
    """菜单引用的算子必须在 _classes 里（漏注册 → 菜单项点了报
    "operator not found"）。"""
    assert ui.BlockBlendImportJsonOperator in ui._classes


def test_panel_is_registered(ui):
    """N 面板必须注册（回归 2026-08-23：改动 _classes 时 fuzzy 匹配把
    BlockBlendPanel 吞掉 → 整个面板消失）。"""
    assert ui.BlockBlendPanel in ui._classes


def test_menu_func_import_adds_operator(ui):
    """File > Import 菜单回调：只注册 blockblend.import_json 一个项。"""
    layout = mock.MagicMock()
    ui.menu_func_import(types.SimpleNamespace(layout=layout), None)
    layout.operator.assert_called_once_with(
        "blockblend.import_json", text="BlockBlend (.bbmodel / .json)",
        icon='FILE_FOLDER')


def test_register_attaches_file_import_menu(ui):
    """register() 挂菜单回调到 File > Import，unregister() 摘除（配对）。"""
    appended, removed = [], []
    menu_cls = mock.MagicMock()
    menu_cls.append.side_effect = lambda f: appended.append(f)
    menu_cls.remove.side_effect = lambda f: removed.append(f)
    with mock.patch.object(ui.bpy.types, "TOPBAR_MT_file_import", menu_cls,
                           create=True):
        ui.register()
        ui.unregister()
    assert ui.menu_func_import in appended, "register 必须挂菜单回调"
    assert ui.menu_func_import in removed, "unregister 必须摘除（防重复）"


def test_inflate_operator_updates_mcblend_meta_and_requests_sync(ui, monkeypatch):
    """mcblend cube 设置 inflate 时更新 blockblend_bb['inflate'] 并触发确认同步。"""
    import sys
    import blender_addon
    stub = types.ModuleType("blender_addon.watcher")
    synced = []
    stub._request_sync = lambda: synced.append(True)
    monkeypatch.setitem(sys.modules, "blender_addon.watcher", stub)
    monkeypatch.setattr(blender_addon, "watcher", stub, raising=False)

    op = ui.BlockBlendInflateOperator()
    op.value = 1.5
    cube = _CubeObj("C")
    cube["blockblend_bb"] = {"id": "c1", "inflate": 0.0}
    scene = types.SimpleNamespace(objects=[cube], blockblend_enabled=True)
    result, _ = _run(op, scene, selected=[cube])
    assert result == {'FINISHED'}
    assert cube["blockblend_bb"]["inflate"] == 1.5
    assert cube["blockblend_inflate"] == 1.5
    assert synced == [True]


def test_snap_operator_accounts_for_bone_tail_on_mcblend_cube(ui):
    """BONE 父子关系的 mcblend cube 吸附 Y 轴时扣除 BONE_TAIL_LENGTH（0.3），落回整数像素。"""
    arm = types.SimpleNamespace(name="Rig", type='ARMATURE')
    cube = _CubeObj("Cube")
    cube.dimensions = [1.0, 1.0, 1.0]
    # BB Y = 2.1px -> bl_y = 2.1/16 - 0.3; 吸附到 2px -> bl_y = 2/16 - 0.3
    cube.location = [0.0, 2.1 / 16.0 - 0.3, 0.0]
    cube.parent = arm
    cube.parent_type = 'BONE'
    cube.parent_bone = 'body'
    cube["blockblend_bb"] = {"id": "c1"}
    result, _ = _run(ui.BlockBlendSnapOperator(), _scene([arm, cube]), selected=[cube])
    assert result == {'FINISHED'}
    assert cube.location[1] == pytest.approx(2.0 / 16.0 - 0.3)


def test_push_operator_forwards_force_rebind(ui, monkeypatch):
    import sys
    import blender_addon
    stub = types.ModuleType("blender_addon.watcher")
    stub._suspend_depth = 0
    calls = []
    stub.sync_now = lambda **kw: calls.append(kw)
    monkeypatch.setitem(sys.modules, "blender_addon.watcher", stub)
    monkeypatch.setattr(blender_addon, "watcher", stub, raising=False)

    op = ui.BlockBlendPushOperator()
    op.force_rebind = True
    result, _ = _run(op, _scene([]))
    assert result == {'FINISHED'}
    assert calls == [{"manual": True, "full": True, "force_rebind": True}]


def test_clear_error_operator_clears_conflict_state(ui):
    scene = types.SimpleNamespace(
        objects=[],
        blockblend_last_error="HTTP 409: mismatch",
        blockblend_conflict_code="project_mismatch",
        blockblend_conflict_detail="OtherModel",
    )
    result, _ = _run(ui.BlockBlendClearErrorOperator(), scene)
    assert result == {'FINISHED'}
    assert scene.blockblend_last_error == ""
    assert scene.blockblend_conflict_code == ""
    assert scene.blockblend_conflict_detail == ""


def test_stage_old_model_restores_on_cancel_and_deletes_on_finish(ui):
    arm = _CubeObj("Rig")
    arm.type = 'ARMATURE'
    arm.hide_viewport = False
    arm["blockblend_bb_bones"] = {"body": {"id": "b1"}}
    cube = _CubeObj("C")
    cube.parent = arm
    cube.parent_type = 'BONE'
    cube.hide_viewport = False
    cube["blockblend_bb"] = {"id": "c1"}
    hidden_cube = _CubeObj("H")
    hidden_cube.parent = arm
    hidden_cube.parent_type = 'BONE'
    hidden_cube.hide_viewport = True
    hidden_cube["blockblend_bb"] = {"id": "c2"}
    scene = _scene([arm, cube, hidden_cube])

    staged = ui._stage_old_model(scene, arm)
    assert arm.hide_viewport is True
    assert cube.hide_viewport is True
    assert hidden_cube.hide_viewport is True
    ui._restore_staged_model(staged)
    assert arm.hide_viewport is False
    assert cube.hide_viewport is False
    assert hidden_cube.hide_viewport is True
