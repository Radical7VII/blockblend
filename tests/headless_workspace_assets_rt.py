"""Exercise the linked resource pack on Blender 4.4 and 5.x."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blender_addon
from blender_addon import jsonimport, workspace_ui, workspace_editor, workspace_preview


def write(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc), encoding='utf8')


def fixture(pack):
    geo = pack / 'models/entity/demo.geo.json'
    tex = pack / 'textures/entity/skin.png'
    anim = pack / 'animations/shared.animation.json'
    write(geo, {'format_version': '1.12.0', 'minecraft:geometry': [
        dict(description=dict(identifier='geometry.robot', texture_width=16, texture_height=16),
             bones=[dict(name='body', pivot=[0, 0, 0], cubes=[
                 dict(origin=[0, 0, 0], size=[3, 4, 2], uv=[0, 0])])])]})
    write(pack / 'entity/demo.entity.json', {'minecraft:client_entity': {'description': dict(
        geometry=dict(default='geometry.robot'), textures=dict(default='textures/entity/skin',
        blue='textures/entity/blue'), animations=dict(walk='animation.demo.walk', idle='animation.demo.idle'))}})
    write(anim, dict(format_version='1.8.0', animations={
        'animation.demo.walk': dict(animation_length=1, bones=dict(body=dict(
            position={'0.0': [0, 0, 0], '1.0': [4, 0, 0]}, rotation=[0, 20, 0]))),
        'animation.demo.idle': dict(bones=dict(body=dict(scale=1))),
        'animation.other': dict(bones=dict(other=dict(rotation=[0, 0, 0]))) }))
    tex.parent.mkdir(parents=True)
    image = bpy.data.images.new('fixture',16,16,alpha=True)
    image.pixels[:] = [0, 1, 0, 1] * 256
    image.file_format = 'PNG'
    image.save(filepath=str(tex))
    bpy.data.images.remove(image)
    tex.with_name('blue.png').write_bytes(tex.read_bytes())
    return geo, tex, anim


def test(directory):
    scene = bpy.context.scene
    area = next(a for a in bpy.context.screen.areas if a.type == 'VIEW_3D')
    area.ui_type = workspace_editor.TYPE
    assert area.spaces.active.tree_type == 'BlockBlendAssetTree'
    area.ui_type = 'VIEW_3D'
    geo, tex, anim = fixture(Path(directory)/'rp')
    files = (geo, tex, anim)
    original = [p.read_bytes() for p in files]
    scene.blockblend_directory = directory
    ops = bpy.ops.blockblend
    assert ops.scan_models() == {'FINISHED'}
    item = scene.blockblend_models[0]
    assert item.has_clip and item.has_image and scene.blockblend_model_index == 0
    preview = workspace_ui.workspace_thumbs.request(Path(directory), item)
    assert preview.shape[:2] == (workspace_preview.SIZE,)*2
    assert preview[:, :, 1].max() > .6 and not preview[:, :, 0].max()
    assert ops.asset_browser() == {'FINISHED'}
    arm = scene.blockblend_active_armature
    link = json.loads(arm[workspace_ui.LINK])
    assert link['count'] == 2 and len(link['images']) == 2
    cube = next(o for o in arm.children if o.type == 'MESH')
    node = next(n for n in cube.data.materials[0].node_tree.nodes if n.type == 'TEX_IMAGE')
    image = node.image
    assert any(link.to_socket.name == 'Alpha' for link in node.outputs['Alpha'].links)
    assert node.interpolation == 'Closest'
    assert ops.workspace_texture(index=1) == {'FINISHED'} and node.image != image
    assert ops.workspace_texture(index=0) == {'FINISHED'} and node.image == image
    assert ops.save_workspace_model() == {'FINISHED'}
    assert [p.read_bytes() for p in files] == original
    cube.location.x += .25
    image.pixels[:4] = [1, 0, 0, 1]
    image.update()
    action = arm.animation_data.action
    curves = jsonimport._anim_fcurves_for(action, arm)
    curve = next(c for c in curves if c.data_path.endswith('.location') and c.array_index == 0)
    curve.keyframe_points[-1].co.y += .5
    curve.update()
    scene.frame_set(1)
    tex.write_bytes(original[1] + b'outside')
    try:
        ops.save_workspace_model()
    except RuntimeError as exc:
        assert 'skin.png' in str(exc)
    else:
        raise AssertionError('PNG conflict was ignored')
    assert geo.read_bytes() == original[0] and anim.read_bytes() == original[2]
    tex.write_bytes(original[1])
    assert ops.save_workspace_model() == {'FINISHED'}
    after = [p.read_bytes() for p in files]
    assert all(x != y for x, y in zip(original, after)), [x != y for x,y in zip(original,after)]
    check = bpy.data.images.load(str(tex), check_existing=False)
    assert list(check.pixels[:4]) == [1, 0, 0, 1]
    old, new = (json.loads(raw)['animations'] for raw in (original[2], after[2]))
    for key in ('animation.demo.idle', 'animation.other'):
        assert new[key] == old[key]
    body = new['animation.demo.walk']['bones']['body']
    assert body['rotation'] == [0,20,0]
    assert body['position'] != old['animation.demo.walk']['bones']['body']['position']
    assert ops.save_workspace_model() == {'FINISHED'}
    assert [p.read_bytes() for p in files] == after
    for path, raw in zip(files, original):
        assert Path(str(path)+'.blockblend.bak').read_bytes() == raw
    blend = str(Path(directory) / 'linked.blend')
    bpy.ops.wm.save_as_mainfile(filepath=blend)
    bpy.ops.wm.open_mainfile(filepath=blend)
    image = bpy.data.images[link['images'][0]['name']]
    assert list(image.pixels[:4]) == [1, 0, 0, 1]
    assert ops.save_workspace_model() == {'FINISHED'}
    assert [p.read_bytes() for p in files] == after
    image.pixels[:4] = [0, 0, 1, 1]
    image.update()
    assert ops.save_workspace_model() == {'FINISHED'}
    check = bpy.data.images.load(str(tex), check_existing=False)
    assert list(check.pixels[:4]) == [0, 0, 1, 1]


if __name__ == '__main__':
    blender_addon.register()
    with TemporaryDirectory() as directory:
        test(directory)
    blender_addon.unregister()
    print('LINKED ASSETS OK')

