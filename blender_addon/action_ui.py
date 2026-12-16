"""Open Blender's native editor and manage Bedrock events in Object Properties."""
import json

import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, IntProperty, StringProperty

from . import animlib, coord
from .ui import (_LOOP_TEXTS,
                 _animation_rig, _frame_editor, _mcblend_arm, _split_editor)

# Retain string references for Blender's dynamic enum API.
_choices = []


class BlockBlendOpenActionEditor(bpy.types.Operator):
    bl_idname = "blockblend.open_action_editor"
    bl_label = "打开动作编辑器"
    bl_description = "选中当前模型，复用或在下方打开原生动作编辑器，保留视口和控制器"

    @classmethod
    def poll(cls, context):
        from . import native_export
        return context.area is not None and (native_export.target(context) is not None
                                             or _mcblend_arm(context.scene) is not None)

    def execute(self, context):
        from . import native_export
        subject = native_export.target(context)
        arm = subject or _mcblend_arm(context.scene)
        if context.mode not in {'OBJECT', 'POSE'} or (context.mode == 'POSE' and context.active_object != arm):
            self.report({'ERROR'}, "请先退出编辑模式或其他模型的姿态模式")
            return {'CANCELLED'}
        if arm.name not in context.view_layer.objects or not arm.visible_get():
            self.report({'ERROR'}, "请先显示要编辑的物体或骨架")
            return {'CANCELLED'}

        def is_action(area):
            return area.type == 'DOPESHEET_EDITOR' and area.spaces.active.mode == 'ACTION'

        area = next((a for a in context.screen.areas if is_action(a)), None)
        split = not area
        if split:
            # An Object Properties button should split the large viewport,
            # never turn half of the narrow Properties column into a timeline.
            if context.area.type == 'PROPERTIES':
                view = max((a for a in context.screen.areas if a.type == 'VIEW_3D'),
                           key=lambda a: a.width * a.height, default=None)
                if view:
                    region = next(r for r in view.regions if r.type == 'WINDOW')
                    with context.temp_override(area=view, region=region):
                        area = _split_editor(context)
            else:
                area = _split_editor(context)
            if area is None:
                self.report({'ERROR'}, "当前区域无法分屏，请退出全屏或手动切换到动作编辑器")
                return {'CANCELLED'}
            area.type = 'DOPESHEET_EDITOR'
            area.spaces.active.ui_mode = 'ACTION'
        arm.select_set(True)
        context.view_layer.objects.active = arm
        if subject is None:
            from . import motion_ui
            motion_ui.show_library(context, arm, fit=split)
        if split:
            _frame_editor(context.window, area, bpy.ops.action.view_all, is_action)
        return {'FINISHED'}


def _clips(self, context):
    global _choices
    if context is None:
        return []
    arm = _mcblend_arm(context.scene)
    fps = coord.effective_fps(context.scene)
    options = []
    if arm:
        for entry, action in animlib.action_entries(bpy.data, arm):
            if not action:
                continue
            group = action.blockblend_export_group
            from .motion_time import frame_range
            first, last = frame_range(context.scene, arm, entry, action)
            length = coord.animation_length(last, fps, first)
            title = f"{group}  /  {action.name}    ·    {length:.3g} 秒    ·    {_LOOP_TEXTS[entry['loop']]}"
            options.append((entry['id'], title, ''))
    _choices = sorted(options, key=lambda item: item[1].casefold())
    return _choices


