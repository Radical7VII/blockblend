"""Native resource bindings and Blockbench placeholder controls."""
import json
from pathlib import Path
import re
import time

import bpy
from bpy.props import (BoolProperty, CollectionProperty, EnumProperty,
                       FloatProperty, IntProperty, StringProperty)

from . import animlib, molang_preview, preview_assets
from .ui import _mcblend_arm, _panel_arm


class BlockBlendEffectFile(bpy.types.PropertyGroup):
    alias: StringProperty(name="事件别名")
    identifier: StringProperty(name="资源标识符")
    kind: EnumProperty(items=[('sound', "声音", ""), ('particle', "粒子", "")])
    path: StringProperty(name="文件", subtype='FILE_PATH')
    texture: StringProperty(name="贴图", description="留空时从资源包解析", subtype='FILE_PATH')
    volume: FloatProperty(name="音量", min=0, max=1, default=1)
    pitch: FloatProperty(name="音高", min=.1, max=4, default=1)


class BlockBlendFilesEdit(bpy.types.Operator):
    bl_idname = 'blockblend.effect_file'
    bl_label = "编辑预览资源"
    bl_options = {'UNDO'}
    kind: StringProperty(options={'SKIP_SAVE'})
    index: IntProperty(default=-1, options={'SKIP_SAVE'})
    alias: StringProperty(options={'SKIP_SAVE'})

    def execute(self, context):
        from .controller_nodes import _tree
        tree = _tree(context)
        arm = tree.rig if tree else _mcblend_arm(context.scene)
        if not arm:
            return {'CANCELLED'}
        files = arm.blockblend_effect_files
        if 0 <= self.index < len(files):
            files.remove(self.index)
        elif self.kind in ('sound', 'particle'):
            item = files.add()
            item.kind, item.alias = self.kind, self.alias
        else:
            return {'CANCELLED'}
        return {'FINISHED'}


class BlockBlendReadEntity(bpy.types.Operator):
    bl_idname = 'blockblend.read_entity'
    bl_label = "关联客户端实体"
    bl_description = "读取所选资源包的动画别名、初始化与逐帧脚本、声音和粒子，匹配未绑定的槽位"
    bl_options = {'UNDO'}
    filepath: StringProperty(subtype='FILE_PATH')
    filter_glob: StringProperty(default="*.json", options={'HIDDEN'})

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        from .controller_nodes import _tree, trees, bind_missing
        tree = _tree(context)
        arm = tree.rig if tree else _mcblend_arm(context.scene)
        if not arm:
            return {'CANCELLED'}
        try:
            files, aliases, scripts = preview_assets.from_entity(Path(bpy.path.abspath(self.filepath)))
            preview_assets.install(arm, files)
            arm['blockblend_entity_scripts'] = json.dumps(scripts, ensure_ascii=False)
            arm['blockblend_entity_aliases'] = json.dumps(aliases, ensure_ascii=False)
            missing = sum(bind_missing(group, aliases)[1] for group in trees(arm))
            if context.scene.blockblend_molang_preview:
                molang_preview.refresh(context.scene, arm)
                molang_preview.apply(context.scene, arm)
            absent = sum(not a.get('path') for a in files)
            self.report({'WARNING'} if absent or missing else {'INFO'},
                        f'已关联 {len(files)-absent} 项资源，缺文件 {absent} 项，待绑定动作或子图 {missing} 项')
        except (OSError, ValueError, AttributeError, RuntimeError, TypeError, KeyError) as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        return {'FINISHED'}


def _changed(self, context):
    scene = getattr(context, 'scene', None)
    from . import watcher
    if not _building and self.kind == 'slider':
        value = self.number()
        if abs(value - self.amount) > 1e-6:
            self['amount'] = value
    if not scene or _building or watcher._suspend_depth or not scene.blockblend_molang_preview:
        return
    arm = self.id_data
    if arm.name == molang_preview._arm_name:
        molang_preview.apply(scene, arm)


