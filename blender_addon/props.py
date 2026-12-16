"""属性与偏好设置。需在真实 bpy 环境注册。"""
import bpy


def _workspace_visibility(self, context):
    if context.scene and context.view_layer and hasattr(context.scene, 'blockblend_isolate_models'):
        from .workspace_ui import show_active
        show_active(context.scene, context)


class BlockBlendPreferences(bpy.types.AddonPreferences):
    bl_idname = __package__
    workspace_directory: bpy.props.StringProperty(name="默认组件目录", subtype='DIR_PATH')
    workspace_isolate: bpy.props.BoolProperty(name="切换时仅显示活动组件模型", default=True,
                                              update=_workspace_visibility)
    workspace_default_size: bpy.props.IntProperty(name="默认缩略图大小", default=96, min=32, max=256)
    workspace_material_preview: bpy.props.BoolProperty(
        name="打开带贴图模型时从实体模式切换到材质预览", default=True)
    workspace_frame: bpy.props.BoolProperty(name="打开组件模型时将模型完整显示在视口中", default=True)

    # 低频设置：在 Preferences > Add-ons > BlockBlend 中操作（Blender 5.x 要求
    # 类内注解声明，register_class 时才收集进 RNA；运行时赋值不生效）
    blockblend_port: bpy.props.IntProperty(
        name="端口", default=32456, min=1, max=65535,
        description="HTTP 端口，需与 Blockbench 插件一致",
    )
    blockblend_debounce_ms: bpy.props.IntProperty(
        name="防抖(ms)", default=80, min=0, max=2000,
        description="编辑确认后合并变更的等待时间（毫秒），拖拽中不推送",
    )
    blockblend_scale: bpy.props.FloatProperty(
        name="缩放(Blender→Block)", default=16.0, min=0.001,
        description="Blender 米 → Blockbench 像素换算系数，1m=16px（一格）",
    )
    blockblend_debug: bpy.props.BoolProperty(
        name="调试日志", default=True,
        description="打印位置/旋转同步日志到控制台（两端同步数据诊断用）",
    )
    blockblend_max_cubes: bpy.props.IntProperty(
        name="调试:只同步前N个cube", default=0, min=0,
        description="调试用：仅同步前 N 个 cube（0=不限）。配合调试日志缩小排查范围",
    )
    # 模式跟随（BL Pose Mode ↔ BB 动画模式）2026-09-06 起常开，不再设开关；
    # 编辑完成增量推送（几何+动画关键帧）与可见性同步（按 H 隐藏/显示）
    # 均为核心行为，不受开关影响。
    blockblend_auto_pose_position: bpy.props.BoolProperty(
        name="自动切换 REST/POSE", default=True,
        description="在对象和编辑模式显示静止姿态，在姿态模式显示当前动画",
    )

    blockblend_live_pose: bpy.props.BoolProperty(
        name="实时摆骨预览", default=True,
        description="姿态模式下未插帧移动骨骼也实时同步预览到 Blockbench",
    )
    blockblend_sync_selection: bpy.props.BoolProperty(
        name="双向选区联动", default=True,
        description="同步 Blender 与 Blockbench 的当前选中元素",
    )

    blockblend_bb_auto_sync: bpy.props.BoolProperty(
        name="BB→BL 原地热同步", default=True,
        description="新场景默认接收 Blockbench 模型和贴图编辑",
    )
    blockblend_replace_on_pull: bpy.props.BoolProperty(
        name="拉取时替换活动模型", default=False,
        description="拉取 Blockbench 模型前删除当前活动的 BlockBlend 模型，避免重复导入",
    )
    blockblend_sync_camera: bpy.props.BoolProperty(
        name="视角同步（实验）", default=False,
        description="新场景默认双向同步主 3D 视口",
    )

    def draw(self, context):
        layout = self.layout
        box = layout.box()
        box.label(text="基岩版资产浏览器", icon='ASSET_MANAGER')
        box.prop(self, 'workspace_directory')
        box.prop(self, 'workspace_default_size')
        box.prop(self, 'workspace_isolate')
        box.prop(self, 'workspace_material_preview')
        box.prop(self, 'workspace_frame')

        box = layout.box()
        box.label(text="连接与同步", icon='LINKED')
        box.prop(self, "blockblend_port")
        box.prop(self, "blockblend_scale")
        box.prop(self, "blockblend_debounce_ms")
        box.prop(self, "blockblend_bb_auto_sync")
        box.prop(self, "blockblend_replace_on_pull")

        box = layout.box()
        box.label(text="交互联动", icon='VIEW3D')
        box.prop(self, "blockblend_auto_pose_position")
        box.prop(self, "blockblend_live_pose")
        box.prop(self, "blockblend_sync_selection")
        box.prop(self, "blockblend_sync_camera")

        box = layout.box()
        box.label(text="调试", icon='CONSOLE')
        box.prop(self, "blockblend_debug")
        box.prop(self, "blockblend_max_cubes")


