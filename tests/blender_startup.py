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
assert hasattr(bpy.types.Scene, 'blockblend_enabled')
assert bpy.ops.blockblend.add_marker.get_rna_type()
print('STARTUP OK', bpy.app.version_string)