def _spring_changed(arm, context):
    scene = getattr(context, 'scene', None)
    if scene and scene.blockblend_molang_preview and arm.name == molang_preview._arm_name:
        molang_preview.refresh(scene, arm)
        molang_preview.apply(scene, arm)


class BlockBlendInput(bpy.types.PropertyGroup):
    label: StringProperty()
    variable: StringProperty()
    kind: StringProperty()
    duration: FloatProperty(default=.1)
    low: FloatProperty(default=0)
    high: FloatProperty(default=1)
    step: FloatProperty(default=0)
    amount: FloatProperty(name="值", update=_changed)
    checked: BoolProperty(name="开关", update=_changed)

    def number(self):
        if self.kind == 'toggle':
            return int(self.checked)
        if self.kind == 'impulse':
            return int(_pulses.get(self.as_pointer(), 0) > time.monotonic())
        value = self.amount
        if self.step > 0:
            value = round(value/self.step)*self.step
        return min(self.high, max(self.low, value)) if self.high > self.low else value


_building = False
_pulses = {}
_BUTTON = re.compile(r"""^(slider|toggle|impulse)\(\s*['"]?([^,'")]+)['"]?\s*(.*?)\)\s*;?$""", re.I)


def sync_inputs(scene, arm):
    global _building
    if not hasattr(arm, 'blockblend_inputs'):
        return
    defs = molang_preview._definitions(scene, arm)
    buttons = {}
    for name, raw in defs.items():
        match = _BUTTON.match(raw)
        if match:
            buttons[name] = match
    items = arm.blockblend_inputs
    if not items and not buttons:
        return
    original = json.loads(arm.get('blockblend_placeholder_buttons', '[]'))
    previous = {x.get('id'): x.get('value', 0) for x in original if isinstance(x, dict)}
    previous.update({x.label: x.number() for x in items})
    _building = True
    try:
        for i in reversed(range(len(items))):
            if items[i].variable not in buttons:
                items.remove(i)
        for name, match in buttons.items():
            kind, label, rest = match.groups()
            existing = next((x for x in items if x.variable == name), None)
            obj = existing or items.add()
            obj.kind, obj.label, obj.variable = kind.lower(), label, name
            args = [x.strip() for x in rest.split(',')[1:]]

            def arg(i, default):
                try:
                    return float(args[i])
                except (IndexError, ValueError):
                    return default
            if obj.kind == 'impulse':
                obj.duration = max(.01, min(1, arg(0, .1)))
            else:
                obj.step, obj.low, obj.high = arg(0, 0), arg(1, 0), arg(2, 0)
                if not existing:
                    obj.amount = float(previous.get(label, 0) or 0)
                    obj.checked = bool(obj.amount)
    finally:
        _building = False


def button_data(arm):
    items = []
    for obj in getattr(arm, 'blockblend_inputs', []):
        item = dict(variable=obj.variable, id=obj.label, type=obj.kind, value=obj.number())
        if obj.kind == 'slider':
            if obj.step:
                item['step'] = obj.step
            if obj.high > obj.low:
                item.update(min=obj.low, max=obj.high)
        if obj.kind == 'impulse':
            item.update(duration=obj.duration, value=0)
        items.append(item)
    return items


class BlockBlendPulse(bpy.types.Operator):
    bl_idname = 'blockblend.pulse'
    bl_label = "触发一次"
    index: IntProperty(options={'SKIP_SAVE'})

    def execute(self, context):
        arm = _mcblend_arm(context.scene)
        if not arm or not 0 <= self.index < len(arm.blockblend_inputs):
            return {'CANCELLED'}
        obj = arm.blockblend_inputs[self.index]
        key = obj.as_pointer()
        _pulses[key] = time.monotonic()+obj.duration
        _changed(obj, context)

        def release():
            try:
                if time.monotonic() >= _pulses.get(key, 0):
                    _pulses.pop(key, None)
                    _changed(obj, bpy.context)
            except (ReferenceError, AttributeError):
                pass
        bpy.app.timers.register(release, first_interval=obj.duration)
        return {'FINISHED'}


