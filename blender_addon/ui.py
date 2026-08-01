"""N 面板「BlockBlend」。"""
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
        col = layout.column()
        col.prop(scene, "blockblend_enabled")
        col.prop(scene, "blockblend_paused")
        col.prop(scene, "blockblend_port")
        col.prop(scene, "blockblend_scale")
        col.prop(scene, "blockblend_round_pixels")
        col.prop(scene, "blockblend_debounce_ms")
        layout.separator()
        box = layout.box()
        icon = 'LINKED' if scene.blockblend_status == "已连接" else 'UNLINKED'
        box.label(text=f"状态: {scene.blockblend_status}", icon=icon)
        if scene.blockblend_last_error:
            box.label(text=scene.blockblend_last_error[:120], icon='ERROR')
        if scene.blockblend_last_sync:
            box.label(text=f"上次同步: {scene.blockblend_last_sync}")
        layout.separator()
        layout.operator("blockblend.sync_now", text="立即同步", icon='FILE_REFRESH')
        layout.separator()
        # 选中对象的稳定 id 管理
        layout.label(text="选中对象", icon='OBJECT_DATA')
        obj = context.active_object
        if obj is not None:
            row = layout.row()
            row.prop(obj, "blockblend_id", text="ID")
            if not obj.blockblend_id:
                layout.label(text="留空 = 会话内 id（重开文件会变）", icon='INFO')
            layout.operator("blockblend.gen_id", text="生成随机 ID", icon='FILE_NEW')
        else:
            layout.label(text="未选中对象", icon='INFO')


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
