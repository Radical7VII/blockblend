bl_info = {
    "name": "BlockBlend",
    "author": "Radical7VII",
    "version": (0, 1, 0),
    "blender": (3, 6, 0),
    "location": "View3D > Sidebar > BlockBlend",
    "description": "实时同步几何到 Blockbench (Bedrock)",
    "category": "Import-Export",
}

def register():
    from . import props, watcher, ui
    props.register()
    ui.register()
    watcher.register()


def unregister():
    from . import props, watcher, ui
    watcher.unregister()
    ui.unregister()
    props.unregister()