class BlockBlendMakeInputs(bpy.types.Operator):
    bl_idname = 'blockblend.make_inputs'
    bl_label = "从当前动作生成测试控件"
    bl_description = "扫描未赋值的 q.* 与 v.*，追加开关或数值控件到预览变量，不改原关键帧"
    bl_options = {'UNDO'}

    def execute(self, context):
        arm = _mcblend_arm(context.scene)
        scene = context.scene
        entry, action = animlib.current(arm)
        if not action:
            return {'CANCELLED'}
        text = molang_preview.variable_text(scene, arm)
        controls = molang_preview.input_controls(
            animlib.kf_sidecar(action) or {}, [(entry or {}).get(k, '') for k in animlib.ANIM_FIELDS])
        defined = molang_preview._definitions(scene, arm)
        for name, control in controls.items():
            if name not in defined:
                text += f"\n{name} = {control}"
        molang_preview.set_variables(scene, text.strip(), arm)
        sync_inputs(scene, arm)
        if scene.blockblend_molang_preview:
            molang_preview.refresh(scene, arm)
            molang_preview.apply(scene, arm)
        return {'FINISHED'}


def draw_inputs(layout, arm):
    toggles = [item for item in arm.blockblend_inputs if item.kind == 'toggle']
    if toggles:
        grid = layout.grid_flow(columns=2 if len(toggles) > 3 else 1, even_columns=True, align=True)
        for item in toggles:
            grid.prop(item, 'checked', text=item.label)
    for i, item in enumerate(arm.blockblend_inputs):
        if item.kind == 'impulse':
            layout.operator('blockblend.pulse', text=item.label, icon='PLAY').index = i
        elif item.kind == 'slider':
            layout.prop(item, 'amount', text=item.label)


def draw_assets(layout, arm):
    layout.operator('blockblend.read_entity', icon='LINKED')
    row = layout.row(align=True)
    row.prop(arm, 'blockblend_particle_enabled', toggle=True)
    row.prop(arm, 'blockblend_sound_enabled', toggle=True)
    if arm.blockblend_sound_enabled:
        layout.prop(arm, 'blockblend_sound_volume', slider=True)
    row = layout.row(align=True)
    row.operator('blockblend.effect_file', text="粒子", icon='ADD').kind = 'particle'
    row.operator('blockblend.effect_file', text="声音", icon='ADD').kind = 'sound'
    existing = set()
    for i, item in enumerate(arm.blockblend_effect_files):
        box = layout.box()
        key = item.kind, item.alias
        row = box.row(align=True)
        row.alert = not item.alias or key in existing
        existing.add(key)
        row.prop(item, 'alias', text='', placeholder="事件别名",
                 icon='PARTICLES' if item.kind == 'particle' else 'SOUND')
        row.operator('blockblend.effect_file', text='', icon='X').index = i
        row = box.row(align=True)
        row.alert = not item.path or not Path(bpy.path.abspath(item.path)).is_file()
        row.prop(item, 'path', text='', placeholder="选择粒子 JSON" if item.kind == 'particle' else "选择音频文件")
        if item.kind == 'particle':
            box.prop(item, 'texture', text='贴图', placeholder="自动查找 PNG")
        else:
            row = box.row(align=True)
            row.prop(item, 'volume')
            row.prop(item, 'pitch')
        box.prop(item, 'identifier', text='', placeholder='资源标识符（可选）')
    if existing:
        layout.prop(arm, 'blockblend_write_effect_paths')
        if arm.blockblend_write_effect_paths:
            layout.prop(arm, 'blockblend_relative_effect_paths')


