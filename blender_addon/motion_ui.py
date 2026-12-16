"""Rig-scoped Bedrock animation management in native Object Properties."""
from collections import defaultdict
from hashlib import sha1
from os.path import commonprefix
from pathlib import Path

import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, StringProperty

from . import animlib, coord, model_uv, motion_files, motion_time, props
from .ui import _mcblend_arm, _sync_now_guarded

# Blender keeps references to the strings used by a dynamic enum.
_choices = []
_files = {}


def _available(self, context):
    return _choices


class BlockBlendMotionBrowse(bpy.types.Operator):
    bl_idname = 'blockblend.motion_browse'
    bl_label = '查找资源包中的动画'
    bl_description = '搜索当前资源包 animations 目录，选择一条加载或切到已编辑的动作'
    bl_options = {'UNDO'}
    bl_property = 'clip'
    clip: EnumProperty(items=_available, options={'SKIP_SAVE'})

    def invoke(self, context, event):
        arm = _mcblend_arm(context.scene)
        _choices.clear()
        _files.clear()
        loaded = set(motion_files.sources(arm).values())
        try:
            for path, name in motion_files.available(context.scene, arm):
                key = str(len(_choices))
                label = f"{name}   ·   {path}" + ("   ✓" if (path, name) in loaded else "")
                _choices.append((key, label, "切换到此动作" if (path, name) in loaded else "加载到当前骨架"))
                _files[key] = arm.name, path, name
        except (OSError, ValueError, KeyError) as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        if not _choices:
            self.report({'INFO'}, "资源包的 animations 目录里没有找到动作")
            return {'CANCELLED'}
        context.window_manager.invoke_search_popup(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        arm = _mcblend_arm(context.scene)
        target = _files.get(self.clip)
        if not target or not arm or arm.name != target[0]:
            return {'CANCELLED'}
        try:
            uid = motion_files.load(context, arm, *target[1:])
            return bpy.ops.blockblend.anim_use(anim_id=uid)
        except (OSError, ValueError, TypeError, AttributeError, KeyError, RuntimeError) as exc:
            self.report({'ERROR'}, f"无法打开动画：{exc}")
            return {'CANCELLED'}


def _owner(context):
    if getattr(context.area, 'type', '') == 'PROPERTIES' and context.space_data.context == 'OBJECT':
        arm = model_uv.armature(context.object)
        if arm and (arm.get('blockblend_bb_bones') is not None or
                    (context.object == arm and arm.data.bones)):
            return arm


def editing(context):
    arm = _owner(context)
    return bool(arm and arm == context.active_object and arm == _mcblend_arm(context.scene))


def show_library(context, arm, *, fit):
    """Leave pinned Properties and the Action Editor's N region alone."""
    if bpy.app.background:
        return
    window = context.window
    area = next((a for a in window.screen.areas if a.type == 'PROPERTIES'
                 and not a.spaces.active.use_pin_id), None)
    retries = 0

    def show():
        nonlocal retries
        try:
            from .workspace_ui import focus_view
            with bpy.context.temp_override(window=window):
                if bpy.context.active_object != arm:
                    return
                if fit and arm.get('blockblend_workspace_source'):
                    focus_view(bpy.context, arm, frame=True)
                if area and area.type == 'PROPERTIES' and not area.spaces.active.use_pin_id:
                    # Object becomes a valid tab only after the first UI redraw
                    # when an empty scene and the rig were created in one pass.
                    area.spaces.active.context = 'OBJECT'
                    area.tag_redraw()
        except TypeError:
            retries += 1
            if retries < 5:
                return .1
        except (RuntimeError, ReferenceError):
            return

    bpy.app.timers.register(show, first_interval=.2)


def _target(context, uid=''):
    arm = _mcblend_arm(context.scene)
    if not arm:
        return None, None, None
    if not uid:
        entry, action = animlib.current(arm)
    else:
        entry = animlib.entry_for_id(arm, uid)
        action = animlib.entry_action(bpy.data, entry) if entry else None
    return arm, entry, action


def _activate(context, uid):
    if animlib.active_id(_mcblend_arm(context.scene)) != uid:
        if bpy.ops.blockblend.anim_use(anim_id=uid) != {'FINISHED'}:
            return False
    return True


class BlockBlendMotionFocus(bpy.types.Operator):
    bl_idname = 'blockblend.motion_focus'
    bl_label = "切换到所属骨架"
    bl_options = {'UNDO'}

    def execute(self, context):
        arm = _owner(context)
        if not arm or context.mode != 'OBJECT' or arm.name not in context.view_layer.objects:
            self.report({'ERROR'}, "请在物体模式下选择当前视图层中的模型")
            return {'CANCELLED'}
        if context.scene.blockblend_enabled and _mcblend_arm(context.scene) != arm:
            self.report({'ERROR'}, "切换模型前请先停止在线同步")
            return {'CANCELLED'}
        if arm.get('blockblend_bb_bones') is None:
            from . import native_export
            try:
                native_export.bind_rig(context.scene, arm)
            except ValueError as exc:
                self.report({'ERROR'}, str(exc))
                return {'CANCELLED'}
        animlib.remember_timeline(context.scene, context.scene.blockblend_active_armature)
        context.scene.blockblend_active_armature = arm
        for obj in context.selected_objects:
            obj.select_set(False)
        arm.hide_set(False)
        arm.select_set(True)
        context.view_layer.objects.active = arm
        animlib.show_timeline(context.scene, arm)
        return {'FINISHED'}


class BlockBlendMotionPose(bpy.types.Operator):
    bl_idname = 'blockblend.motion_pose'
    bl_label = "切换姿态模式"
    bl_description = "进入姿态模式，选中骨骼后按 I 插入关键帧。再次点击回到物体模式"
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.mode in {'OBJECT', 'POSE'} and context.active_object == _mcblend_arm(context.scene)

    def execute(self, context):
        arm = _mcblend_arm(context.scene)
        mode = 'OBJECT' if context.mode == 'POSE' else 'POSE'
        result = bpy.ops.object.mode_set(mode=mode)
        if result == {'FINISHED'} and mode == 'POSE':
            arm.data.pose_position = 'POSE'
        return result


_playbacks = {}


def _preview_range(scene, start, end):
    scene.use_preview_range = True
    scene.frame_preview_start = min(scene.frame_preview_end, start)
    scene.frame_preview_end = end
    scene.frame_preview_start = start


@bpy.app.handlers.persistent
def _finish_preview(scene, *_):
    previous = _playbacks.pop(scene, None)
    if previous is None:
        return
    enabled, first, last, temporary = previous
    # Keep any range explicitly edited by the animator during playback.
    if temporary and scene.use_preview_range and temporary == (
            scene.frame_preview_start, scene.frame_preview_end):
        _preview_range(scene, first, last)
        scene.use_preview_range = enabled


@bpy.app.handlers.persistent
def _clear_previews(*_):
    for scene in list(_playbacks):
        _finish_preview(scene)


def _start_preview(context, arm, action, mode, end):
    scene, window, screen = context.scene, context.window, context.screen
    _finish_preview(scene)
    first = scene.frame_start
    # A cycle from 1 to 25 contains 24 intervals. The closing boundary
    # belongs to the next cycle and must not be displayed a second time.
    if mode == 'loop':
        end -= 1
    temporary = (first, end) if scene.use_preview_range or end != scene.frame_end else None
    previous = (scene.use_preview_range, scene.frame_preview_start, scene.frame_preview_end, temporary)
    _playbacks[scene] = previous
    try:
        if temporary:
            _preview_range(scene, *temporary)
        result = bpy.ops.screen.animation_play(sync=True)
    except Exception:
        _finish_preview(scene)
        raise
    if result != {'FINISHED'}:
        _finish_preview(scene)
        return result
    last = first

    def check():
        nonlocal last
        try:
            if _playbacks.get(scene) is not previous:
                return
            if (window.screen != screen or not screen.is_animation_playing or window.scene != scene
                    or animlib.current_action(arm) != action):
                _finish_preview(scene)
                return
            frame = scene.frame_current
            if mode != 'loop' and (frame >= end or frame < last):
                with bpy.context.temp_override(window=window):
                    bpy.ops.screen.animation_cancel(restore_frame=False)
                    _finish_preview(scene)
                    scene.frame_set(end if mode == 'hold' else first)
                return
            last = frame
            return .05 if mode == 'loop' else .01
        except (RuntimeError, ReferenceError):
            return

    bpy.app.timers.register(check, first_interval=.01)
    return result


class BlockBlendMotionPlay(bpy.types.Operator):
    bl_idname = 'blockblend.motion_play'
    bl_label = "播放或暂停动作"
    bl_description = "在原生时间轴上预览此动作，再点一次可暂停"
    anim_id: StringProperty(options={'SKIP_SAVE'})

    def execute(self, context):
        arm, entry, action = _target(context, self.anim_id)
        if not action:
            return {'CANCELLED'}
        if context.screen.is_animation_playing:
            bpy.ops.screen.animation_cancel(restore_frame=False)
            _finish_preview(context.scene)
            if action == animlib.current_action(arm):
                return {'FINISHED'}
        if context.mode not in {'POSE', 'OBJECT'} or context.mode == 'POSE' and context.active_object != arm:
            self.report({'ERROR'}, "请先退出其他模型的编辑模式")
            return {'CANCELLED'}
        if not _activate(context, entry['id']):
            return {'CANCELLED'}
        if arm.data.pose_position == 'REST':
            if context.mode == 'OBJECT':
                context.view_layer.objects.active = arm
                arm.select_set(True)
                bpy.ops.object.mode_set(mode='POSE')
            arm.data.pose_position = 'POSE'
        scene = context.scene
        scene.frame_set(scene.frame_start)
        end = scene.frame_end
        if end <= scene.frame_start:
            if not animlib.kf_sidecar(action).get('expr'):
                self.report({'INFO'}, "静态动作，已显示第一帧")
                return {'FINISHED'}
            # Some entity clips have only time-dependent Molang expressions,
            # with no duration in the source. Preview without authoring one.
            end = min(1048574, scene.frame_start + round(10 * coord.effective_fps(scene)))
        return _start_preview(context, arm, action, entry['loop'], end)


class BlockBlendMotionSaveAll(bpy.types.Operator):
    bl_idname = 'blockblend.motion_save_all'
    bl_label = "保存全部已关联动画"
    bl_description = "保存当前骨架所有已关联的动画文件，跳过未指定文件的新动作。模型和贴图保持不变"

    @classmethod
    def poll(cls, context):
        arm = _mcblend_arm(context.scene)
        return bool(arm and motion_files.sources(arm) and not context.scene.blockblend_enabled)

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=410)

    def draw(self, context):
        arm = _mcblend_arm(context.scene)
        sources = motion_files.sources(arm)
        paths = sorted(set(path for path, name in sources.values()))
        self.layout.label(text=f"{arm.name} · {len(sources)} 条动作 · {len(paths)} 个文件", icon='ACTION')
        for path in paths[:6]:
            self.layout.label(text=path, icon='FILE')
        if len(paths) > 6:
            self.layout.label(text=f"还有 {len(paths)-6} 个文件")
        count = sum(e['id'] not in sources for e in animlib.entries(arm))
        if count:
            self.layout.label(text=f"跳过 {count} 条未关联的动作，请在对应行单独保存", icon='INFO')

    def execute(self, context):
        try:
            count = motion_files.save_all(context, _mcblend_arm(context.scene))
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as exc:
            self.report({'ERROR'}, f"保存失败：{exc}")
            return {'CANCELLED'}
        self.report({'INFO'}, f"写入 {count} 个动画文件" if count else "已关联的动画没有改动")
        return {'FINISHED'}