def auto_pose_position():
    addon = bpy.context.preferences.addons.get(__package__)
    return getattr(addon.preferences if addon else None,
                   "blockblend_auto_pose_position", True)


def _on_enabled_changed(self, context):
    """enabled 置 True = 启动同步：立即推送一次全量快照。

    自动同步只响应场景变更；首次开启时场景无变更，若不主动推送
    则 Blockbench 端保持空白（原「立即同步」按钮的职责）。延迟到
    timer 执行，避免在属性赋值栈里做重活。

    2026-08-18：手动拉取后自动开启（PullOperator 置 True）时抑制全量推——
    拉取刚把 BB 内容应用到 BL，立即推全量会把 BL 的表示（坐标/欧拉数值
    可能语义不同）覆盖回 BB 导致错位。用户后续编辑走 depsgraph 增量推，
    值一致（拉取后 BL = BB 内容）。PullOperator 置 True 前设
    _suppress_next_sync。
    """
    from . import watcher
    if not self.blockblend_enabled:
        watcher._stop_live()
        return
    watcher.update_live_subscription(self)
    if watcher._suppress_next_sync:
        watcher._suppress_next_sync = False
        return
    bpy.app.timers.register(watcher.sync_now, first_interval=0)


def _poll_active_armature(self, obj):
    """只允许选择 BlockBlend 管理的 armature，避免误选灯光/相机/普通物体。"""
    return getattr(obj, "type", None) == 'ARMATURE' and obj.get("blockblend_bb_bones") is not None


def _on_active_armature_changed(self, context):
    """切换活动模型时失效缓存；若已开启自动同步则调度同步。"""
    if context and getattr(context, 'view_layer', None) and hasattr(self, 'blockblend_isolate_models'):
        from .workspace_ui import show_active
        show_active(self, context)
    try:
        from . import watcher
        watcher.on_active_model_changed(self)
    except Exception:
        pass


_ANIM_MOLANG_PROPS = {
    "anim_time_update": "动画时间更新",
    "blend_weight": "混合权重",
    "start_delay": "开始延迟",
    "loop_delay": "循环延迟",
}
_LOOP_ITEMS = (
    ("once", "单次", "", 0),
    ("loop", "循环", "", 1),
    ("hold", "保持", "", 2),
)


def request_sync(scene, *, animation=False):
    from . import watcher
    if animation:
        watcher._anim_dirty = True
    if getattr(scene, "blockblend_enabled", False):
        watcher._request_sync()


def _get_inflate(obj):
    from .serialize_mc import get_cube_inflate
    return get_cube_inflate(obj)


def _set_inflate(obj, value):
    from .serialize_mc import set_cube_inflate
    meta = obj.get("blockblend_bb")
    if meta is None:
        from . import model_uv
        if model_uv.is_cube(obj) and obj.mode == 'OBJECT':
            meta = model_uv.ensure_metadata(obj)
    if meta is None or meta.get("type") == "mesh":
        return
    if obj.data.users > 1 and value != _get_inflate(obj):
        obj.data = obj.data.copy()
    if set_cube_inflate(obj, value):
        request_sync(bpy.context.scene)


def _get_mirror(obj):
    return bool(obj.get("blockblend_bb", {}).get("mirror", False))


