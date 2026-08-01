"""N 面板「BlockBlend」。

布局：控制按钮（开启/停止/暂停，同行紧凑）→ 状态框 → 选中对象（仅选中时显示）。
控件量小，不做折叠。端口/缩放/防抖在偏好设置（Preferences > Add-ons > BlockBlend）。
"""
import bpy


class BlockBlendPanel(bpy.types.Panel):
    bl_label = "BlockBlend"
    bl_idname = "VIEW3D_PT_blockblend"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "BlockBlend"

    def draw(self, context):
        layout = self.layout
        scene = context.scene

        # 控制：开启 / 停止 / 暂停（单次按钮；未开启时停止/暂停置灰）
        row = layout.row(align=True)
        row.operator("blockblend.start", text="开启", icon='PLAY')
        sub = row.row(align=True)
        sub.enabled = scene.blockblend_enabled
        sub.operator("blockblend.stop", text="停止", icon='CANCEL')
        paused = scene.blockblend_paused
        sub.operator("blockblend.pause",
                     text="继续" if paused else "暂停",
                     icon='PLAY' if paused else 'PAUSE')

        # 连接：端口在偏好设置
        # 动画时间映射：帧号直映（默认）/ 时间归一化
        layout.prop(scene, "blockblend_time_mode")
        # 状态框：状态 + 错误，错误 tooltip 全量
        box = layout.box()
        icon = 'LINKED' if scene.blockblend_status == "已连接" else 'UNLINKED'
        box.label(text=f"状态: {scene.blockblend_status}", icon=icon)
        if scene.blockblend_last_error:
            # Blender label 无 tooltip 参数（报错重灾区）；错误串来自 client.py 均较短，完整显示
            box.label(text=scene.blockblend_last_error, icon='ERROR')
        if scene.blockblend_anim_warning:
            box.label(text=scene.blockblend_anim_warning, icon='INFO')
        if scene.blockblend_last_sync:
            box.label(text=f"上次同步: {scene.blockblend_last_sync}")

        # 选中对象的稳定 id 管理：仅在有选中对象时显示
        obj = context.active_object
        if obj is not None:
            layout.separator()
            box = layout.box()
            box.label(text="选中对象", icon='OBJECT_DATA')
            row = box.row(align=True)
            row.prop(obj, "blockblend_id", text="")
            row.operator("blockblend.gen_id", text="生成", icon='FILE_NEW')
            if not obj.blockblend_id:
                box.label(text="留空 = 会话内 id（重开文件会变）", icon='INFO')


class BlockBlendStartOperator(bpy.types.Operator):
    bl_idname = "blockblend.start"
    bl_label = "开启"
    bl_description = "开启同步并立即推送一次全量快照；已开启时点击 = 手动对齐"

    def execute(self, context):
        scene = context.scene
        was = scene.blockblend_enabled
        scene.blockblend_enabled = True  # 首次开启：update 回调触发推送
        if was:
            # 已开启：手动重推（对齐 Blockbench 端状态）
            from . import watcher
            watcher.sync_now()
        return {'FINISHED'}


class BlockBlendStopOperator(bpy.types.Operator):
    bl_idname = "blockblend.stop"
    bl_label = "停止"
    bl_description = "停止同步：取消排队推送与重试，不再响应场景变更"

    def execute(self, context):
        scene = context.scene
        scene.blockblend_enabled = False
        scene.blockblend_paused = False
        from . import watcher
        watcher.stop()
        return {'FINISHED'}


class BlockBlendPauseOperator(bpy.types.Operator):
    bl_idname = "blockblend.pause"
    bl_label = "暂停"
    bl_description = "暂停/恢复自动同步（暂停时编辑不影响 Blockbench）"

    def execute(self, context):
        context.scene.blockblend_paused = not context.scene.blockblend_paused
        return {'FINISHED'}


class BlockBlendGenIdOperator(bpy.types.Operator):
    bl_idname = "blockblend.gen_id"
    bl_label = "生成随机 ID"
    bl_description = "为所有选中对象生成随机的 BlockBlend ID（跨会话稳定）"

    def execute(self, context):
        import uuid
        for obj in context.selected_objects:
            obj.blockblend_id = uuid.uuid4().hex[:16]
        return {'FINISHED'}


_classes = (BlockBlendStartOperator, BlockBlendStopOperator,
            BlockBlendPauseOperator, BlockBlendGenIdOperator, BlockBlendPanel)


def register():
    for c in _classes:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(_classes):
        try:
            bpy.utils.unregister_class(c)
        except RuntimeError:
            pass
