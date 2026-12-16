"""Molang authoring controls, kept separate from the existing animation UI."""
import bpy

from . import animlib
from .ui import _mcblend_arm


def _rig(context):
    if getattr(getattr(context, "area", None), "type", "") == "PROPERTIES":
        from .motion_ui import _owner
        return _owner(context) or _mcblend_arm(context.scene)
    return _mcblend_arm(context.scene)


def _target(context):
    arm = _rig(context)
    pb = getattr(context, "active_pose_bone", None)
    if arm is None or pb is None or pb.id_data != arm:
        return None
    action = animlib.current_action(arm)
    if action is None:
        return None
    from .coord import frame_to_time
    scene = context.scene
    t = frame_to_time(scene.frame_current_final, scene.render.fps / scene.render.fps_base,
                      animlib.time_origin(scene, arm))
    return arm, pb, action, animlib.kf_time_key(t)


def _channel_changed(self, context):
    target = _target(context)
    if target is None:
        return
    _, pb, action, time_key = target
    rec = (animlib.kf_sidecar(action).get("expr", {})
           .get(pb.name, {}).get(self.channel, {}).get(time_key, {}))
    self.x, self.y, self.z = (str(rec.get(axis, "0")) for axis in "xyz")


class BlockBlendMolangEdit(bpy.types.Operator):
    """Write a Molang pre-point on the active bone at the current time."""
    bl_idname = "blockblend.molang_edit"
    bl_label = "编辑 Molang 关键帧"
    bl_options = {'REGISTER', 'UNDO'}

    channel: bpy.props.EnumProperty(items=(
        ('rotation', "旋转（度）", ""), ('position', "位置（像素）", ""),
        ('scale', "缩放", "")), name="通道", update=_channel_changed)
    x: bpy.props.StringProperty(name="X", default="0")
    y: bpy.props.StringProperty(name="Y", default="0")
    z: bpy.props.StringProperty(name="Z", default="0")
    remove: bpy.props.BoolProperty(name="删除这个表达式帧", default=False)

    def invoke(self, context, event):
        if _target(context) is None:
            self.report({'ERROR'}, "请在姿态模式选中当前模型的骨骼和动画")
            return {'CANCELLED'}
        self.channel = "rotation"
        _channel_changed(self, context)
        return context.window_manager.invoke_props_dialog(self, width=550)

    def draw(self, context):
        col = self.layout.column(align=True)
        col.prop(self, "channel")
        for axis in "xyz":
            col.prop(self, axis)
        col.prop(self, "remove")
        col.label(text="表达式按当前播放时间求值；数值也可直接输入")

    def execute(self, context):
        from . import molang_preview, serialize_mc, watcher
        target = _target(context)
        if target is None:
            self.report({'ERROR'}, "当前动画或骨骼已经变化")
            return {'CANCELLED'}
        arm, pb, action, time_key = target
        if not self.remove and not any(c.strip() for c in (self.x, self.y, self.z)):
            self.report({'ERROR'}, "至少填写一个轴")
            return {'CANCELLED'}
        sc = animlib.kf_sidecar(action)
        if self.remove:
            bone_channels = sc.get("expr", {}).get(pb.name, {})
            channel_keys = bone_channels.get(self.channel, {})
            channel_keys.pop(time_key, None)
            if not channel_keys:
                bone_channels.pop(self.channel, None)
            if not bone_channels:
                sc.get("expr", {}).pop(pb.name, None)
            if not sc.get("expr"):
                sc.pop("expr", None)
        else:
            # Avoid two keys at exactly the same time in the outgoing payload.
            frame = context.scene.frame_current_final
            path = f'pose.bones["{pb.name}"].'
            suffixes = {
                "rotation": ("rotation_euler", "rotation_quaternion", "rotation_axis_angle"),
                "position": ("location",),
                "scale": ("scale",),
            }[self.channel]
            target_paths = {path + s for s in suffixes}
            for fc in serialize_mc._anim_fcurves(action, arm):
                if fc.data_path in target_paths and any(
                        abs(float(k.co[0]) - frame) < 1e-4
                        for k in fc.keyframe_points):
                    self.report({'ERROR'}, "这个时间已有普通关键帧，请先移走该通道关键帧")
                    return {'CANCELLED'}
            rec = (sc.setdefault("expr", {}).setdefault(pb.name, {})
                   .setdefault(self.channel, {}).get(time_key, {}))
            rec.update(x=self.x.strip() or "0", y=self.y.strip() or "0",
                       z=self.z.strip() or "0")
            rec.setdefault("interpolation", "linear")
            sc["expr"][pb.name][self.channel][time_key] = rec
        animlib.kf_sidecar_store(action, sc)
        if context.scene.blockblend_molang_preview:
            molang_preview.refresh(context.scene, arm)
            molang_preview.apply(context.scene, arm)
        if context.scene.blockblend_enabled:
            watcher._anim_dirty = True
            watcher._request_sync()
        return {'FINISHED'}