def _set_mirror(obj, value):
    from .serialize_mc import clear_size_cache
    meta = obj.get("blockblend_bb")
    if meta is not None and meta.get("type") != "mesh":
        if meta.get('box_uv') is not None and obj.mode == 'OBJECT':
            from .model_uv import apply_box, current_offset
            offset = current_offset(obj)
            if offset is not None:
                apply_box(obj, offset, mirror=value, check=False)
            else:
                meta["mirror"] = value
        else:
            meta["mirror"] = value
        clear_size_cache()
        request_sync(bpy.context.scene)


def _get_mesh_shading(obj):
    return int(obj.get("blockblend_bb", {}).get("shading") == "smooth")


def _set_mesh_shading(obj, value):
    meta = obj.get("blockblend_bb")
    if meta is not None and meta.get("type") == "mesh":
        meta["shading"] = "smooth" if value else "flat"
        for polygon in obj.data.polygons:
            polygon.use_smooth = bool(value)
        request_sync(bpy.context.scene)


_TRAIL_AXES = ("AUTO", "X", "Y", "Z")


def _get_trail_axis(obj):
    return _TRAIL_AXES.index(obj.get("trail_axis", "AUTO"))


def _set_trail_axis(obj, value):
    obj["trail_axis"] = _TRAIL_AXES[value]


def _set_bone_hidden(bone, value):
    from .serialize_mc import sync_group_visibility
    bone.hide = value
    scene = bpy.context.scene
    if scene is not None:
        for arm in scene.objects:
            if arm.type == 'ARMATURE' and arm.data == bone.id_data:
                sync_group_visibility(arm, scene.objects)
        request_sync(scene)


def _active_entry(scene):
    from . import animlib
    from .ui import _mcblend_arm
    arm = _mcblend_arm(scene)
    return arm, animlib.current(arm)[0]


def _molang_property(field, label):
    def get(scene):
        _, entry = _active_entry(scene)
        return (entry or {}).get(field, "")

    def set(scene, value):
        from . import animlib
        arm, entry = _active_entry(scene)
        if entry and animlib.set_entry_field(arm, entry["id"], field, value):
            request_sync(scene, animation=True)

    return bpy.props.StringProperty(name=label, get=get, set=set)


def _get_anim_loop(scene):
    from .animlib import LOOP_VALUES
    _, entry = _active_entry(scene)
    return LOOP_VALUES.index((entry or {}).get("loop", "once"))


def _set_anim_loop(scene, value):
    from . import animlib
    arm, entry = _active_entry(scene)
    if entry and 0 <= value < len(animlib.LOOP_VALUES):
        animlib.set_entry_loop(arm, entry["id"], animlib.LOOP_VALUES[value], bpy.data)
        request_sync(scene, animation=True)


def _get_anim_duration(scene):
    from . import coord
    if scene.frame_end <= scene.frame_start:
        return 0.0
    return coord.animation_length(scene.frame_end, coord.effective_fps(scene), scene.frame_start)


def _set_anim_duration(scene, value):
    from . import animlib, coord
    fps = coord.effective_fps(scene)
    new_end = max(scene.frame_start, min(1048574, round(scene.frame_start + max(0.0, float(value)) * fps)))
    scene.frame_end = new_end
    arm, _ = _active_entry(scene)
    if arm is not None:
        animlib.sync_active_range(scene, arm)
    request_sync(scene, animation=True)


def _scene_toggle(name, label, default):
    def get(scene):
        addon = bpy.context.preferences.addons.get(__package__)
        return scene.get(name, getattr(addon.preferences if addon else None, name, default))

    def set_value(scene, value):
        scene[name] = bool(value)

    return bpy.props.BoolProperty(name=label, default=default, get=get, set=set_value)


