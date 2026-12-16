bl_info = {
    "name": "BlockBlend",
    "author": "Radical7VII",
    "version": (0, 2, 0),
    "blender": (3, 6, 0),
    "location": "编辑器类型 → BlockBlend 组件资产，物体属性 → BlockBlend · 动画，3D 视图 → 侧栏 → BlockBlend",
    "description": "浏览和编辑基岩版组件模型、贴图和动作，支持节点动画控制器与 Blockbench 双向同步",
    "category": "Import-Export",
}

def register():
    from . import workspace_ui, workspace_editor, motion_ui
    from . import props, watcher, ui, errors, molang_preview, molang_ui, controller_nodes, action_ui, preview_ui, model_ui
    props.register()
    molang_preview.register()
    ui.register()
    workspace_ui.register()
    workspace_editor.register()
    controller_nodes.register()
    preview_ui.register()
    motion_ui.register()
    action_ui.register()
    molang_ui.register()
    model_ui.register()
    watcher.register()
    # watcher owns the event subscription on the Blockbench HTTP port.
    errors.install()


def unregister():
    from . import workspace_ui, workspace_editor, motion_ui
    from . import props, watcher, ui, errors, molang_preview, molang_ui, controller_nodes, action_ui, preview_ui, model_ui
    watcher.unregister()
    model_ui.unregister()
    molang_ui.unregister()
    action_ui.unregister()
    motion_ui.unregister()
    preview_ui.unregister()
    controller_nodes.unregister()
    workspace_editor.unregister()
    workspace_ui.unregister()
    ui.unregister()
    molang_preview.unregister()
    props.unregister()
    errors.uninstall()