class BlockBlendMolangRefresh(bpy.types.Operator):
    bl_idname = "blockblend.molang_refresh"
    bl_label = "更新 Molang 预览"

    def execute(self, context):
        from . import molang_preview
        arm = _mcblend_arm(context.scene)
        if arm is None:
            return {'CANCELLED'}
        molang_preview.refresh(context.scene, arm)
        if molang_preview.status():
            self.report({'WARNING'}, molang_preview.status())
        molang_preview.apply(context.scene, arm)
        return {'FINISHED'}


class BlockBlendMolangJump(bpy.types.Operator):
    bl_idname = "blockblend.molang_jump"
    bl_label = "跳至表达式关键帧"
    time: bpy.props.FloatProperty(name="时间（秒）")

    def execute(self, context):
        import math
        from .coord import time_to_frame
        scene = context.scene
        frame = time_to_frame(self.time, scene.render.fps / scene.render.fps_base,
                              animlib.time_origin(scene, _rig(context)))
        whole = math.floor(frame)
        scene.frame_set(whole, subframe=frame - whole)
        return {'FINISHED'}


def _expr_count(action):
    expr = animlib.kf_sidecar(action).get("expr", {})
    return sum(len(keys) for channels in expr.values() if isinstance(channels, dict)
               for keys in channels.values() if isinstance(keys, dict))


def draw_keyframe_controls(layout, context):
    col = layout.column(align=True)
    target = _target(context)
    if target is not None:
        _, pb, action, _ = target
        col.label(text=f"当前骨骼：{pb.name}")
        for channel, keys in (animlib.kf_sidecar(action).get("expr", {})
                              .get(pb.name, {}) or {}).items():
            for time_key in sorted(keys, key=float):
                op = col.operator("blockblend.molang_jump",
                                  text=f"{channel} · {time_key} 秒", icon='KEYFRAME')
                op.time = float(time_key)
    else:
        arm = _rig(context)
        action = animlib.current_action(arm) if arm else None
        if action is not None:
            for bone_name, channels in (animlib.kf_sidecar(action).get("expr", {}) or {}).items():
                if not isinstance(channels, dict):
                    continue
                for channel, keys in channels.items():
                    if not isinstance(keys, dict):
                        continue
                    for time_key in sorted(keys, key=float):
                        op = col.operator("blockblend.molang_jump",
                                          text=f"{bone_name} · {channel} · {time_key} 秒", icon='KEYFRAME')
                        op.time = float(time_key)
    edit = col.row()
    edit.enabled = target is not None
    edit.operator("blockblend.molang_edit", text="编辑当前时间表达式" if target is not None else "在姿态模式选中骨骼以编辑")


class BlockBlendMolangPanel(bpy.types.Panel):
    bl_label = "Molang 表达式"
    bl_idname = "BLOCKBLEND_PT_motion_molang"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = 'object'
    bl_parent_id = 'BLOCKBLEND_PT_motion_library'
    bl_options = {'DEFAULT_CLOSED'}
    bl_order = 20

    @classmethod
    def poll(cls, context):
        from .motion_ui import _owner
        arm = _owner(context)
        return arm is not None and animlib.current_action(arm) is not None

    def draw_header_preset(self, context):
        arm = _rig(context)
        action = animlib.current_action(arm) if arm else None
        count = _expr_count(action) if action else 0
        if count:
            self.layout.label(text=str(count))

    def draw(self, context):
        draw_keyframe_controls(self.layout, context)


_CLASSES = (BlockBlendMolangEdit, BlockBlendMolangRefresh,
            BlockBlendMolangJump, BlockBlendMolangPanel)


def register():
    for cls in _CLASSES:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)
