"""N 面板「BlockBlend」。

布局：主开关（同行紧凑）→ 端口/缩放/防抖平铺 → 状态框（含立即同步）
→ 选中对象（仅选中时显示）。控件量小，不做折叠。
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

        # 主开关：启用同步 + 暂停（未启用时暂停置灰）
        row = layout.row(align=True)
        row.prop(scene, "blockblend_enabled", toggle=True)
        sub = row.row(align=True)
        sub.enabled = scene.blockblend_enabled
        sub.prop(scene, "blockblend_paused", toggle=True)

        # 连接与换算：端口 / 缩放 / 防抖
        layout.prop(scene, "blockblend_port")
        layout.prop(scene, "blockblend_scale")
        layout.prop(scene, "blockblend_debounce_ms")
        # 动画时间映射：帧号直映（默认）/ 时间归一化
        layout.prop(scene, "blockblend_time_mode")

        # 状态框：状态 + 立即同步同行，错误 tooltip 全量
        box = layout.box()
        row = box.row()
        icon = 'LINKED' if scene.blockblend_status == "已连接" else 'UNLINKED'
        row.label(text=f"状态: {scene.blockblend_status}", icon=icon)
        row.operator("blockblend.sync_now", text="立即同步", icon='FILE_REFRESH')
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


class BlockBlendSyncNowOperator(bpy.types.Operator):
    bl_idname = "blockblend.sync_now"
    bl_label = "立即同步"
    bl_description = "立即向 Blockbench 推送一次完整快照"

    def execute(self, context):
        from . import watcher
        watcher.sync_now()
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


_classes = (BlockBlendSyncNowOperator, BlockBlendGenIdOperator, BlockBlendPanel)


def register():
    for c in _classes:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(_classes):
        try:
            bpy.utils.unregister_class(c)
        except RuntimeError:
            pass