class BlockBlendMotionSave(bpy.types.Operator):
    bl_idname = 'blockblend.motion_save'
    bl_label = "保存动画"
    bl_description = "写回原动画文件，保留其他动作。未关联的动作先选择保存位置"
    anim_id: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
    whole_file: BoolProperty(options={'HIDDEN', 'SKIP_SAVE'})
    filepath: StringProperty(subtype='FILE_PATH', options={'SKIP_SAVE'})
    filter_glob: StringProperty(default='*.json', options={'HIDDEN'})

    @classmethod
    def poll(cls, context):
        return not context.scene.blockblend_enabled

    @classmethod
    def description(cls, context, properties):
        arm, entry, action = _target(context, properties.anim_id)
        if not entry:
            return "请先选中一条动作"
        path, name = motion_files.sources(arm).get(entry['id'], ('', ''))
        if properties.whole_file:
            return f"保存此文件在当前骨架上加载的所有动作\n{path}"
        if path:
            state = motion_files.status(context.scene, arm, entry, action)[0] if action else ''
            return f"{state} · 只保存 {name}\n{path}"
        return "选择动画文件，新增这条动作并记住保存位置"

    def invoke(self, context, event):
        arm, entry, action = _target(context, self.anim_id)
        if not action:
            return {'CANCELLED'}
        self.anim_id = entry['id']
        if self.anim_id in motion_files.sources(arm):
            return self.execute(context)
        try:
            self.filepath = str(motion_files.suggested_path(context.scene, arm, action))
        except (OSError, ValueError, KeyError) as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        arm, entry, action = _target(context, self.anim_id)
        if not action:
            self.report({'ERROR'}, "动作或模型已切换，请重新选择")
            return {'CANCELLED'}
        try:
            name, count, changed = motion_files.save(context, arm, action,
                filepath=self.filepath, whole_file=self.whole_file)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as exc:
            self.report({'ERROR'}, f"保存失败：{exc}")
            return {'CANCELLED'}
        self.report({'INFO'}, f"已保存 {count} 条动作 · {name}" if changed else f"没有更改 · {name}")
        return {'FINISHED'}


