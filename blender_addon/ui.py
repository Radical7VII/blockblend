"""N 面板「BlockBlend」。

布局：控制按钮（开启/停止/暂停，同行紧凑）→ 状态框 → 选中对象（仅选中时显示）。
控件量小，不做折叠。端口/缩放/防抖在偏好设置（Preferences > Add-ons > BlockBlend）。
"""
import bpy


def _prefs():
    """当前 addon 的偏好设置；未注册/不可用时返回 None。"""
    addon = bpy.context.preferences.addons.get(__package__)
    return addon.preferences if addon is not None else None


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

        # 反向同步：从 Blockbench 拉取全量快照合并进当前场景（BB 为权威）
        row = layout.row(align=True)
        row.operator("blockblend.pull", text="同步到 Blender", icon='IMPORT')
        # 本地导入：直接选 .bbmodel / Bedrock geometry json 文件
        row.operator("blockblend.import_model", text="导入 JSON…", icon='FILE_FOLDER')
        layout.label(text="导入 JSON 用于排查模型结构，与拉取同语义（BB 权威）", icon='INFO')

        # BB 模型权威模式（分域权威 spec 2026-08-04）：模型域 BB 权威 + 自动跟随
        layout.prop(scene, "blockblend_bb_model_authority", text="BB 模型权威（自动跟随）")
        if scene.blockblend_bb_model_authority:
            box2 = layout.box()
            icon = 'LINKED' if scene.blockblend_follow_status == "跟随中" else 'UNLINKED'
            box2.label(text=f"模型跟随: {scene.blockblend_follow_status}", icon=icon)
            if scene.blockblend_follow_last_error:
                box2.label(text=scene.blockblend_follow_last_error, icon='ERROR')
            if scene.blockblend_follow_last_sync:
                box2.label(text=f"上次跟随: {scene.blockblend_follow_last_sync}")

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


class BlockBlendPullOperator(bpy.types.Operator):
    bl_idname = "blockblend.pull"
    bl_label = "同步到 Blender"
    bl_description = "从 Blockbench 拉取全量快照并合并进当前场景（Blockbench 为权威源）"

    def execute(self, context):
        scene = context.scene
        from datetime import datetime
        from .client import SyncClient
        from .importer import apply_snapshot
        prefs = _prefs()
        port = prefs.blockblend_port if prefs is not None else 32456
        scale = prefs.blockblend_scale if prefs is not None else 16.0

        client = SyncClient.shared(port)
        payload, error = client.get_snapshot()
        if payload is None:
            scene.blockblend_status = "未连接"
            scene.blockblend_last_error = f"拉取失败: {error}"
            self.report({'ERROR'}, f"拉取失败: {error}")
            return {'CANCELLED'}

        stats, warnings = apply_snapshot(scene, payload, scale)
        scene.blockblend_status = "已连接"
        scene.blockblend_last_sync = datetime.now().strftime("%H:%M:%S")
        scene.blockblend_last_error = "; ".join(warnings) if warnings else ""
        summary = (f"已同步: bones {stats['bones']}, cubes {stats['cubes']}, "
                   f"动画 {stats['animations']}, 删除 {stats['deleted']}")
        self.report({'INFO'}, summary)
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


class BlockBlendImportOperator(bpy.types.Operator):
    bl_idname = "blockblend.import_model"
    bl_label = "导入模型 JSON"
    bl_description = "选择 .bbmodel 或 Bedrock geometry json 导入为 BlockBlend 模型（与拉取同语义，BB 权威）"
    bl_options = {'REGISTER', 'UNDO'}

    filter_glob: bpy.props.StringProperty(
        default='*.json;*.bbmodel', options={'HIDDEN'})
    filepath: bpy.props.StringProperty(subtype='FILE_PATH')

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        scene = context.scene
        from datetime import datetime
        from .loader import load_geometry_dict
        from .mcimport import import_model

        geometry, error = load_geometry_dict(self.filepath)
        if geometry is None:
            scene.blockblend_last_error = f"导入失败: {error}"
            self.report({'ERROR'}, f"导入失败: {error}")
            return {'CANCELLED'}

        try:
            warnings, stats = import_model(geometry, "", context)
        except Exception as e:
            scene.blockblend_last_error = f"导入失败: {e}"
            self.report({'ERROR'}, f"导入失败: {e}")
            return {'CANCELLED'}
        scene.blockblend_status = "已连接"
        scene.blockblend_last_sync = datetime.now().strftime("%H:%M:%S")
        scene.blockblend_last_error = "; ".join(warnings) if warnings else ""
        summary = (f"已导入: bones {stats['bones']}, cubes {stats['cubes']}, "
                   f"poly_mesh {stats['poly_mesh']}, locators {stats['locators']}, "
                   f"警告 {len(warnings)}")
        self.report({'INFO'}, summary)
        return {'FINISHED'}


_classes = (BlockBlendStartOperator, BlockBlendStopOperator,
            BlockBlendPauseOperator, BlockBlendPullOperator,
            BlockBlendImportOperator, BlockBlendPanel)


def register():
    for c in _classes:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(_classes):
        try:
            bpy.utils.unregister_class(c)
        except RuntimeError:
            pass
