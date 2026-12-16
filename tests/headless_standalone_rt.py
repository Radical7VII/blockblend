"""Blender 5.2: native-layer edits, offline Action library, export and re-import."""
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blender_addon
from blender_addon import animlib, asset_io, live_apply, exporter_anim, exporter_geo, importer, jsonimport, loader


def near(actual, expected):
    assert max(abs(a-b) for a, b in zip(actual, expected, strict=True)) < 1e-3, (actual, expected)


bpy.ops.wm.read_factory_settings(use_empty=True)
blender_addon.register()
scene = bpy.context.scene
model = dict(description=dict(texture_width=32, texture_height=32), bones=[
    dict(name='body', pivot=[2, 3, 4], rotation=[17, 12, 4]),
    dict(name='arm', parent='body', pivot=[3, 7, 2], rotation=[3, 5, 8], mirror=True,
         locators={'tip': dict(offset=[1, 9, 3], rotation=[11, 22, 33])},
         cubes=[dict(origin=[1, 2, 3], size=[2, 4, 3], pivot=[2, 4, 6], inflate=.25,
                     uv={'north': dict(uv=[2, 3], uv_size=[2, 4]),
                         'down': dict(uv=[7, 5], uv_size=[2, -3])})])])
arm, _ = jsonimport.import_geometry(scene, model)
arm.select_set(True)
arm.data.bones.active = arm.data.bones['arm']
assert bpy.ops.blockblend.add_locator(name='extra') == {'FINISHED'}
marker = bpy.data.objects['tip']
assert marker['blockblend_type'] == 'locator' and marker.parent_bone == 'arm'
initial = exporter_geo.snapshot(scene, arm)
output = exporter_geo.geometry(initial, arm.name)['minecraft:geometry'][0]['bones'][1]
near(output['locators']['tip']['offset'], [1, 9, 3])
near(output['locators']['tip']['rotation'], [11, 22, 33])
near(output['locators']['extra'], [3, 7, 2])
assert output['mirror'] and output['cubes'][0]['mirror']
assert output['cubes'][0]['uv'] == model['bones'][1]['cubes'][0]['uv']
mesh = next(obj.data for obj in arm.children if obj.type == 'MESH')
for loop in mesh.uv_layers.active.data:
    loop.uv.x += 1 / 32
mat = bpy.data.materials.new('paint')
mat.use_nodes = True
mesh.materials.append(mat)
node = mat.node_tree.nodes.new('ShaderNodeTexImage')
node.image = bpy.data.images.new('paint.png', width=32, height=32)
mesh_obj = next(o for o in arm.children if o.type == 'MESH')
mesh_obj.blockblend_cube_inflate = .75
marker.location.x += 1/16
changed = exporter_geo.snapshot(scene, arm)
assert changed['cubes'][0]['texture'] == 'paint.png'
near(changed['cubes'][0]['size'], [2, 4, 3])
assert changed['cubes'][0]['inflate'] == .75
near(changed['cubes'][0]['uv']['north']['uv'], [3, 3, 5, 7])
near(changed['bones'][2]['locators'][0]['position'], [-2, 9, 3])
# A model_changed event replaces the owner's collection by UUID, not by display name.
owner = next(b for b in changed['bones'] if b['name'] == 'arm')
remote = dict(owner, locators=[dict(owner['locators'][0], position=[-8, 9, 3])])
assert live_apply.apply_incremental_inplace(scene, bpy.data, arm, {'bones': [remote]})
assert bpy.data.objects.get('extra') is None and bpy.data.objects.get('tip') == marker
assert live_apply.apply_incremental_inplace(scene, bpy.data, arm, {
    'bones': [{k: v for k, v in owner.items() if k != 'locators'}]})