_MODES = [('once', '播放一次', ''), ('hold', '停在最后一帧', ''), ('loop', '循环播放', '')]


class BlockBlendMotionProperties(bpy.types.Operator):
    bl_idname = 'blockblend.motion_properties'
    bl_label = "动画属性"
    bl_description = "编辑动作名称、分组和循环模式，查看原动画文件及写回标识"
    bl_options = {'UNDO'}
    anim_id: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
    name: StringProperty(name="名称", options={'SKIP_SAVE'})
    group: StringProperty(name="导出分组", options={'SKIP_SAVE'})
    loop: EnumProperty(name="循环模式", items=_MODES)

    def invoke(self, context, event):
        arm, entry, action = _target(context, self.anim_id)
        if not action:
            return {'CANCELLED'}
        self.anim_id = entry['id']
        self.name, self.group = action.name, action.blockblend_export_group
        self.loop = entry['loop']
        return context.window_manager.invoke_props_dialog(self, width=400)

    def draw(self, context):
        layout = self.layout
        arm, entry, action = _target(context, self.anim_id)
        if not action:
            return
        layout.prop(self, 'name')
        layout.prop(self, 'group')
        layout.prop(self, 'loop', expand=True)
        source = motion_files.sources(arm).get(self.anim_id)
        if source:
            path, name = source
            layout.separator()
            layout.label(text=path, icon='FILE')
            layout.label(text=f"写回标识  {name}", icon='LINKED')

    def execute(self, context):
        arm, entry, action = _target(context, self.anim_id)
        if not action:
            return {'CANCELLED'}
        name, group = self.name.strip(), self.group.strip() or 'default'
        if not name or group in ('.', '..') or any(c in group for c in '/\\:*?"<>|'):
            self.report({'ERROR'}, "请填写动作名称和有效的导出分组")
            return {'CANCELLED'}
        if action.name != name:
            animlib.set_entry_name(bpy.data, arm, entry['id'], name)
        action.blockblend_export_group = group
        animlib.set_entry_loop(arm, entry['id'], self.loop, bpy.data)
        props.request_sync(context.scene, animation=True)
        return {'FINISHED'}


