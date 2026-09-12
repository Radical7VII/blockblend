bl_info = {
    "name": "BlockBlend",
    "author": "Radical7VII",
    "version": (0, 1, 0),
    "blender": (3, 6, 0),
    "location": "File > Import > BlockBlend, View3D > Sidebar > BlockBlend",
    "description": "编辑确认后同步几何与动画到 Blockbench",
    "category": "Import-Export",
}

def register():
    from . import props, watcher, ui, errors, molang_preview, molang_ui
    props.register()
    molang_preview.register()
    ui.register()
    molang_ui.register()
    watcher.register()
    # 2026-08-18：BB→BL 改为手动（点「同步到 Blender」拉取 GET /snapshot），
    # 不再自动接收 BB 推送 → 不启动 receiver。receiver.py 保留（潜在复用），
    # 手动拉取走 client.get_snapshot，不经本地接收端。
    errors.install()


def unregister():
    from . import props, watcher, ui, errors, molang_preview, molang_ui
    watcher.unregister()
    molang_ui.unregister()
    ui.unregister()
    molang_preview.unregister()
    props.unregister()
    errors.uninstall()