def register():
    bpy.types.Scene.blockblend_identifier = bpy.props.StringProperty(name="标识符")
    bpy.types.Scene.blockblend_manual_bounds = bpy.props.BoolProperty(name="覆写可见范围")
    bpy.types.Scene.blockblend_bounds = bpy.props.FloatVectorProperty(
        name="宽 / 高", size=2, min=0.001, default=(2, 3))
    bpy.types.Scene.blockblend_offset = bpy.props.FloatVectorProperty(name="中心偏移")
    bpy.types.Scene.blockblend_numeric = bpy.props.BoolProperty(
        name="烘焙为纯数值关键帧", default=False)
    bpy.types.Action.blockblend_export_group = bpy.props.StringProperty(
        name="导出分组", get=lambda a: a.get("export_group", "default"),
        set=lambda a, v: a.__setitem__("export_group", v.strip() or "default"))
    bpy.types.Object.blockblend_hitbox_dir = bpy.props.StringProperty(
        name="配对目录", subtype='DIR_PATH', options=set(),
        description="导出动画时将配对的 .hitbox.json 写入此目录；留空时与动画同目录")
    bpy.types.Object.blockblend_hitbox_fps = bpy.props.IntProperty(
        name="判定采样 (Hz)", default=30, min=1, options=set(),
        description="判定框和刀光轨每秒采样次数，不改变场景帧率")
    bpy.types.Object.blockblend_trail_axis = bpy.props.EnumProperty(
        name="刀光轴", options=set(),
        items=tuple((axis, "自动（最长轴）" if i == 0 else axis, "", i)
                    for i, axis in enumerate(_TRAIL_AXES)),
        get=_get_trail_axis, set=_set_trail_axis)
    bpy.types.Object.blockblend_cube_inflate = bpy.props.FloatProperty(
        name="外扩 (px)", soft_min=-16.0, soft_max=16.0,
        get=_get_inflate, set=_set_inflate)
    bpy.types.Object.blockblend_cube_mirror = bpy.props.BoolProperty(
        name="镜像 UV", get=_get_mirror, set=_set_mirror)
    bpy.types.Object.blockblend_mesh_shading = bpy.props.EnumProperty(
        name="着色", items=(("flat", "平直", "", 0), ("smooth", "平滑", "", 1)),
        get=_get_mesh_shading, set=_set_mesh_shading)
    bpy.types.Bone.blockblend_group_hidden = bpy.props.BoolProperty(
        name="在 Blockbench 中隐藏", get=lambda bone: bone.hide, set=_set_bone_hidden)
    for field, label in _ANIM_MOLANG_PROPS.items():
        setattr(bpy.types.Scene, f"blockblend_anim_{field}", _molang_property(field, label))
    bpy.types.Scene.blockblend_anim_loop = bpy.props.EnumProperty(
        name="循环形式", items=_LOOP_ITEMS, get=_get_anim_loop, set=_set_anim_loop)
    bpy.types.Scene.blockblend_anim_duration = bpy.props.FloatProperty(
        name="时长 (秒)", min=0.0, soft_max=60.0, precision=2, unit='NONE',
        description="当前动画的基岩版时长（秒），修改将同步调整场景结束帧",
        get=_get_anim_duration, set=_set_anim_duration)
    bpy.types.Scene.blockblend_enabled = bpy.props.BoolProperty(
        name="已开启", default=False,
        description="同步已开启；开启即立即推送一次全量快照，之后 Blender 编辑确认后增量推送，并联动实时交互；接收当前绑定工程的增量",
        update=_on_enabled_changed,
    )
    # 偏好设置（Preferences > Add-ons > BlockBlend）
    bpy.utils.register_class(BlockBlendPreferences)
    for name, label, default in (
        ("blockblend_bb_auto_sync", "BB→BL 原地热同步", True),
        ("blockblend_replace_on_pull", "拉取时替换活动模型", False),
        ("blockblend_sync_camera", "视角同步（实验）", False),
    ):
        setattr(bpy.types.Scene, name, _scene_toggle(name, label, default))
    bpy.types.Scene.blockblend_status = bpy.props.StringProperty(default="未连接")
    bpy.types.Scene.blockblend_last_sync = bpy.props.StringProperty(default="")
    bpy.types.Scene.blockblend_last_error = bpy.props.StringProperty(
        default="", description="最近一次同步失败的详细信息",
    )
    bpy.types.Scene.blockblend_anim_warning = bpy.props.StringProperty(
        default="", description="动画同步提示(如 mesh 动画被忽略)",
    )
    # 对象级稳定标识：随 .blend 保存，跨会话稳定；序列化时为空自动生成 uuid 并写回
    bpy.types.Object.blockblend_id = bpy.props.StringProperty(
        name="BlockBlend ID", default="",
        description="跨会话稳定标识；无需手动设置，插件自动生成",
    )
    # 场景级稳定标识：随 .blend 保存；重命名场景不改变 id，
    # 避免 BB 端 sceneChanged 触发全清重建
    bpy.types.Scene.blockblend_id = bpy.props.StringProperty(
        name="BlockBlend Scene ID", default="",
        description="场景稳定标识；无需手动设置，插件自动生成",
    )
    # 多模型场景的显式活动模型。序列化、动画库和面板都应使用同一套
    # armature，不能因为对象列表顺序变化而把另一套模型推到 Blockbench。
    bpy.types.Scene.blockblend_active_armature = bpy.props.PointerProperty(
        name="BlockBlend 活动模型", type=bpy.types.Object,
        description="当前同步的 BlockBlend armature；留空时使用当前活动对象或首个模型",
        poll=_poll_active_armature,
        update=_on_active_armature_changed,
    )
    # P0 工程绑定、会话与 revision ACK（跨端防误写/过期覆盖）
    bpy.types.Scene.blockblend_target_project_id = bpy.props.StringProperty(
        name="目标工程 ID", default="",
        description="当前场景绑定的 Blockbench 工程稳定 ID",
    )
    bpy.types.Scene.blockblend_target_project_name = bpy.props.StringProperty(
        name="目标工程名", default="",
        description="当前场景绑定的 Blockbench 工程名称",
    )
    bpy.types.Scene.blockblend_session_id = bpy.props.StringProperty(
        name="目标会话 ID", default="", options={'SKIP_SAVE'},
        description="Blockbench 插件本次运行会话 ID",
    )
    bpy.types.Scene.blockblend_last_revision = bpy.props.IntProperty(
        name="最后确认版本", default=-1,
        description="Blockbench 最后确认的工程 revision（-1 表示尚未绑定）",
    )
    bpy.types.Scene.blockblend_conflict_code = bpy.props.StringProperty(
        name="同步冲突代码", default="", options={'SKIP_SAVE'},
        description="最近一次非重试错误/冲突类型（project_mismatch / revision_stale / bad_request）",
    )
    bpy.types.Scene.blockblend_conflict_detail = bpy.props.StringProperty(
        name="同步冲突详情", default="", options={'SKIP_SAVE'},
        description="冲突时 Blockbench 当前工程的辅助信息",
    )