class BlockBlendMotionLoop(bpy.types.Operator):
    bl_idname = 'blockblend.motion_loop'
    bl_label = "设置循环模式"
    bl_options = {'UNDO'}
    anim_id: StringProperty(options={'SKIP_SAVE'})
    mode: EnumProperty(items=_MODES)

    def execute(self, context):
        arm, entry, action = _target(context, self.anim_id)
        if not action:
            return {'CANCELLED'}
        animlib.set_entry_loop(arm, entry['id'], self.mode, bpy.data)
        props.request_sync(context.scene, animation=True)
        return {'FINISHED'}


class BlockBlendMotionSpeed(bpy.types.Operator):
    bl_idname = 'blockblend.motion_speed'
    bl_label = "更改动画速度"
    bl_description = "从开始帧缩放整条动作，包含基岩版事件。只改部分关键帧可在动作编辑器内按 S"
    bl_options = {'REGISTER', 'UNDO'}
    anim_id: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
    factor: FloatProperty(name="速度倍数", min=.01, max=100, soft_min=.1, soft_max=4,
                          default=1, precision=3, options={'SKIP_SAVE'})

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        arm, entry, action = _target(context, self.anim_id)
        if action:
            start, end = motion_time.frame_range(context.scene, arm, entry, action)
            self.layout.label(text=action.name, icon='ACTION')
            self.layout.prop(self, 'factor')
            self.layout.label(text=f"开始 {start:g}    结束 {end:g} → {start + (end-start)/self.factor:g}", icon='TIME')

    def execute(self, context):
        arm, entry, action = _target(context, self.anim_id)
        if not action:
            return {'CANCELLED'}
        try:
            motion_time.retime(context, arm, entry, action, self.factor)
        except (ValueError, RuntimeError) as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        props.request_sync(context.scene, animation=True)
        return {'FINISHED'}


