bl_info = {
    "name": "BlockBlend",
    "author": "Radical7VII",
    "version": (0, 2, 0),
    "blender": (3, 6, 0),
    "location": "File > Import > BlockBlend, View3D > Sidebar > BlockBlend, Dope Sheet > Action Editor, Properties",
    "description": "Blender 与 Blockbench 双向实时建模与动画同步插件",
    "category": "Import-Export",
}

def register():
    from . import props, watcher, ui, errors, molang_preview, molang_ui
    props.register()
    molang_preview.register()
    ui.register()
    molang_ui.register()
    watcher.register()
    # watcher owns the event subscription on the Blockbench HTTP port.
    errors.install()


def unregister():
    from . import props, watcher, ui, errors, molang_preview, molang_ui
    watcher.unregister()
    molang_ui.unregister()
    ui.unregister()
    molang_preview.unregister()
    props.unregister()
    errors.uninstall()
