"""ui.py 接线：吸附像素网格 + inflate 算子（fake bpy 注入）。

ui.py 顶层 import bpy，注入最小 fake。检查模型（validate）功能已移除
（2026-08-22），这里只保留仍在用的算子接线。
"""
import math
import types
from unittest import mock

import pytest
import numpy  # Load the C extension once, before isolated_addon_import restores sys.modules.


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
        AddonPreferences=type("AddonPreferences", (), {}),
        Scene=type("Scene", (), {}),
    )
    # BlockBlendInflateOperator / BlockBlendPushOperator / register() 的属性桩
    fake.props = types.SimpleNamespace(
        FloatProperty=lambda **kw: mock.MagicMock(),
        FloatVectorProperty=lambda **kw: mock.MagicMock(),
        StringProperty=lambda **kw: mock.MagicMock(),
        BoolProperty=lambda **kw: mock.MagicMock(),
        IntProperty=lambda **kw: mock.MagicMock(),
        EnumProperty=lambda **kw: mock.MagicMock(),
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
    """Both offline import paths are available without a preview session."""
    layout = mock.MagicMock()
    ui.menu_func_import(types.SimpleNamespace(layout=layout), None)
    layout.operator.assert_any_call(
        "blockblend.import_json", text="BlockBlend (.bbmodel / .json)",
        icon='FILE_FOLDER')
    layout.operator.assert_any_call("blockblend.import_animation", icon='ACTION')
    items = [types.SimpleNamespace() for _ in range(3)]
    layout.operator.side_effect = items
    ui.menu_func_export(types.SimpleNamespace(layout=layout), None)
    assert [op.kind for op in items] == ['bbmodel', 'geo', 'current']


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


def _native_context(mode='ACTION'):
    from blender_addon import animlib
    action = _CubeObj("Walk")
    animlib.init_managed_action(action, "Walk", "walk", loop="hold")
    action.use_frame_range = True
    arm = _CubeObj("Rig")
    arm.type = 'ARMATURE'
    arm["blockblend_bb_bones"] = {"body": {"pivot": [0, 1.25, 0], "rotation": [0, 0, 0]}}
    animlib.store(arm, [{"id": "walk", "name": "Walk", "loop": "hold"}])
    arm.animation_data = types.SimpleNamespace(action=action)
    scene = types.SimpleNamespace(objects=[arm], blockblend_molang_preview=False)
    return types.SimpleNamespace(scene=scene, object=arm,
                                 space_data=types.SimpleNamespace(mode=mode)), action


def test_action_editor_header_and_sidebar(ui):
    from blender_addon import molang_ui
    context, action = _native_context()
    layout = mock.MagicMock()
    panel = ui.BLOCKBLEND_PT_action_editor
    assert (panel.bl_space_type, panel.bl_region_type, panel.bl_category) == (
        'DOPESHEET_EDITOR', 'UI', 'BlockBlend')
    assert panel.poll(context)
    assert panel in ui._classes
    ui.draw_action_header(types.SimpleNamespace(layout=layout), context)
    assert layout.row.return_value.operator.call_args_list == [
        mock.call("blockblend.anim_find", text="", icon='VIEWZOOM'),
        mock.call("blockblend.anim_loop", text="保持")]

    layout.reset_mock()
    panel.draw(types.SimpleNamespace(layout=layout), context)
    for field in ("loop", "anim_time_update", "blend_weight", "start_delay", "loop_delay"):
        assert any(call.args[:2] == (context.scene, f"blockblend_anim_{field}")
                   for call in layout.prop.call_args_list)
    assert not any(call.args[:2] == (action, "frame_end")
                   for call in layout.row.return_value.prop.call_args_list)
    for operator in ("anim_new", "anim_dup", "anim_rename", "anim_delete"):
        assert not any(call.args[0] == f"blockblend.{operator}"
                       for call in layout.row.return_value.operator.call_args_list)
    edit = layout.box.return_value.column.return_value.row.return_value
    assert edit.operator.call_args.args[0] == "blockblend.molang_edit"
    assert molang_ui.BlockBlendMolangPanel.bl_space_type == 'GRAPH_EDITOR'
    assert molang_ui.BlockBlendMolangPanel.poll(context)

    context.space_data.mode = 'DOPESHEET'
    layout.reset_mock()
    ui.draw_action_header(types.SimpleNamespace(layout=layout), context)
    assert not panel.poll(context)
    assert not layout.mock_calls


def test_native_properties_panels_poll_and_draw(ui):
    obj_panel = ui.BLOCKBLEND_PT_object_cube
    bone_panel = ui.BLOCKBLEND_PT_bone_props
    context, _ = _native_context()
    context.bone = types.SimpleNamespace(name="body")
    layout = mock.MagicMock()
    panel = types.SimpleNamespace(layout=layout)
    assert bone_panel.poll(context)
    bone_panel.draw(panel, context)
    layout.prop.assert_called_once_with(context.bone, "blockblend_group_hidden")
    assert "1.25" in layout.label.call_args_list[0].kwargs["text"]
    assert not obj_panel.poll(context)

    cube = context.object = _CubeObj("Cube")
    assert not obj_panel.poll(context)
    assert not bone_panel.poll(context)
    cube["blockblend_bb"] = {"id": "cube"}
    assert obj_panel.poll(context)
    layout.reset_mock()
    obj_panel.draw(panel, context)
    assert layout.prop.call_args_list == [
        mock.call(cube, "blockblend_cube_inflate"), mock.call(cube, "blockblend_cube_mirror")]
    cube["blockblend_bb"]["type"] = "mesh"
    layout.reset_mock()
    obj_panel.draw(panel, context)
    layout.prop.assert_called_once_with(cube, "blockblend_mesh_shading")


def test_deselected_pose_bone_is_not_a_marker_parent(ui):
    ctx, _ = _native_context()
    arm = ctx.object
    arm.mode = 'POSE'
    pose = ctx.active_pose_bone = types.SimpleNamespace(name="body", select=False)
    arm.pose = types.SimpleNamespace(bones={"body": pose})
    bone = types.SimpleNamespace(name="body")
    bones = types.SimpleNamespace(active=bone, get={"body": bone}.get)
    assert ui._selected_model_bone(ctx, arm, bones) is None
    pose.select = True
    assert ui._selected_model_bone(ctx, arm, bones) is bone


def test_marker_binding_uses_parent_action_and_preserves_scope_without_action(ui):
    context, action = _native_context()
    arm = context.object
    marker = context.object = _CubeObj("Trail")
    marker.type = 'EMPTY'
    marker.parent = arm
    marker["blockblend_type"] = "trail"
    marker["blockblend_action_id"] = ""
    op = ui.BlockBlendBindMarker()
    op.report = mock.Mock()
    op.all_actions = False
    assert op.execute(context) == {'FINISHED'}
    action.name = "Renamed"
    assert marker["blockblend_action_id"] == "walk"
    arm.animation_data.action = None
    assert op.execute(context) == {'CANCELLED'}
    assert marker["blockblend_action_id"] == "walk"
    op.all_actions = True
    assert op.execute(context) == {'FINISHED'}
    assert marker["blockblend_action_id"] == ""


def test_native_ui_callbacks_pair_on_unregister(ui):
    with mock.patch.multiple(ui.bpy.types, create=True,
                             TOPBAR_MT_file_export=mock.MagicMock(),
                             DOPESHEET_HT_header=mock.MagicMock(),
                             VIEW3D_MT_mesh_add=mock.MagicMock(),
                             VIEW3D_MT_add=mock.MagicMock(),
                             VIEW3D_MT_pose=mock.MagicMock(),
                             VIEW3D_MT_edit_armature=mock.MagicMock()):
        ui.register()
        ui.unregister()
        for name, callback in ui._UI_CALLBACKS[1:]:
            menu = getattr(ui.bpy.types, name)
            menu.append.assert_called_once_with(callback)
            menu.remove.assert_called_once_with(callback)


def test_pixel_cube_and_mirror_helpers():
    from blender_addon import modeling
    verts, faces = modeling.pixel_box((4, 6, 8), 16)
    assert len(set(verts)) == 8
    assert len(faces) == 6 and all(len(set(face)) == 4 for face in faces)
    assert tuple(max(v[i] for v in verts) for i in range(3)) == (0.125, 0.25, 0.1875)
    assert set(map(modeling.reflected_x, verts)) == set(verts)
    assert modeling.reflected_rotation((1, 2, 3)) == (1, -2, -3)
    assert modeling.mirrored_name("Left_Hand.L.001") == "Right_Hand.R.001"
    assert modeling.mirrored_name("bright") == "bright"
    assert modeling.mirrored_name("LeftArm") == "RightArm"
    source, mirrored = {}, {}
    modeling.assign_cube_id(source, {"mirror": False})
    modeling.assign_cube_id(mirrored, dict(source["blockblend_bb"], mirror=True))
    assert source["blockblend_id"] != mirrored["blockblend_id"]
    for obj in (source, mirrored):
        assert obj["blockblend_id"] == obj["blockblend_bb"]["id"]
    assert not source["blockblend_bb"]["mirror"]
    with pytest.raises(ValueError):
        modeling.pixel_box((4, 6, 8), 0)


def test_viewport_panel_limits_animation_to_summary_and_exposes_tools(ui):
    from blender_addon import model_ui
    context, _ = _native_context()
    scene = context.scene
    scene.blockblend_manual_bounds = False
    scene.blockblend_numeric = True
    scene.blockblend_enabled = False
    scene.blockblend_last_error = ""
    scene.blockblend_last_sync = ""
    scene.blockblend_anim_warning = ""
    scene.tool_settings = types.SimpleNamespace(use_snap=False)
    scene.blockblend_model_hint = ""
    cube = context.object = context.active_object = _CubeObj("Cube")
    cube["blockblend_bb"] = {"id": "cube"}
    cube.mode = context.mode = 'OBJECT'
    cube.data = types.SimpleNamespace(materials=[])
    cube.parent = scene.objects[0]
    layout = mock.MagicMock()
    panel = types.SimpleNamespace(layout=layout)
    ui.BlockBlendPanel.draw(panel, context)
    layout.template_list.assert_not_called()
    layout.row.return_value.operator.assert_any_call("blockblend.import_animation", text="导入动画", icon='ACTION')
    assert model_ui.BlockBlendModelPanel.poll(context)
    model_ui.BlockBlendModelPanel.draw(panel, context)
    layout.prop.assert_any_call(cube, "blockblend_cube_inflate", text="外扩 (px)")
    layout.row.return_value.operator.assert_any_call("blockblend.mirror_selected", icon='MOD_MIRROR')
    assert ui.BlockBlendExportPanel.poll(context)
    ui.BlockBlendExportPanel.draw(panel, context)
    layout.prop.assert_any_call(context.scene.objects[0].animation_data.action, 'blockblend_export_group')
    operators = [call.args[0] for call in layout.mock_calls if call[0].endswith('operator')]
    for name in ('import_json', 'texture_template', 'mirror_selected', 'open_action_editor'):
        assert operators.count('blockblend.' + name) == 1
    assert operators.count('blockblend.export_asset') == len(ui._EXPORT_KINDS)
    assert not any(call.args[1] == 'blockblend_sync_camera' for call in layout.prop.call_args_list)
    ui.BlockBlendMorePanel.draw(panel, context)
    layout.prop.assert_any_call(scene, "blockblend_sync_camera")
    drawn_props = {call.args[1] for call in layout.prop.call_args_list if len(call.args) >= 2}
    for low_freq in (
        "blockblend_bb_auto_sync",
        "blockblend_live_pose",
        "blockblend_sync_selection",
        "blockblend_auto_pose_position",
        "blockblend_replace_on_pull",
    ):
        assert low_freq not in drawn_props
    layout.operator.assert_any_call("blockblend.anim_find", text="Walk · 保持", icon='VIEWZOOM')
    layout.row.return_value.operator.assert_any_call("preferences.addon_show", text="", icon='PREFERENCES')
    assert not any(call.args[0] in {'blockblend.add_cube', 'blockblend.new_model',
                                    'blockblend.anim_new', 'blockblend.anim_dup'}
                   for call in layout.row.return_value.operator.call_args_list)
    assert 'VIEW3D_MT_mesh_add' not in dict(ui._UI_CALLBACKS)


def test_preferences_panel_exposes_low_frequency_toggles():
    from conftest import isolated_addon_import
    fake = types.ModuleType("bpy")
    fake.types = types.SimpleNamespace(
        AddonPreferences=type("AddonPreferences", (), {}),
        Scene=type("Scene", (), {}),
        Object=type("Object", (), {}),
        Bone=type("Bone", (), {}),
    )
    fake.props = types.SimpleNamespace(
        FloatProperty=lambda **kw: mock.MagicMock(),
        StringProperty=lambda **kw: mock.MagicMock(),
        BoolProperty=lambda **kw: mock.MagicMock(),
        IntProperty=lambda **kw: mock.MagicMock(),
        EnumProperty=lambda **kw: mock.MagicMock(),
        PointerProperty=lambda **kw: mock.MagicMock(),
    )
    with isolated_addon_import(fake, "blender_addon.props") as mods:
        prefs = mods["props"].BlockBlendPreferences()
        layout = mock.MagicMock()
        prefs.layout = layout
        prefs.draw(types.SimpleNamespace())
        drawn = {call.args[1] for call in layout.box.return_value.prop.call_args_list}
        for key in (
            "blockblend_port", "blockblend_scale", "blockblend_debounce_ms",
            "blockblend_bb_auto_sync", "blockblend_replace_on_pull",
            "blockblend_auto_pose_position", "blockblend_live_pose",
            "blockblend_sync_selection", "blockblend_sync_camera",
            "blockblend_debug", "blockblend_max_cubes",
        ):
            assert key in drawn