class BlockBlendMotionClipboard(bpy.types.Operator):
    bl_idname = 'blockblend.motion_clipboard'
    bl_label = "复制或粘贴动作"
    bl_options = {'UNDO'}
    anim_id: StringProperty(options={'SKIP_SAVE'})
    paste: BoolProperty(options={'SKIP_SAVE'})

    def execute(self, context):
        wm = context.window_manager
        if self.paste:
            if not wm.blockblend_clip_id:
                return {'CANCELLED'}
            return bpy.ops.blockblend.anim_dup(source_rig=wm.blockblend_clip_rig, anim_id=wm.blockblend_clip_id)
        arm, entry, action = _target(context, self.anim_id)
        if not action:
            return {'CANCELLED'}
        wm.blockblend_clip_rig, wm.blockblend_clip_id = arm.name, entry['id']
        self.report({'INFO'}, f"已复制动作 {action.name}")
        return {'FINISHED'}


class BlockBlendMotionRemove(bpy.types.Operator):
    bl_idname = 'blockblend.motion_remove'
    bl_label = "从模型移除动作"
    bl_description = "卸载保留 Blender 动作数据，删除会移除未被其他对象使用的动作。保留磁盘源文件"
    bl_options = {'UNDO'}
    anim_id: StringProperty(options={'SKIP_SAVE'})
    delete: BoolProperty(options={'SKIP_SAVE'})

    def invoke(self, context, event):
        if self.delete:
            return context.window_manager.invoke_props_dialog(self, width=350)
        return self.execute(context)

    def draw(self, context):
        arm, entry, action = _target(context, self.anim_id)
        if action:
            self.layout.label(text=f"删除 {action.name}？", icon='TRASH')
            self.layout.label(text="仅从模型移除，磁盘文件保留。")
            if context.scene.blockblend_enabled:
                self.layout.label(text="在线同步也会从 Blockbench 中移除该动作。", icon='ERROR')

    def execute(self, context):
        arm, entry, action = _target(context, self.anim_id)
        if not action:
            return {'CANCELLED'}
        if not self.delete and context.scene.blockblend_enabled:
            self.report({'ERROR'}, "卸载前请先停止在线同步")
            return {'CANCELLED'}
        active = action == animlib.current_action(arm)
        if active:
            if context.screen and context.screen.is_animation_playing:
                bpy.ops.screen.animation_cancel(restore_frame=False)
            other = next((e for e, a in animlib.action_entries(bpy.data, arm) if a and a != action), None)
            if other:
                animlib.activate(context.scene, arm, other['id'])
            else:
                arm.animation_data.action = None
                animlib.release_pose_channels(arm, action, None)
        uid = entry['id']
        animlib.remove_entry(bpy.data, arm, uid, delete_action=False)
        motion_files.forget(arm, uid)
        if self.delete and action.users <= int(action.use_fake_user):
            bpy.data.actions.remove(action)
        else:
            action.use_fake_user = True
        _sync_now_guarded(context)
        return {'FINISHED'}


def _row_id(context):
    action = getattr(context, 'blockblend_clip', None)
    if action:
        return action.get('blockblend_id', '')
    return getattr(getattr(context, 'button_operator', None), 'anim_id', '')


class BLOCKBLEND_MT_motion_loop(bpy.types.Menu):
    bl_label = "循环模式"

    def draw(self, context):
        arm, entry, action = _target(context, _row_id(context))
        if entry:
            for mode, text, _ in _MODES:
                icon = 'RADIOBUT_ON' if mode == entry['loop'] else 'RADIOBUT_OFF'
                op = self.layout.operator('blockblend.motion_loop', text=text, icon=icon)
                op.mode, op.anim_id = mode, entry['id']


