"""属性与偏好设置。需在真实 bpy 环境注册。"""
import bpy


class BlockBlendPreferences(bpy.types.AddonPreferences):
    bl_idname = __package__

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
    def draw(self, context):
        layout = self.layout
        layout.prop(self, "blockblend_port")
        layout.prop(self, "blockblend_scale")
        layout.prop(self, "blockblend_debounce_ms")
        layout.prop(self, "blockblend_debug")
        layout.prop(self, "blockblend_max_cubes")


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
    if not self.blockblend_enabled:
        return
    from . import watcher
    if watcher._suppress_next_sync:
        watcher._suppress_next_sync = False
        return
    bpy.app.timers.register(watcher.sync_now, first_interval=0)


def _poll_active_armature(self, obj):
    """只允许选择 BlockBlend 管理的 armature，避免误选灯光/相机/普通物体。"""
    return getattr(obj, "type", None) == 'ARMATURE' and bool(obj.get("blockblend_bb_bones"))


def _on_active_armature_changed(self, context):
    """切换活动模型时失效缓存；若已开启自动同步则调度同步。"""
    try:
        from . import watcher
        watcher.on_active_model_changed(self)
    except Exception:
        pass


def register():
    bpy.types.Scene.blockblend_enabled = bpy.props.BoolProperty(
        name="已开启", default=False,
        description="同步已开启；开启即立即推送一次全量快照，之后 Blender 编辑确认后增量推送；反向同步请使用按钮",
        update=_on_enabled_changed,
    )
    # 偏好设置（Preferences > Add-ons > BlockBlend）
    bpy.utils.register_class(BlockBlendPreferences)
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
    bpy.types.Scene.blockblend_replace_on_pull = bpy.props.BoolProperty(
        name="拉取时替换活动模型", default=False,
        description="拉取 Blockbench 模型前删除当前活动的 BlockBlend 模型，避免重复导入",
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
    for prop in (
        "blockblend_enabled",
        "blockblend_status", "blockblend_last_sync", "blockblend_last_error",
        "blockblend_anim_warning",
        "blockblend_id", "blockblend_active_armature", "blockblend_replace_on_pull",
        "blockblend_target_project_id", "blockblend_target_project_name",
        "blockblend_session_id", "blockblend_last_revision",
        "blockblend_conflict_code", "blockblend_conflict_detail",
    ):
        if hasattr(bpy.types.Scene, prop):
            delattr(bpy.types.Scene, prop)
    if hasattr(bpy.types.Object, "blockblend_id"):
        delattr(bpy.types.Object, "blockblend_id")
    try:
        bpy.utils.unregister_class(BlockBlendPreferences)
    except RuntimeError:
        pass
