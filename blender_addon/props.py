"""Scene 级属性。需在真实 bpy 环境注册。"""
import bpy


def register():
    bpy.types.Scene.blockblend_enabled = bpy.props.BoolProperty(
        name="启用同步", default=False,
        description="开启后场景变更会实时推送到 Blockbench",
    )
    bpy.types.Scene.blockblend_paused = bpy.props.BoolProperty(
        name="暂停", default=False,
        description="勾选时暂停自动同步（不序列化、不发送）",
    )
    bpy.types.Scene.blockblend_port = bpy.props.IntProperty(
        name="端口", default=32456, min=1, max=65535,
    )
    bpy.types.Scene.blockblend_debounce_ms = bpy.props.IntProperty(
        name="防抖(ms)", default=80, min=0, max=2000,
    )
    bpy.types.Scene.blockblend_scale = bpy.props.FloatProperty(
        name="缩放(Blender→Block)", default=16.0, min=0.001,
        description="Blender 米 → Blockbench 像素换算系数，1m=16px（一格）",
    )
    bpy.types.Scene.blockblend_time_mode = bpy.props.EnumProperty(
        name="时间模式",
        items=(
            ('frame', "帧号", "Blender 帧 N 对应 Blockbench 帧 N（time=frame/fps，不归一化）"),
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
    # 对象级稳定标识：随 .blend 保存，跨会话稳定；空串回退到会话内 as_pointer()
    bpy.types.Object.blockblend_id = bpy.props.StringProperty(
        name="BlockBlend ID", default="",
        description="跨会话稳定标识；留空则使用会话内指针 id",
    )


def unregister():
    for prop in (
        "blockblend_enabled", "blockblend_paused", "blockblend_port",
        "blockblend_debounce_ms", "blockblend_scale", "blockblend_time_mode",
        "blockblend_status", "blockblend_last_sync", "blockblend_last_error",
        "blockblend_anim_warning",
    ):
        if hasattr(bpy.types.Scene, prop):
            delattr(bpy.types.Scene, prop)
    if hasattr(bpy.types.Object, "blockblend_id"):
        delattr(bpy.types.Object, "blockblend_id")