def _menu(layout, context, uid):
    arm, entry, action = _target(context, uid)
    if not action:
        return
    uid = entry['id']
    layout.context_pointer_set('blockblend_clip', action)
    layout.operator_context = 'INVOKE_DEFAULT'
    layout.operator('blockblend.motion_clipboard', text='复制', icon='COPYDOWN').anim_id = uid
    row = layout.row()
    row.enabled = bool(context.window_manager.blockblend_clip_id)
    row.operator('blockblend.motion_clipboard', text='粘贴', icon='PASTEDOWN').paste = True
    layout.operator('blockblend.anim_dup', text='创建副本', icon='DUPLICATE').anim_id = uid
    layout.separator()
    layout.menu('BLOCKBLEND_MT_motion_loop', icon='FILE_REFRESH')
    layout.operator('blockblend.motion_speed', text='更改动画速度…', icon='TIME').anim_id = uid
    layout.separator()
    layout.operator('blockblend.motion_save', text='保存', icon='FILE_TICK').anim_id = uid
    layout.operator('blockblend.anim_rename', text='重命名…', icon='GREASEPENCIL').anim_id = uid
    layout.operator('blockblend.motion_remove', text='卸载', icon='REMOVE').anim_id = uid
    delete = layout.operator('blockblend.motion_remove', text='删除…', icon='TRASH')
    delete.anim_id, delete.delete = uid, True
    layout.separator()
    layout.operator('blockblend.motion_properties', text='属性…', icon='PREFERENCES').anim_id = uid


class BLOCKBLEND_MT_motion(bpy.types.Menu):
    bl_label = "动画"

    def draw(self, context):
        _menu(self.layout, context, _row_id(context))


def _button_menu(self, context):
    if _owner(context) and context.region.type == 'WINDOW':
        uid = _row_id(context)
        if uid:
            _menu(self.layout, context, uid)
            self.layout.separator()


def _row_names(rows, sources):
    """Keep the distinguishing part visible in a narrow Properties region."""
    files = defaultdict(dict)
    for entry, action in rows:
        uid = entry['id']
        path = sources.get(uid, ('', ''))[0]
        files[path][uid] = action.name.removeprefix('animation.')
    labels = {}
    for names in files.values():
        # Compute before filtering so a search never changes a row's label.
        prefix = commonprefix(list(names.values())).rpartition('.')[0] if len(names) > 1 else ''
        for uid, name in names.items():
            labels[uid] = name.removeprefix(prefix + '.') if prefix else name
    return labels


