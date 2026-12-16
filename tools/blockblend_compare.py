"""Compare a saved Blender Action to tools/blockblend_capture.js in headless Blender."""
import math

import bpy
from mathutils import Matrix, Vector
import numpy as np

from blender_addon import animlib, coord, exporter_bbmodel, molang_preview
from blender_addon.controller_nodes import _export_name


def compare(scene, arm, trace, action_name=None):
    if trace.get('format') != 'blockblend.pose.1' or not trace.get('frames'):
        raise ValueError('请选择 BlockBlend 逐帧采样获得的 .bbpose.json')
    name = action_name or trace['action']
    matches = [act for _, act in animlib.action_entries(bpy.data, arm)
               if act and name in (_export_name(act), act.name)]
    if len(matches) != 1:
        raise ValueError(f'找不到唯一的动作 {name}，请用 --action 指定 Blender 的动作名')
    scene.blockblend_active_armature = arm
    if not animlib.activate(scene, arm, matches[0]['blockblend_id']):
        raise ValueError(f'无法激活 {name}')
    arm.data.pose_position = 'POSE'
    molang_preview.sync_for_arm(scene, arm)
    names, cube_ids = trace['names'], trace.get('cubes', [])
    bones = [arm.pose.bones.get(n) for n in names]
    if not names or not all(bones) or len(set(names)) != len(names):
        raise ValueError(f"骨骼重复或缺失 {set(names) - set(arm.pose.bones.keys())}")
    if len(cube_ids) != len(set(cube_ids)):
        raise ValueError('方块采样存在重复 UUID')
    # Native Blender cubes have short internal IDs. Match the actual UUID used
    # by .bbmodel export, just as for imported Blockbench cubes.
    cubes = {exporter_bbmodel._uuid(str(o['blockblend_bb']['id'])): o
             for o in arm.children if o.type == 'MESH' and o.get('blockblend_bb')
             and o['blockblend_bb'].get('id') and o['blockblend_bb'].get('type') != 'mesh'}
    missing = set(cube_ids) - cubes.keys()
    if missing:
        raise ValueError(f'有 {len(missing)} 个方块 UUID 不匹配。不同工程请设为不采样方块')
    axes = Matrix(((-1, 0, 0, 0), (0, 0, 1, 0), (0, 1, 0, 0), (0, 0, 0, 1)))
    fps = coord.effective_fps(scene)
    result = dict(blockbench=trace['version'], blender=bpy.app.version_string, action=name,
                  sample_fps=trace.get('fps'), scene_fps=fps,
                  bones=len(names), cubes=len(cube_ids), extra_bones=sorted(set(arm.pose.bones.keys())-set(names)),
                  extra_cubes=len(set(cubes)-set(cube_ids)) if cube_ids else None,
                  box_frames=0, maxima={}, frames=[])
    previous = -1
    unresolved = set()
    for sample in trace['frames']:
        time = float(sample['time'])
        if not math.isfinite(time) or time < 0 or time <= previous:
            raise ValueError('采样时间需单调递增')
        previous = time
        frame = time * fps + 1
        scene.frame_set(math.floor(frame), subframe=frame % 1)
        bpy.context.view_layer.update()
        if molang_preview.status():
            raise ValueError(molang_preview.status())
        unresolved.update(molang_preview.missing_inputs())
        row = dict(time=time, frame=frame)

        def record(key, labels, delta):
            if not np.all(np.isfinite(delta)):
                raise ValueError(f'{time}s 的 {key} 包含无效值')
            index = np.unravel_index(delta.argmax(), delta.shape)
            magnitude = row[key] = float(delta[index])
            if key not in result['maxima'] or magnitude > result['maxima'][key]['max']:
                result['maxima'][key] = dict(max=magnitude, time=time, frame=frame,
                                             name=labels[index[0]])

        expected = np.asarray(sample['matrices'], dtype=np.float64).reshape(len(names), 4, 4)
        model = axes @ arm.matrix_world
        actual = np.asarray([model @ bone.matrix @ axes for bone in bones], dtype=np.float64)
        actual[:, :3, 3] *= 16
        diff = abs(expected.transpose(0, 2, 1) - actual)
        record('position', names, diff[:, :3, 3])
        record('basis', names, diff[:, :3, :3])
        if cube_ids and 'bounds' in sample:
            rows = []
            for uid in cube_ids:
                obj = cubes[uid]
                points = [coord.pivot_from_translation(obj.matrix_world @ Vector(v), 16)
                          for v in obj.bound_box]
                rows.append([min(axis) for axis in zip(*points)] + [max(axis) for axis in zip(*points)])
            boxes = np.asarray(sample['bounds'], dtype=np.float64).reshape(len(rows), 6)
            record('bounds', [cubes[uid].name for uid in cube_ids], abs(boxes - rows))
            result['box_frames'] += 1
        result['frames'].append(row)
    result['missing_inputs'] = sorted(unresolved)
    return result
