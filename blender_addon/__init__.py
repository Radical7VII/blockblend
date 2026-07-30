bl_info = {
    "name": "BlockBlend",
    "author": "blockblend",
    "version": (0, 1, 0),
    "blender": (3, 6, 0),
    "location": "View3D > Sidebar > BlockBlend",
    "description": "实时同步几何到 Blockbench (Bedrock)",
    "category": "Import-Export",
}

from . import props, watcher, ui


def register():
    props.register()
    ui.register()
    watcher.register()


def unregister():
    watcher.unregister()
    ui.unregister()
    props.unregister()