class BLOCKBLEND_PT_motion_library(bpy.types.Panel):
    bl_label = "BlockBlend · 动画"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = 'object'
    bl_idname = 'BLOCKBLEND_PT_motion_library'

    @classmethod
    def poll(cls, context):
        return _owner(context) is not None

    def draw_header(self, context):
        self.layout.label(text='', icon='ACTION')

    def draw_header_preset(self, context):
        self.layout.label(text=str(len(animlib.entries(_owner(context)))))

    def draw(self, context):
        layout = self.layout
        arm = _owner(context)
        if not editing(context):
            label = (f"编辑 {arm.name} 的动作" if arm.get('blockblend_bb_bones') is not None
                     else "启用基岩版动画")
            layout.operator('blockblend.motion_focus', text=label, icon='ARMATURE_DATA')
            return
        sources = motion_files.sources(arm)
        current, active = animlib.current(arm)
        rows = [(e, a) for e, a in animlib.action_entries(bpy.data, arm) if a]
        labels = _row_names(rows, sources)
        states = {}
        toolbar = layout.row(align=True)
        toolbar.operator('blockblend.anim_new', text='新建', icon='ADD')
        toolbar.operator('blockblend.import_animation', text='', icon='FILE_FOLDER')
        if motion_files.LINK in arm:
            toolbar.operator('blockblend.motion_browse', text='', icon='ASSET_MANAGER')
        toolbar.operator('blockblend.motion_save_all', text='', icon='FILE_TICK')
        toolbar.separator()
        toolbar.prop(context.window_manager, 'blockblend_motion_filter', text='', icon='VIEWZOOM')
        query = context.window_manager.blockblend_motion_filter.strip().casefold()
        groups = defaultdict(list)
        for entry, action in rows:
            path, name = sources.get(entry['id'], ('', ''))
            if not query or query in f"{action.name} {path} {name} {action.blockblend_export_group}".casefold():
                groups[path].append((entry, action))
        if not groups:
            if query:
                layout.label(text="无匹配动作", icon='INFO')
            else:
                layout.label(text="还没有动作，点击上方新建", icon='INFO')
        for path in sorted(groups, key=str.casefold):
            items = groups[path]
            title = Path(path).name.removesuffix('.animation.json') if path else "未保存"
            if hasattr(layout, 'panel'):
                key = 'blockblend_' + sha1(path.encode()).hexdigest()[:16]
                head, body = layout.panel(key, default_closed=False)
            else:
                head, body = layout.row(), layout.column()
            heading = head.row(align=True)
            heading.label(text=title)
            if path:
                group_save = heading.operator('blockblend.motion_save', text='', icon='FILE_TICK')
                group_save.anim_id, group_save.whole_file = items[0][0]['id'], True
                new = heading.operator('blockblend.anim_new', text='', icon='ADD')
                new.group, new.target_file = items[0][1].blockblend_export_group, path
            if body is None:
                continue
            column = body.column(align=True)
            for entry, action in items:
                uid = entry['id']
                row = column.row(align=True)
                row.context_pointer_set('blockblend_clip', action)
                name = labels[uid]
                states[uid] = motion_files.status(context.scene, arm, entry, action)
                state, icon = states[uid]
                if state == '有改动':
                    name = '* ' + name
                playing = active == action and context.screen.is_animation_playing
                row.operator('blockblend.anim_use', text=name, icon='ACTION', depress=active == action).anim_id = uid
                row.operator('blockblend.motion_save', text='', icon=icon).anim_id = uid
                row.operator('blockblend.motion_play', text='', icon='PAUSE' if playing else 'PLAY').anim_id = uid
                row.menu('BLOCKBLEND_MT_motion', text='', icon='DOWNARROW_HLT')
        layout.separator()
        if current and active:
            uid = current['id']
            state, icon = states.get(uid) or motion_files.status(context.scene, arm, current, active)
            status = layout.row(align=True)
            status.label(text=state, icon=icon)
            status.operator('blockblend.motion_save', text='保存动作' if uid in sources else '保存到…',
                            icon='FILE_TICK' if uid in sources else 'FILE_NEW').anim_id = uid
            layout.prop(active, 'name', text='名称')
            layout.prop(context.scene, 'blockblend_anim_loop', expand=True)
            frame = layout.row(align=True)
            frame.prop(context.scene, 'frame_start', text='开始')
            frame.prop(context.scene, 'frame_end', text='结束')
            frame.operator('blockblend.motion_properties', text='', icon='PREFERENCES').anim_id = current['id']
        controls = layout.row(align=True)
        controls.operator('blockblend.open_action_editor', text='打开动作编辑器', icon='ACTION')
        controls.operator('blockblend.motion_pose', text='姿态', icon='POSE_HLT', depress=context.mode == 'POSE')


_CLASSES = (BlockBlendMotionBrowse, BlockBlendMotionFocus, BlockBlendMotionPose, BlockBlendMotionPlay, BlockBlendMotionSave,
            BlockBlendMotionSaveAll, BlockBlendMotionProperties, BlockBlendMotionLoop, BlockBlendMotionSpeed,
            BlockBlendMotionClipboard, BlockBlendMotionRemove, BLOCKBLEND_MT_motion_loop,
            BLOCKBLEND_MT_motion, BLOCKBLEND_PT_motion_library)


def register():
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.WindowManager.blockblend_motion_filter = StringProperty(
        name="搜索动画或文件", options={'TEXTEDIT_UPDATE', 'SKIP_SAVE'})
    bpy.types.WindowManager.blockblend_clip_id = StringProperty(options={'SKIP_SAVE'})
    bpy.types.WindowManager.blockblend_clip_rig = StringProperty(options={'SKIP_SAVE'})
    bpy.types.UI_MT_button_context_menu.prepend(_button_menu)
    bpy.app.handlers.animation_playback_post.append(_finish_preview)
    bpy.app.handlers.load_pre.append(_clear_previews)


def unregister():
    if _finish_preview in bpy.app.handlers.animation_playback_post:
        bpy.app.handlers.animation_playback_post.remove(_finish_preview)
    if _clear_previews in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.remove(_clear_previews)
    _clear_previews()
    bpy.types.UI_MT_button_context_menu.remove(_button_menu)
    del bpy.types.WindowManager.blockblend_motion_filter
    del bpy.types.WindowManager.blockblend_clip_id
    del bpy.types.WindowManager.blockblend_clip_rig
    motion_files._index.cache_clear()
    _files.clear()
    _choices.clear()
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)
