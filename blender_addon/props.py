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

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "blockblend_port")
        layout.prop(self, "blockblend_scale")
        layout.prop(self, "blockblend_debounce_ms")


def _on_enabled_changed(self, context):
    """enabled 置 True = 启动同步：立即推送一次全量快照。

    自动同步只响应场景变更；首次开启时场景无变更，若不主动推送
    则 Blockbench 端保持空白（原「立即同步」按钮的职责）。延迟到
    timer 执行，避免在属性赋值栈里做重活。
    """
    if not self.blockblend_enabled:
        return
    from . import watcher
    bpy.app.timers.register(watcher.sync_now, first_interval=0)


def _on_model_authority_changed(self, context):
    """BB 模型权威开关：开启 = 启动模型跟随轮询；关闭 = 停止。

    模型权威模式下 watcher 自动裁剪为只推动画域（几何回推关闭）。
    """
    from . import follow
    if self.blockblend_bb_model_authority:
        follow.start()
    else:
        follow.stop()


def register():
    bpy.types.Scene.blockblend_enabled = bpy.props.BoolProperty(
        name="已开启", default=False,
        description="同步已开启；开启即立即推送一次全量快照，之后实时跟随场景变更",
        update=_on_enabled_changed,
    )
    bpy.types.Scene.blockblend_paused = bpy.props.BoolProperty(
        name="已暂停", default=False,
        description="暂停自动同步（不序列化、不发送）",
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
    # BB 模型权威模式（分域权威 spec 2026-08-04）：模型域归 BB，Blender 舞台
    # 自动跟随 BB 工程；正向推送自动裁剪为只推动画域
    bpy.types.Scene.blockblend_bb_model_authority = bpy.props.BoolProperty(
        name="BB 模型权威", default=False,
        description="模型由 Blockbench 管理并自动跟随到 Blender 舞台；Blender 只做动画",
        update=_on_model_authority_changed,
    )
    bpy.types.Scene.blockblend_follow_status = bpy.props.StringProperty(default="未开启")
    bpy.types.Scene.blockblend_follow_last_sync = bpy.props.StringProperty(default="")
    bpy.types.Scene.blockblend_follow_last_error = bpy.props.StringProperty(
        default="", description="模型跟随最近一次错误详情",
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
    try:
        from . import follow
        follow.stop()
    except Exception:
        pass
    for prop in (
        "blockblend_enabled", "blockblend_paused", "blockblend_time_mode",
        "blockblend_status", "blockblend_last_sync", "blockblend_last_error",
        "blockblend_anim_warning", "blockblend_bb_model_authority",
        "blockblend_follow_status", "blockblend_follow_last_sync",
        "blockblend_follow_last_error",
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
