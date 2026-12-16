"""Run with blender -b --factory-startup --python-exit-code 1 -P tests/headless_workspace_rt.py."""
import json
from pathlib import Path
import sys
import tempfile

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blender_addon

blender_addon.register()
with tempfile.TemporaryDirectory() as directory:
    scene = bpy.context.scene
    path = Path(directory) / '资源包/models/entity/test.json'
    path.parent.mkdir(parents=True)
    models = [dict(description=dict(identifier='geometry.' + key, texture_width=64,
                                    texture_height=64, custom=True),
                   bones=[dict(name='body', pivot=[0, 0, 0],
                               cubes=[dict(origin=[0, 0, 0], size=[4, 4, 4], uv=[2, 3], custom=1)])])
              for key in ('alpha', 'beta')]
    path.write_text(json.dumps({'format_version': '1.12.0', 'minecraft:geometry': models}))
    raw = path.read_bytes()
    scene.blockblend_directory = directory
    ops = bpy.ops.blockblend
    assert ops.scan_models() == {'FINISHED'}
    assert len(scene.blockblend_models) == 2
    scene.blockblend_model_search = 'BETA'
    assert scene.blockblend_model_index == 1
    scene.blockblend_model_search = ''
    assert ops.open_workspace_model(index=0) == {'FINISHED'}
    arm = scene.blockblend_active_armature
    assert ops.save_workspace_model() == {'FINISHED'}
    assert raw == path.read_bytes()
    cube = next(o for o in arm.children if o.type == 'MESH')
    cube.location.x += 0.25
    assert ops.open_workspace_model(index=1) == {'FINISHED'}
    assert cube.hide_get()
    assert ops.open_workspace_model(index=0) == {'FINISHED'}
    assert not cube.hide_get()
    assert scene.blockblend_active_armature == arm
    scene.blockblend_model_index = 1
    assert ops.save_workspace_model() == {'FINISHED'}
    data = json.loads(path.read_bytes())['minecraft:geometry']
    assert data[1] == models[1]
    assert data[0]['description'] == models[0]['description']
    edited = data[0]['bones'][0]['cubes'][0]
    assert edited['origin'] == [4, 0, 0] and edited['custom'] == 1 and '_uid' not in edited
    assert Path(str(path) + '.blockblend.bak').read_bytes() == raw
    assert ops.open_workspace_model(index=1) == {'FINISHED'}
    assert ops.save_workspace_model() == {'FINISHED'}
    assert json.loads(path.read_bytes())['minecraft:geometry'] == data
    blend = str(Path(directory) / 'workspace.blend')
    bpy.ops.wm.save_as_mainfile(filepath=blend)
    bpy.ops.wm.open_mainfile(filepath=blend)
    assert len(bpy.context.scene.blockblend_models) == 2
    assert ops.open_workspace_model(index=0) == {'FINISHED'}
    assert ops.save_workspace_model() == {'FINISHED'}
    assert json.loads(path.read_bytes())['minecraft:geometry'] == data
    data[0]['bones'][0]['cubes'][0]['size'] = [8, 8, 8]
    path.write_text(json.dumps({'format_version': '1.12.0', 'minecraft:geometry': data}))
    try:
        ops.save_workspace_model()
    except RuntimeError as exc:
        assert '已被修改' in str(exc)
    else:
        raise AssertionError('External modification was not detected')
    prior = bpy.context.scene.blockblend_active_armature
    assert ops.detach_workspace_model() == {'FINISHED'}
    assert not ops.save_workspace_model.poll()
    assert ops.open_workspace_model(index=0) == {'FINISHED'}
    assert bpy.context.scene.blockblend_active_armature != prior
    assert json.loads(path.read_bytes())['minecraft:geometry'] == data
blender_addon.unregister()
print('WORKSPACE OK')