def draw_controls(layout, context, arm):
    row = layout.row(align=True)
    row.operator('blockblend.controller_play', text='预览动作', icon='PLAY').action_only = True
    row.prop(context.scene, 'blockblend_molang_preview', text='跟随时间轴', toggle=True)
    molang_preview.draw_variables(layout, context.scene, arm, "测试变量")
    row = layout.row(align=True)
    row.operator('blockblend.make_inputs', text="从动作生成控件", icon='SETTINGS')
    row.operator('blockblend.molang_refresh', text='更新', icon='FILE_REFRESH')
    if arm.blockblend_inputs:
        draw_inputs(layout.box(), arm)
    layout.prop(arm, 'blockblend_ysm_spring')
    if arm.name != molang_preview._arm_name:
        return
    if molang_preview.status():
        layout.label(text=molang_preview.status()[:95], icon='INFO')
    for item in dict.fromkeys(s.split('(')[0] for s in molang_preview.missing_inputs()):
        layout.label(text='未提供 ' + item, icon='INFO')


class BLOCKBLEND_PT_molang_controls(bpy.types.Panel):
    """Small live panel independent of the long modelling and export sections."""
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'Molang'
    bl_label = "Molang 测试"

    @classmethod
    def poll(cls, context):
        arm = _panel_arm(context)
        return arm is not None and animlib.current_action(arm) is not None

    def draw(self, context):
        arm = _mcblend_arm(context.scene)
        self.layout.label(text=animlib.current_action(arm).name, icon='ACTION')
        draw_controls(self.layout, context, arm)


class BLOCKBLEND_PT_preview(bpy.types.Panel):
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'BlockBlend'
    bl_parent_id = 'VIEW3D_PT_blockblend'
    bl_label = "Molang 与效果预览"

    @classmethod
    def poll(cls, context):
        return _panel_arm(context) is not None

    def draw(self, context):
        layout = self.layout
        arm = _mcblend_arm(context.scene)
        if animlib.current_action(arm):
            draw_controls(layout, context, arm)
        layout.separator()
        draw_assets(layout, arm)


_CLASSES = (BlockBlendEffectFile, BlockBlendFilesEdit, BlockBlendReadEntity, BlockBlendInput,
            BlockBlendPulse, BlockBlendMakeInputs, BLOCKBLEND_PT_molang_controls, BLOCKBLEND_PT_preview)
_PROPS = ('blockblend_effect_files', 'blockblend_sound_volume', 'blockblend_particle_enabled',
          'blockblend_ysm_spring', 'blockblend_relative_effect_paths',
          'blockblend_sound_enabled', 'blockblend_write_effect_paths', 'blockblend_inputs')


def register():
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    obj = bpy.types.Object
    obj.blockblend_effect_files = CollectionProperty(type=BlockBlendEffectFile)
    obj.blockblend_inputs = CollectionProperty(type=BlockBlendInput)
    obj.blockblend_ysm_spring = BoolProperty(
        name="YSM 二阶弹簧近似（实验）", default=False, update=_spring_changed,
        description="近似 ysm.second_order 的惯性和阻尼。与原版 Blockbench 对照请关闭")
    obj.blockblend_sound_volume = FloatProperty(name="预览音量", min=0, max=1, default=.6)
    obj.blockblend_particle_enabled = BoolProperty(name="粒子", default=True)
    obj.blockblend_sound_enabled = BoolProperty(name="声音", default=True)
    obj.blockblend_write_effect_paths = BoolProperty(
        name="工程导出包含效果文件路径", default=False,
        description="将已绑定的粒子与声音路径写入 .bbmodel。未启用相对路径时会包含本机绝对路径")
    obj.blockblend_relative_effect_paths = BoolProperty(
        name="仅写入工程目录内的相对路径", default=False,
        description="适合把 .bbmodel 与资源放在同一文件夹中分发。不会自动复制资源，目录外的文件只留别名")


def unregister():
    _pulses.clear()
    for prop in _PROPS:
        delattr(bpy.types.Object, prop)
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)