class BlockBlendFindAction(bpy.types.Operator):
    bl_idname = "blockblend.anim_find"
    bl_label = "查找当前模型的动作"
    bl_property = "clip"
    clip: EnumProperty(items=_clips, options={'SKIP_SAVE'})

    def invoke(self, context, event):
        context.window_manager.invoke_search_popup(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        return bpy.ops.blockblend.anim_use(anim_id=self.clip)


_EVENTS = {'timeline': '时间轴脚本', 'sound_effects': '声音', 'particle_effects': '粒子'}


def _metadata(action):
    return json.loads(action.get('blockblend_metadata', '{}'))


def _events(fields):
    for kind in _EVENTS:
        for stamp, values in fields.get(kind, {}).items():
            for i, item in enumerate(values if isinstance(values, list) else [values]):
                yield kind, stamp, i, item


def _event_at(table, stamp, index):
    values = table.get(stamp, [])
    values = list(values) if isinstance(values, list) else [values]
    if not 0 <= index < len(values):
        raise ValueError("该事件已更改，请重新选择")
    return values


class BlockBlendEventEdit(bpy.types.Operator):
    bl_idname = "blockblend.anim_event"
    bl_label = "编辑动画事件"
    bl_options = {'REGISTER', 'UNDO'}

    kind: EnumProperty(name="类型", items=[(key, label, '') for key, label in _EVENTS.items()])
    stamp: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
    index: IntProperty(default=-1, options={'HIDDEN', 'SKIP_SAVE'})
    seconds: FloatProperty(name="时间（秒）", min=0, precision=4)
    effect: StringProperty(name="效果别名", options={'SKIP_SAVE'})
    locator: StringProperty(name="挂点", options={'SKIP_SAVE'})
    script: StringProperty(name="脚本", options={'SKIP_SAVE'})
    bind: BoolProperty(name="跟随实体", default=True, options={'SKIP_SAVE'})
    remove: BoolProperty(name="删除该事件", options={'SKIP_SAVE'})

    def invoke(self, context, event):
        scene = context.scene
        self.seconds = coord.frame_to_time(scene.frame_current_final, coord.effective_fps(scene),
                                          animlib.time_origin(scene, _animation_rig(context)))
        if self.stamp:
            self.seconds = float(self.stamp)
            action = _event_action(context)
            if not action:
                return {'CANCELLED'}
            table = _metadata(action).get('fields', {}).get(self.kind, {})
            try:
                item = _event_at(table, self.stamp, self.index)[self.index]
            except ValueError as exc:
                self.report({'ERROR'}, str(exc))
                return {'CANCELLED'}
            if self.kind == 'timeline':
                self.script = item
            else:
                self.effect = item.get('effect', '')
                self.locator = item.get('locator', '')
                self.script = item.get('pre_effect_script', '')
                self.bind = item.get('bind_to_actor', True)
        return context.window_manager.invoke_props_dialog(self, width=420)

    def draw(self, context):
        layout = self.layout
        if not self.stamp:
            layout.prop(self, 'kind', expand=True)
        else:
            layout.label(text=_EVENTS[self.kind])
        layout.prop(self, 'seconds')
        if self.kind != 'timeline':
            layout.prop(self, 'effect')
        if self.kind == 'particle_effects':
            layout.prop(self, 'locator')
            layout.prop(self, 'bind')
        if self.kind != 'sound_effects':
            layout.prop(self, 'script')
        if self.stamp:
            layout.prop(self, 'remove')

    def execute(self, context):
        action = _event_action(context)
        if not action:
            return {'CANCELLED'}
        metadata = _metadata(action)
        table = metadata.setdefault('fields', {}).setdefault(self.kind, {})
        stamp = next((t for t in table if abs(float(t) - self.seconds) < .00005),
                     str(round(self.seconds, 4)))
        item = {}
        if self.stamp:
            try:
                values = _event_at(table, self.stamp, self.index)
            except ValueError as exc:
                self.report({'ERROR'}, str(exc))
                return {'CANCELLED'}
            del table[self.stamp]
            item = values.pop(self.index)
            if values:
                table[self.stamp] = values[0] if len(values) == 1 else values
        if not self.remove:
            if self.kind == 'timeline':
                item = self.script.strip()
            else:
                item['effect'] = self.effect.strip()
                if self.kind == 'particle_effects':
                    for k, v in [('locator', self.locator.strip()), ('pre_effect_script', self.script.strip()),
                                 ('bind_to_actor', False if not self.bind else None)]:
                        if v or v is False:
                            item[k] = v
                        else:
                            item.pop(k, None)
            if not item or (self.kind != 'timeline' and not item['effect']):
                self.report({'ERROR'}, "请填写脚本或效果别名")
                return {'CANCELLED'}
            values = table.get(stamp, [])
            values = values if isinstance(values, list) else [values]
            values.insert(self.index if stamp == self.stamp else len(values), item)
            table[stamp] = values[0] if len(values) == 1 else values
        if not table:
            del metadata['fields'][self.kind]
        from .native_export import bind_rig
        arm = _animation_rig(context)
        try:
            bind_rig(context.scene, arm)
        except ValueError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        action['blockblend_metadata'] = json.dumps(metadata, ensure_ascii=False)
        from . import molang_preview
        molang_preview.sync_for_arm(context.scene, arm)
        return {'FINISHED'}


def _event_action(context):
    arm = _animation_rig(context)
    if arm and arm.get('blockblend_bb_bones') is None:
        return getattr(arm.animation_data, 'action', None)
    return animlib.current_action(arm)


class BLOCKBLEND_PT_action_events(bpy.types.Panel):
    bl_label = "动画事件"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = 'object'
    bl_parent_id = 'BLOCKBLEND_PT_motion_library'
    bl_options = {'DEFAULT_CLOSED'}
    bl_order = 30

    @classmethod
    def poll(cls, context):
        from .motion_ui import editing
        return editing(context) and _event_action(context) is not None

    def draw(self, context):
        action = _event_action(context)
        layout = self.layout
        if _animation_rig(context).get('blockblend_bb_bones') is not None:
            layout.operator('blockblend.controller_play', text='预览当前动作', icon='PLAY').action_only = True
        layout.operator('blockblend.anim_event', text="在播放头添加事件", icon='ADD')
        fields = _metadata(action).get('fields', {})
        for kind, stamp, i, item in sorted(_events(fields), key=lambda e: float(e[1])):
            row = layout.row(align=True)
            row.operator('blockblend.molang_jump', text=f"{float(stamp):g} 秒", icon='KEYFRAME').time = float(stamp)
            label = item if kind == 'timeline' else item.get('effect', '未命名')
            op = row.operator('blockblend.anim_event', text=f"{_EVENTS[kind]} · {label}")
            op.kind, op.stamp, op.index = kind, stamp, i


_CLASSES = (BlockBlendOpenActionEditor, BlockBlendFindAction, BlockBlendEventEdit, BLOCKBLEND_PT_action_events)


def register():
    for cls in _CLASSES:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)
    _choices.clear()
