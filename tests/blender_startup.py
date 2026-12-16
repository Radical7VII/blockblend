"""Blender 5.2: blender -b -P tests/blender_startup.py (no --factory-startup)."""
from pathlib import Path
import sys

import addon_utils
import bpy

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
# addon_utils runs register() inside RestrictBlend, unlike a direct register().
if not addon_utils.check('blender_addon')[1]:
    assert addon_utils.enable('blender_addon') is not None
import blender_addon
assert Path(blender_addon.__file__).resolve().parent == root / 'blender_addon'
assert bpy.types.VIEW3D_PT_blockblend.bl_category == 'BlockBlend'
# Inspect registered panels across modules, including those hidden by selection.
sidebars = [p for p in bpy.types.Panel.__subclasses__()
            if p.__module__.startswith(blender_addon.__name__ + '.') and p.is_registered
            and p.bl_region_type == 'UI']
assert {p.bl_category for p in sidebars} == {'BlockBlend', '资产'}
editors = {p.bl_space_type for p in sidebars}
assert editors == {'VIEW_3D', 'IMAGE_EDITOR', 'NODE_EDITOR'}
for editor in editors:
    panels = [p for p in sidebars if p.bl_space_type == editor and p.bl_category == 'BlockBlend']
    root_panel, = [p for p in panels if not getattr(p, 'bl_parent_id', '')]
    assert all(p == root_panel or p.bl_parent_id == root_panel.bl_idname for p in panels)
assert bpy.types.VIEW3D_PT_blockblend_model.bl_parent_id == 'VIEW3D_PT_blockblend'
assert bpy.types.BLOCKBLEND_PT_preview.bl_parent_id == 'VIEW3D_PT_blockblend'
library = bpy.types.BLOCKBLEND_PT_motion_library
assert (library.bl_space_type, library.bl_region_type, library.bl_context) == ('PROPERTIES', 'WINDOW', 'object')
assert bpy.types.BLOCKBLEND_PT_action_events.bl_parent_id == library.bl_idname
assert bpy.types.BLOCKBLEND_PT_motion_molang.bl_parent_id == library.bl_idname
assert hasattr(bpy.types.Scene, 'blockblend_enabled')
assert bpy.ops.blockblend.add_marker.get_rna_type()
print('STARTUP OK', bpy.app.version_string)
