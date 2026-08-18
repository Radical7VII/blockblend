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
        description="场景变更后延迟多久推送（毫秒）",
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


def _on_lazy_sync_changed(self, context):
    """切换变换确认同步：开启时清掉挂起防抖 timer（挂起编辑改由变换
    确认/按钮触发，避免刚开启就自动推旧编辑）。非变换编辑不受影响——
    _mark_dirty 仍走防抖（点击类操作不卡，不该被手动确认阻塞）。
    """
    from . import watcher
    if self.blockblend_lazy_sync:
        watcher.cancel_debounce()


def register():
    bpy.types.Scene.blockblend_enabled = bpy.props.BoolProperty(
        name="已开启", default=False,
        description="同步已开启；开启即立即推送一次全量快照，之后编辑完成后自动双向同步",
        update=_on_enabled_changed,
    )
    bpy.types.Scene.blockblend_lazy_sync = bpy.props.BoolProperty(
        name="变换确认同步", default=True,
        description="勾选（默认）：拖拽变换左键确认（或 Enter）后立即同步到 Blockbench，拖拽过程中不推送（不卡）；右键取消位置已回滚不推。非变换编辑（属性/增删/动画）仍按防抖自动同步。取消勾选 = 全部按防抖自动同步（无确认即时）",
        update=_on_lazy_sync_changed,
    )
    # 偏好设置（Preferences > Add-ons > BlockBlend）
    bpy.utils.register_class(BlockBlendPreferences)
    bpy.types.Scene.blockblend_time_mode = bpy.props.EnumProperty(
        name="时间模式",
        items=(
            ('frame', "帧号", "相对播放范围起点偏移（frame_start 映射到 0，负帧 clamp）"),
            ('normalized', "时间换算", "动画首帧归一化到 0（time=(frame−首帧)/fps）"),
        ),
        default='frame',
        description="keyframe 时间映射方式",
    )
    bpy.types.Scene.blockblend_status = bpy.props.StringProperty(default="未连接")
    bpy.types.Scene.blockblend_last_sync = bpy.props.StringProperty(default="")
    bpy.types.Scene.blockblend_last_error = bpy.props.StringProperty(
        default="", description="最近一次同步失败的详细信息",
    )
    bpy.types.Scene.blockblend_anim_warning = bpy.props.StringProperty(
        default="", description="动画同步提示(如 mesh 动画被忽略)",
    )
    # 建模校验结果：由「检查模型」算子写入（含 bmesh 连通分量等重活），
    # 面板只读展示——draw() 高频重绘，不能在里面跑完整扫描
    bpy.types.Scene.blockblend_validation = bpy.props.StringProperty(
        default="", description="上次「检查模型」的结果摘要",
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


def unregister():
    for prop in (
        "blockblend_enabled", "blockblend_lazy_sync", "blockblend_time_mode",
        "blockblend_status", "blockblend_last_sync", "blockblend_last_error",
        "blockblend_anim_warning", "blockblend_validation",
    ):
        if hasattr(bpy.types.Scene, prop):
            delattr(bpy.types.Scene, prop)
    if hasattr(bpy.types.Object, "blockblend_id"):
        delattr(bpy.types.Object, "blockblend_id")
    if hasattr(bpy.types.Scene, "blockblend_id"):
        delattr(bpy.types.Scene, "blockblend_id")
    try:
        bpy.utils.unregister_class(BlockBlendPreferences)
    except RuntimeError:
        pass
