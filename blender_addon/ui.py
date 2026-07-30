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
        col.prop(scene, "blockblend_debounce_ms")
        layout.separator()
        box = layout.box()
        icon = 'LINKED' if scene.blockblend_status == "已连接" else 'UNLINKED'
        box.label(text=f"状态: {scene.blockblend_status}", icon=icon)
        if scene.blockblend_last_sync:
            box.label(text=f"上次同步: {scene.blockblend_last_sync}")
        layout.separator()
        layout.operator("blockblend.sync_now", text="立即同步", icon='FILE_REFRESH')


class BlockBlendSyncNowOperator(bpy.types.Operator):
    bl_idname = "blockblend.sync_now"
    bl_label = "立即同步"
    bl_description = "立即向 Blockbench 推送一次完整快照"

    def execute(self, context):
        from . import watcher
        watcher.sync_now()
        return {'FINISHED'}


_classes = (BlockBlendSyncNowOperator, BlockBlendPanel)


def register():
    for c in _classes:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(_classes):
        try:
            bpy.utils.unregister_class(c)
        except RuntimeError:
            pass