def unregister():
    del bpy.types.Action.blockblend_export_group
    for prop in (
        "blockblend_identifier", "blockblend_manual_bounds", "blockblend_bounds",
        "blockblend_offset", "blockblend_numeric",
        *(f"blockblend_anim_{field}" for field in _ANIM_MOLANG_PROPS),
        "blockblend_anim_loop", "blockblend_anim_duration", "blockblend_enabled",
        "blockblend_bb_auto_sync", "blockblend_sync_camera",
        "blockblend_status", "blockblend_last_sync", "blockblend_last_error",
        "blockblend_anim_warning",
        "blockblend_id", "blockblend_active_armature", "blockblend_replace_on_pull",
        "blockblend_target_project_id", "blockblend_target_project_name",
        "blockblend_session_id", "blockblend_last_revision",
        "blockblend_conflict_code", "blockblend_conflict_detail",
    ):
        if hasattr(bpy.types.Scene, prop):
            delattr(bpy.types.Scene, prop)
    for owner, name in ((bpy.types.Object, "blockblend_id"),
                        (bpy.types.Object, "blockblend_hitbox_dir"),
                        (bpy.types.Object, "blockblend_hitbox_fps"),
                        (bpy.types.Object, "blockblend_trail_axis"),
                        (bpy.types.Object, "blockblend_cube_inflate"),
                        (bpy.types.Object, "blockblend_cube_mirror"),
                        (bpy.types.Object, "blockblend_mesh_shading"),
                        (bpy.types.Bone, "blockblend_group_hidden")):
        if hasattr(owner, name):
            delattr(owner, name)
    try:
        bpy.utils.unregister_class(BlockBlendPreferences)
    except RuntimeError:
        pass