updated = exporter_geo.snapshot(scene, arm)
near(updated['bones'][2]['locators'][0]['position'], [-8, 9, 3])
with TemporaryDirectory() as tmp:
    folder = Path(tmp)
    path = folder / 'idle.animation.json'
    keys = {'0.0': [1, 2, 3], '0.07': [1, 2, 3], '0.275': [3, 4, 5]}
    path.write_text(json.dumps({'animations': {'test': dict(animation_length=.275,
        loop='hold_on_last_frame', bones={'arm': {'rotation': keys}})}}))
    data = exporter_anim.parse_file(path)
    job = exporter_anim.AnimationImport(scene, arm, data)
    job.step(2)
    job.cancel()
    assert not animlib.entries(arm) and not bpy.data.actions
    job = exporter_anim.AnimationImport(scene, arm, data)
    while not job.done:
        job.step(1)
    assert not job.warnings and animlib.current_action(arm)['export_group'] == 'idle'
    asset_io.export(scene, arm, 'batch', folder / 'out')
    anim = json.loads((folder / 'out' / path.name).read_text())['animations']['test']
    # Imported timestamps may lie between whole frames. The duration always
    # follows the editable scene range, including on the first batch export.
    assert (scene.frame_start, scene.frame_end) == (1, 8)
    assert anim['animation_length'] == round(7 / 24, 8) and anim['loop'] == 'hold_on_last_frame'
    assert bpy.ops.blockblend.anim_dup() == {'FINISHED'}
    duplicate = animlib.current_action(arm)
    assert duplicate.blockblend_export_group == 'idle'
    duplicate.blockblend_export_group = 'edited'
    scene.frame_end = 25
    asset_io.export(scene, arm, 'current', folder / 'duplicate.json')
    clips = json.loads((folder / 'duplicate.json').read_text())['animations']
    assert list(clips) == [duplicate.name] and clips[duplicate.name]['animation_length'] == 1
    assert bpy.ops.blockblend.anim_new() == {'FINISHED'}
    assert len(animlib.entries(arm)) == 3 and not scene.blockblend_enabled
    for time, xyz in keys.items():
        near(anim['bones']['arm']['rotation'][time], xyz)
    assert bpy.ops.blockblend.export_asset(kind='geo', filepath=str(folder/'rig')) == {'FINISHED'}
    scene.blockblend_identifier = 'geometry.renamed'
    assert bpy.ops.blockblend.export_asset(kind='geo', repeat_last=True) == {'FINISHED'}
    new_model, error = loader.load_geometry_dict(folder/'rig.geo.json')
    assert not error and jsonimport._geometry(new_model)['description']['identifier'] == 'geometry.renamed'
    asset_io.export(scene, arm, 'bbmodel', folder/'rig.bbmodel')
    new_model, error = loader.load_geometry_dict(folder/'rig.bbmodel')
    assert not error and new_model['bones'][1]['locators']['tip']
    new_arm, _ = jsonimport.import_geometry(scene, new_model)
    new_payload = exporter_geo.snapshot(scene, new_arm)
    near(new_payload['cubes'][0]['uv']['north']['uv'], [3, 3, 5, 7])
    near(new_payload['bones'][2]['locators'][0]['position'], [-8, 9, 3])
    assert live_apply.apply_incremental_inplace(scene, bpy.data, arm, {'bones': [dict(owner, locators=[])]})
    assert not any(o.get('blockblend_type') == 'locator' for o in arm.children)
    assert any(o.get('blockblend_type') == 'locator' for o in new_arm.children)

# Negative X swaps logical east/west, not the UV rotation direction. Exercise
# both file boundaries on real Blender loops, including the Bedrock top face.
rotated = {'north': dict(uv=[2, 3], uv_size=[4, 5], uv_rotation=90),
           'south': dict(uv=[9, 3], uv_size=[4, 5], uv_rotation=270),
           'up': dict(uv=[6, 1], uv_size=[-4, 2])}
mirrored = dict(name='negative', pivot=[0]*3, cubes=[
    dict(origin=[1, 1, 1], size=[-4, 5, 2], uv=rotated)])
rig, _ = jsonimport.import_geometry(scene, dict(bones=[mirrored]))
with TemporaryDirectory() as tmp:
    path = Path(tmp) / 'signed.bbmodel'
    asset_io.export(scene, rig, 'bbmodel', path)
    round_arm, _ = jsonimport.import_geometry(scene, asset_io.load_model(path))
    path = Path(tmp) / 'signed.geo.json'
    asset_io.export(scene, round_arm, 'geo', path)
    cube = asset_io.load_model(path)['minecraft:geometry'][0]['bones'][0]['cubes'][0]
    near(cube['size'], [-4, 5, 2])
    assert cube['uv'] == rotated, cube['uv']

# Exercise both the Blender six-face solver and the disabled-face path on
# real Mesh data. Replacing geometry must leave only one active UV layer.
mesh = bpy.data.meshes.new("UV test")
obj = bpy.data.objects.new("UV test", mesh)
scene.collection.objects.link(obj)
faces = {name: {'uv': [i*4, 0, i*4+4, 4]} for i, name in enumerate(importer._MC_SIDES)}
data = dict(size=[4, 4, 4], origin=[0]*3, pivot=[0]*3, texture_size=[32, 16], uv=faces)
for count in (6, 6, 5, 5, 6):
    if count == 5:
        faces.pop('north', None)
    else:
        faces.setdefault('north', {'uv': [0, 0, 4, 4]})
    importer._rebuild_mesh(mesh, obj, data, 16)
    assert len(mesh.polygons) == count and len(mesh.uv_layers) == 1
    coords = mesh.uv_layers.active.data
    assert len(coords) == count*4
    assert min(uv.uv.x for uv in coords) == (0 if count == 6 else 4/32)
    assert {uv.uv.y for uv in coords} == {.75, 1}

blender_addon.unregister()
print('STANDALONE OK')
