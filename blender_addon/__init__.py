bl_info = {
    "name": "BlockBlend",
    "author": "Radical7VII",
    "version": (0, 2, 0),
    "blender": (3, 6, 0),
    "location": "View3D > Sidebar > BlockBlend, Dope Sheet > Action Editor, Node Editor > BlockBlend",
    "description": "基岩版建模、动作编辑与节点动画控制器，支持 Blockbench 双向同步",
    "category": "Import-Export",
}

def register():
    from . import props, watcher, ui, errors, molang_preview, molang_ui, controller_nodes, action_ui, preview_ui, model_ui
    props.register()
    molang_preview.register()
    ui.register()
    controller_nodes.register()
    preview_ui.register()
    action_ui.register()
    molang_ui.register()
    model_ui.register()
    watcher.register()
    # watcher owns the event subscription on the Blockbench HTTP port.
    errors.install()


def unregister():
    from . import props, watcher, ui, errors, molang_preview, molang_ui, controller_nodes, action_ui, preview_ui, model_ui
    watcher.unregister()
    model_ui.unregister()
    molang_ui.unregister()
    action_ui.unregister()
    preview_ui.unregister()
    controller_nodes.unregister()
    ui.unregister()
    molang_preview.unregister()
    props.unregister()
    errors.uninstall()
