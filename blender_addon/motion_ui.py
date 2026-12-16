"""Rig-scoped Bedrock animation management in native Object Properties."""
from collections import defaultdict
from hashlib import sha1
import json
import math
from os.path import commonprefix
from pathlib import Path

import bpy
from bpy.props import BoolProperty, CollectionProperty, EnumProperty, FloatProperty, IntProperty, StringProperty

from . import animlib, coord, model_uv, motion_files, motion_time, props
from .ui import _mcblend_arm, _notify_anim_active, _sync_now_guarded

# Blender keeps references to the strings used by a dynamic enum.
_choices = []
_files = {}
_playbacks = {}
_syncing_rows = False
_last_motion_index = {}
_scheduled_syncs = set()

_COLLAPSED_KEY = 'blockblend_collapsed_files'
_OVERLAY_KEY = 'blockblend_overlay_ids'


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
        arm = _owner(context) or _mcblend_arm(context.scene)
        _choices.clear()
        _files.clear()
        loaded = set(motion_files.sources(arm).values()) if arm else set()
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
        arm = _owner(context) or _mcblend_arm(context.scene)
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
    arm = _owner(context) or _mcblend_arm(context.scene)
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


def _collapsed_files(arm):
    raw = arm.get(_COLLAPSED_KEY, '[]') if arm is not None else '[]'
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
            if isinstance(data, list):
                return set(str(x) for x in data)
        except (TypeError, ValueError):
            pass
    return set()


def _set_collapsed_files(arm, paths):
    clean = sorted(set(str(p) for p in paths))
    if clean:
        arm[_COLLAPSED_KEY] = json.dumps(clean, ensure_ascii=False)
    elif _COLLAPSED_KEY in arm:
        del arm[_COLLAPSED_KEY]


def _overlay_ids(arm):
    raw = arm.get(_OVERLAY_KEY, '[]') if arm is not None else '[]'
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
            if isinstance(data, list):
                return [str(x) for x in data]
        except (TypeError, ValueError):
            pass
    return []


def _set_overlay_ids(arm, ids):
    clean = list(dict.fromkeys(str(x) for x in ids if x))
    if clean:
        arm[_OVERLAY_KEY] = json.dumps(clean, ensure_ascii=False)
    elif _OVERLAY_KEY in arm:
        del arm[_OVERLAY_KEY]


def _sync_overlays(scene, arm):
    from . import molang_preview
    active = animlib.active_id(arm)
    wanted = [uid for uid in _overlay_ids(arm) if uid != active]
    overlays = {}
    kept = []
    for uid in wanted:
        entry = animlib.entry_for_id(arm, uid)
        action = animlib.entry_action(bpy.data, entry) if entry else None
        if action is not None:
            overlays[uid] = action
            kept.append(uid)
    if kept != wanted:
        _set_overlay_ids(arm, kept)
    molang_preview.sync_preview_overlay_tracks(arm, overlays)
    if scene is not None:
        molang_preview.sync_for_arm(scene, arm)
        with molang_preview.pause():
            scene.frame_set(scene.frame_current, subframe=scene.frame_subframe)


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


def _split_prefix(full_name, label):
    if full_name.endswith(label) and len(full_name) > len(label):
        return full_name[:-len(label)].rstrip('.')
    return ''


def sync_motion_rows(arm, *, sync_index=True):
    """Keep arm.blockblend_motion_rows mirrored to animlib entries and file sources."""
    global _syncing_rows
    if arm is None or not hasattr(arm, 'blockblend_motion_rows'):
        return
    sources = motion_files.sources(arm)
    rows = [(e, a) for e, a in animlib.action_entries(bpy.data, arm) if a]
    labels = _row_names(rows, sources)
    groups = defaultdict(list)
    for entry, action in rows:
        path = sources.get(entry['id'], ('', ''))[0]
        groups[path].append((entry, action))
    show_groups = len(groups) >= 2 or any(path for path in groups)
    desired = []
    for path in sorted(groups, key=lambda p: (p == '', p.casefold())):
        if show_groups:
            title = Path(path).name.removesuffix('.animation.json') if path else "未保存"
            desired.append(('GROUP', '', path, title, ''))
        for entry, action in groups[path]:
            uid = entry['id']
            label = labels[uid]
            desired.append(('CLIP', uid, path, label, _split_prefix(action.name, label)))

    collection = arm.blockblend_motion_rows
    current = [(r.row_type, r.anim_id, r.file_path, r.label, r.prefix) for r in collection]
    if current != desired:
        _syncing_rows = True
        try:
            collection.clear()
            for row_type, anim_id, file_path, label, prefix in desired:
                item = collection.add()
                item.row_type = row_type
                item.anim_id = anim_id
                item.file_path = file_path
                item.label = label
                item.prefix = prefix
        finally:
            _syncing_rows = False

    if sync_index:
        active_uid = animlib.active_id(arm) or ''
        target_idx = next((i for i, r in enumerate(collection)
                           if r.row_type == 'CLIP' and r.anim_id == active_uid), -1)
        if target_idx == -1 and collection:
            target_idx = next((i for i, r in enumerate(collection) if r.row_type == 'CLIP'), -1)
        if arm.blockblend_motion_index != target_idx:
            _syncing_rows = True
            try:
                arm.blockblend_motion_index = target_idx
                _last_motion_index[arm.as_pointer()] = target_idx
            finally:
                _syncing_rows = False


def _schedule_row_sync(arm):
    if arm is None or bpy.app.background:
        return
    name = arm.name
    if name in _scheduled_syncs:
        return
    _scheduled_syncs.add(name)

    def _run():
        _scheduled_syncs.discard(name)
        obj = bpy.data.objects.get(name) if hasattr(bpy, 'data') else None
        if obj is not None:
            sync_motion_rows(obj)
            for area in getattr(getattr(bpy.context, 'screen', None), 'areas', ()) or ():
                if area.type == 'PROPERTIES':
                    area.tag_redraw()

    bpy.app.timers.register(_run, first_interval=0.0)


def _get_row_name(self):
    if self.row_type != 'CLIP' or not self.anim_id:
        return self.label
    arm = self.id_data
    entry = animlib.entry_for_id(arm, self.anim_id)
    action = animlib.entry_action(bpy.data, entry) if entry else None
    if action is None:
        return self.label
    if self.prefix and action.name.startswith(self.prefix + '.'):
        return action.name[len(self.prefix) + 1:]
    return self.label or action.name


def _set_row_name(self, value):
    if self.row_type != 'CLIP' or not self.anim_id:
        return
    arm = self.id_data
    name = value.strip()
    if not name:
        return
    if '.' not in name and self.prefix:
        name = f"{self.prefix}.{name}"
    entry = animlib.entry_for_id(arm, self.anim_id)
    action = animlib.entry_action(bpy.data, entry) if entry else None
    if action is not None and action.name == name:
        return
    if animlib.set_entry_name(bpy.data, arm, self.anim_id, name):
        scene = getattr(bpy.context, 'scene', None)
        if scene is not None:
            props.request_sync(scene, animation=True)
        sync_motion_rows(arm, sync_index=False)


class BlockBlendMotionRow(bpy.types.PropertyGroup):
    row_type: EnumProperty(items=[('GROUP', 'Group', ''), ('CLIP', 'Clip', '')], default='CLIP')
    anim_id: StringProperty()
    file_path: StringProperty()
    label: StringProperty()
    prefix: StringProperty()
    name: StringProperty(name="名称", get=_get_row_name, set=_set_row_name)


def _enter_pose_mode(context, arm):
    if context is None or arm is None or not hasattr(context, 'view_layer'):
        return
    if context.mode == 'OBJECT' and arm.name in context.view_layer.objects:
        for obj in list(context.selected_objects):
            obj.select_set(False)
        arm.hide_set(False)
        arm.select_set(True)
        context.view_layer.objects.active = arm
        try:
            screen = getattr(context, 'screen', None)
            view = next((a for a in screen.areas if a.type == 'VIEW_3D'), None) if screen else None
            if view is not None:
                region = next(r for r in view.regions if r.type == 'WINDOW')
                with context.temp_override(window=context.window, area=view, region=region):
                    bpy.ops.object.mode_set(mode='POSE')
            else:
                bpy.ops.object.mode_set(mode='POSE')
        except RuntimeError:
            pass
    if context.mode == 'POSE' and context.active_object == arm:
        if arm.data.pose_position != 'POSE':
            arm.data.pose_position = 'POSE'
            scene = context.scene
            scene.frame_set(scene.frame_current, subframe=scene.frame_subframe)


def _activate_from_list(context, arm, anim_id):
    scene = context.scene
    if arm != _mcblend_arm(scene):
        if scene.blockblend_enabled:
            scene.blockblend_last_error = "切换模型前请先停止在线同步"
            sync_motion_rows(arm, sync_index=True)
            return
        if arm.get('blockblend_bb_bones') is None:
            from . import native_export
            try:
                native_export.bind_rig(scene, arm)
            except ValueError as exc:
                scene.blockblend_last_error = str(exc)
                return
        animlib.remember_timeline(scene, scene.blockblend_active_armature)
        scene.blockblend_active_armature = arm
    if animlib.active_id(arm) != anim_id:
        if animlib.activate(scene, arm, anim_id):
            from . import watcher
            if hasattr(watcher, 'note_action_activated'):
                watcher.note_action_activated(scene, arm)
            _notify_anim_active(context)
    _enter_pose_mode(context, arm)


def _on_motion_index_changed(arm, context):
    global _syncing_rows
    if _syncing_rows or not hasattr(arm, 'blockblend_motion_rows'):
        return
    rows = arm.blockblend_motion_rows
    idx = arm.blockblend_motion_index
    if not 0 <= idx < len(rows):
        return
    ptr = arm.as_pointer()
    prev = _last_motion_index.get(ptr, idx)
    item = rows[idx]
    if item.row_type == 'GROUP':
        collapsed = _collapsed_files(arm)
        has_groups = any(r.row_type == 'GROUP' for r in rows)

        def _visible_clip(i):
            r = rows[i]
            return r.row_type == 'CLIP' and not (has_groups and r.file_path in collapsed)

        step = -1 if idx < prev else 1
        target_idx = -1
        for i in range(idx + step, -1 if step < 0 else len(rows), step):
            if _visible_clip(i):
                target_idx = i
                break
        if target_idx == -1:
            for i in range(idx - step, -1 if -step < 0 else len(rows), -step):
                if _visible_clip(i):
                    target_idx = i
                    break
        if target_idx == -1:
            active_uid = animlib.active_id(arm) or ''
            target_idx = next((i for i, r in enumerate(rows)
                               if r.row_type == 'CLIP' and r.anim_id == active_uid), -1)
        if target_idx != idx:
            _syncing_rows = True
            try:
                arm.blockblend_motion_index = target_idx
            finally:
                _syncing_rows = False
        if not 0 <= target_idx < len(rows) or rows[target_idx].row_type != 'CLIP':
            return
        idx = target_idx
        item = rows[idx]
    _last_motion_index[ptr] = idx
    if item.anim_id:
        _activate_from_list(context, arm, item.anim_id)


class BlockBlendMotionSelect(bpy.types.Operator):
    bl_idname = 'blockblend.motion_select'
    bl_label = "选择并编辑动作"
    bl_description = "切换到此动画并进入姿态模式预览；右键可打开动作菜单"
    bl_options = {'UNDO', 'INTERNAL'}
    anim_id: StringProperty(options={'SKIP_SAVE'})

    def execute(self, context):
        arm = _owner(context) or _mcblend_arm(context.scene)
        if not arm or not self.anim_id:
            return {'CANCELLED'}
        _activate_from_list(context, arm, self.anim_id)
        sync_motion_rows(arm, sync_index=True)
        return {'FINISHED'}


class BlockBlendMotionToggleGroup(bpy.types.Operator):
    bl_idname = 'blockblend.motion_toggle_group'
    bl_label = "折叠或展开动画文件"
    file_path: StringProperty(options={'SKIP_SAVE'})

    def execute(self, context):
        arm = _owner(context) or _mcblend_arm(context.scene)
        if not arm:
            return {'CANCELLED'}
        collapsed = _collapsed_files(arm)
        if self.file_path in collapsed:
            collapsed.remove(self.file_path)
        else:
            collapsed.add(self.file_path)
        _set_collapsed_files(arm, collapsed)
        if getattr(context, 'area', None):
            context.area.tag_redraw()
        return {'FINISHED'}


class BlockBlendMotionOverlay(bpy.types.Operator):
    bl_idname = 'blockblend.motion_overlay'
    bl_label = "叠加预览此动画"
    bl_description = "与当前编辑动作同时叠加播放（仅预览，不修改关键帧）"
    bl_options = {'UNDO'}
    anim_id: StringProperty(options={'SKIP_SAVE'})

    def execute(self, context):
        arm = _owner(context) or _mcblend_arm(context.scene)
        if not arm or not self.anim_id:
            return {'CANCELLED'}
        if self.anim_id == animlib.active_id(arm):
            return {'FINISHED'}
        ids = _overlay_ids(arm)
        if self.anim_id in ids:
            ids = [x for x in ids if x != self.anim_id]
        else:
            ids.append(self.anim_id)
        _set_overlay_ids(arm, ids)
        _sync_overlays(context.scene, arm)
        return {'FINISHED'}


class BlockBlendMotionFitLength(bpy.types.Operator):
    bl_idname = 'blockblend.motion_fit_length'
    bl_label = "贴合关键帧"
    bl_description = "自动将结束帧对齐到当前动作的最后一个关键帧或事件"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        arm = _owner(context) or _mcblend_arm(context.scene)
        return arm is not None and animlib.current_action(arm) is not None

    def execute(self, context):
        from . import action_ui, serialize_mc
        scene = context.scene
        arm = _owner(context) or _mcblend_arm(scene)
        entry, action = animlib.current(arm)
        if not action or not entry:
            return {'CANCELLED'}
        fps = coord.effective_fps(scene)
        start = scene.frame_start
        max_frame = float(start)
        for fc in serialize_mc._anim_fcurves(action, arm):
            for kp in fc.keyframe_points:
                max_frame = max(max_frame, float(kp.co.x))
        sidecar = animlib.kf_sidecar(action)
        for kind in ('expr', 'post'):
            for channels in (sidecar.get(kind) or {}).values():
                for table in channels.values():
                    for stamp in table:
                        max_frame = max(max_frame, coord.time_to_frame(float(stamp), fps, start))
        fields = action_ui._metadata(action).get('fields', {})
        for _, stamp, _, _ in action_ui._events(fields):
            max_frame = max(max_frame, coord.time_to_frame(float(stamp), fps, start))
        for marker in getattr(action, 'pose_markers', ()):
            max_frame = max(max_frame, float(marker.frame))
        end = max(start, min(1048574, math.ceil(max_frame - 1e-6)))
        scene.frame_end = end
        animlib.sync_active_range(scene, arm)
        props.request_sync(scene, animation=True)
        return {'FINISHED'}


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


@bpy.app.handlers.persistent
def _on_playback_pre(scene, *_):
    """Apply Bedrock once/hold/loop semantics to Blender's native Spacebar playback."""
    if scene in _playbacks:
        return
    arm = _mcblend_arm(scene)
    if not arm:
        return
    entry, action = animlib.current(arm)
    if not action or not entry:
        return
    if scene.use_preview_range:
        return
    mode = entry.get('loop', 'once')
    first = scene.frame_start
    end = scene.frame_end
    if end <= first:
        if not animlib.kf_sidecar(action).get('expr'):
            return
        end = min(1048574, first + round(10 * coord.effective_fps(scene)))
    if mode == 'loop':
        loop_end = max(first, end - 1)
        temporary = (first, loop_end) if loop_end != scene.frame_end else None
        _playbacks[scene] = (scene.use_preview_range, scene.frame_preview_start, scene.frame_preview_end, temporary)
        if temporary:
            _preview_range(scene, *temporary)
        return

    if scene.frame_current >= end or scene.frame_current < first:
        scene.frame_set(first)
    previous = (scene.use_preview_range, scene.frame_preview_start, scene.frame_preview_end, None)
    _playbacks[scene] = previous
    window = getattr(bpy.context, 'window', None)
    if window is None or window.scene != scene:
        wm = getattr(bpy.context, 'window_manager', None)
        window = next((w for w in getattr(wm, 'windows', ()) if w.scene == scene), None)
    if window is None:
        return
    screen = window.screen
    last = scene.frame_current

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
            if frame >= end or frame < last:
                with bpy.context.temp_override(window=window):
                    bpy.ops.screen.animation_cancel(restore_frame=False)
                    _finish_preview(scene)
                    scene.frame_set(end if mode == 'hold' else first)
                return
            last = frame
            return .01
        except (RuntimeError, ReferenceError):
            return

    bpy.app.timers.register(check, first_interval=.01)


@bpy.app.handlers.persistent
def _on_load_post(_dummy=None):
    for obj in getattr(bpy.data, 'objects', ()):
        if getattr(obj, 'type', None) == 'ARMATURE' and animlib.has_registry(obj):
            sync_motion_rows(obj)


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
        if scene.frame_end <= scene.frame_start and not animlib.kf_sidecar(action).get('expr'):
            self.report({'INFO'}, "静态动作，已显示第一帧")
            return {'FINISHED'}
        return bpy.ops.screen.animation_play(sync=True)


class BlockBlendMotionSaveAll(bpy.types.Operator):
    bl_idname = 'blockblend.motion_save_all'
    bl_label = "保存全部已关联动画"
    bl_description = "保存当前骨架所有已关联的动画文件，跳过未指定文件的新动作。模型和贴图保持不变"

    @classmethod
    def poll(cls, context):
        arm = _owner(context) or _mcblend_arm(context.scene)
        return bool(arm and motion_files.sources(arm) and not context.scene.blockblend_enabled)

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=410)

    def draw(self, context):
        arm = _owner(context) or _mcblend_arm(context.scene)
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
        arm = _owner(context) or _mcblend_arm(context.scene)
        try:
            count = motion_files.save_all(context, arm)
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
    bl_description = "编辑动作名称、分组、循环模式、时长及动画级 Molang 属性"
    bl_options = {'UNDO'}
    anim_id: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
    name: StringProperty(name="名称", options={'SKIP_SAVE'})
    group: StringProperty(name="导出分组", options={'SKIP_SAVE'})
    loop: EnumProperty(name="循环模式", items=_MODES)
    duration: FloatProperty(name="时长 (秒)", min=0.0, precision=3, options={'SKIP_SAVE'})
    frame_start: IntProperty(name="起始帧", min=0, max=1048573, options={'SKIP_SAVE'})
    override_previous: BoolProperty(name="覆盖先前动画", options={'SKIP_SAVE'})
    anim_time_update: StringProperty(name="动画时间更新", options={'SKIP_SAVE'})
    blend_weight: StringProperty(name="混合权重", options={'SKIP_SAVE'})
    start_delay: StringProperty(name="开始延迟", options={'SKIP_SAVE'})
    loop_delay: StringProperty(name="循环延迟", options={'SKIP_SAVE'})

    _initial_start = None
    _initial_duration = None

    def invoke(self, context, event):
        arm, entry, action = _target(context, self.anim_id)
        if not action:
            return {'CANCELLED'}
        self.anim_id = entry['id']
        self.name, self.group = action.name, action.blockblend_export_group
        self.loop = entry['loop']
        start, end = motion_time.frame_range(context.scene, arm, entry, action)
        fps = coord.effective_fps(context.scene)
        self.frame_start = int(start)
        self.duration = coord.animation_length(end, fps, start) if end > start else 0.0
        self._initial_start = int(start)
        self._initial_duration = float(self.duration)
        meta = json.loads(action.get('blockblend_metadata', '{}'))
        self.override_previous = bool(meta.get('fields', {}).get('override_previous_animation', False))
        for field in animlib.ANIM_FIELDS:
            setattr(self, field, entry.get(field, ''))
        return context.window_manager.invoke_props_dialog(self, width=420)

    def draw(self, context):
        layout = self.layout
        arm, entry, action = _target(context, self.anim_id)
        if not action:
            return
        layout.prop(self, 'name')
        layout.prop(self, 'loop', expand=True)
        row = layout.row(align=True)
        row.prop(self, 'duration')
        row.prop(self, 'frame_start')
        layout.prop(self, 'group')
        layout.prop(self, 'override_previous')
        layout.separator()
        layout.label(text="动画 Molang", icon='SCRIPT')
        for field in animlib.ANIM_FIELDS:
            layout.prop(self, field)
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

        old_start, old_end = motion_time.frame_range(context.scene, arm, entry, action)
        fps = coord.effective_fps(context.scene)
        old_duration = coord.animation_length(old_end, fps, old_start) if old_end > old_start else 0.0
        start_changed = self.properties.is_property_set('frame_start') and (
            self._initial_start is None or self.frame_start != self._initial_start)
        dur_changed = self.properties.is_property_set('duration') and (
            self._initial_duration is None or abs(self.duration - self._initial_duration) > 1e-6)
        if start_changed or dur_changed:
            start = self.frame_start if start_changed else int(old_start)
            dur = self.duration if dur_changed else old_duration
            end = max(start, min(1048574, round(start + max(0.0, float(dur)) * fps)))
            motion_time._set_range(context.scene, arm, entry, action, start, end)

        if self.properties.is_property_set('override_previous'):
            meta = json.loads(action.get('blockblend_metadata', '{}'))
            fields = meta.setdefault('fields', {})
            if self.override_previous:
                fields['override_previous_animation'] = True
            else:
                fields.pop('override_previous_animation', None)
            if not fields:
                meta.pop('fields', None)
            action['blockblend_metadata'] = json.dumps(meta, ensure_ascii=False)

        for field in animlib.ANIM_FIELDS:
            if self.properties.is_property_set(field):
                animlib.set_entry_field(arm, entry['id'], field, getattr(self, field).strip())

        sync_motion_rows(arm, sync_index=False)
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
        overlays = _overlay_ids(arm)
        if uid in overlays:
            _set_overlay_ids(arm, [x for x in overlays if x != uid])
        animlib.remove_entry(bpy.data, arm, uid, delete_action=False)
        motion_files.forget(arm, uid)
        if uid in overlays or overlays:
            _sync_overlays(context.scene, arm)
        if self.delete and action.users <= int(action.use_fake_user):
            bpy.data.actions.remove(action)
        else:
            action.use_fake_user = True
        sync_motion_rows(arm)
        _sync_now_guarded(context)
        return {'FINISHED'}


def _row_id(context):
    action = getattr(context, 'blockblend_clip', None)
    if action:
        return action.get('blockblend_id', '')
    op = getattr(context, 'button_operator', None)
    if getattr(op, 'anim_id', ''):
        return op.anim_id
    ptr = getattr(context, 'button_pointer', None)
    if getattr(ptr, 'row_type', None) == 'CLIP' and getattr(ptr, 'anim_id', ''):
        return ptr.anim_id
    prop = getattr(context, 'button_prop', None)
    if getattr(prop, 'identifier', None) == 'blockblend_motion_index' and hasattr(ptr, 'blockblend_motion_rows'):
        idx = getattr(ptr, 'blockblend_motion_index', -1)
        rows = ptr.blockblend_motion_rows
        if 0 <= idx < len(rows) and rows[idx].row_type == 'CLIP':
            return rows[idx].anim_id
    return ''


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


class BLOCKBLEND_MT_motion_specials(bpy.types.Menu):
    bl_label = "动画库操作"

    def draw(self, context):
        layout = self.layout
        arm = _owner(context) or _mcblend_arm(context.scene)
        if not arm:
            return
        layout.operator_context = 'INVOKE_DEFAULT'
        layout.operator('blockblend.import_animation', text='导入动画 JSON…', icon='FILE_FOLDER')
        if motion_files.LINK in arm:
            layout.operator('blockblend.motion_browse', text='从资源包加载…', icon='ASSET_MANAGER')
        if motion_files.sources(arm):
            layout.operator('blockblend.motion_save_all', text='保存全部已关联动画…', icon='FILE_TICK')
        current, active = animlib.current(arm)
        if current and active:
            uid = current['id']
            layout.separator()
            layout.operator('blockblend.anim_dup', text='创建副本', icon='DUPLICATE').anim_id = uid
            layout.operator('blockblend.motion_speed', text='更改动画速度…', icon='TIME').anim_id = uid
            layout.operator('blockblend.motion_properties', text='属性…', icon='PREFERENCES').anim_id = uid
            delete = layout.operator('blockblend.motion_remove', text='彻底删除…', icon='TRASH')
            delete.anim_id, delete.delete = uid, True


def _button_menu(self, context):
    if _owner(context) and context.region.type == 'WINDOW':
        uid = _row_id(context)
        if uid:
            _menu(self.layout, context, uid)
            self.layout.separator()


class BLOCKBLEND_UL_motions(bpy.types.UIList):
    def filter_items(self, context, data, propname):
        items = getattr(data, propname)
        flt_flags = [self.bitflag_filter_item] * len(items)
        collapsed = _collapsed_files(data)
        has_groups = any(r.row_type == 'GROUP' for r in items)
        query = self.filter_name.strip().casefold()
        if not query:
            if has_groups and collapsed:
                for i, item in enumerate(items):
                    if item.row_type == 'CLIP' and item.file_path in collapsed:
                        flt_flags[i] = 0
            return flt_flags, []

        matched_paths = set()
        for i, item in enumerate(items):
            if item.row_type != 'CLIP':
                continue
            entry = animlib.entry_for_id(data, item.anim_id)
            action = animlib.entry_action(bpy.data, entry) if entry else None
            haystack = f"{getattr(action, 'name', '')} {item.file_path} {item.label} {getattr(action, 'blockblend_export_group', '')}".casefold()
            if query in haystack:
                matched_paths.add(item.file_path)
            else:
                flt_flags[i] = 0
        for i, item in enumerate(items):
            if item.row_type == 'GROUP' and item.file_path not in matched_paths:
                flt_flags[i] = 0
        return flt_flags, []

    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        arm = data
        if item.row_type == 'GROUP':
            path = item.file_path
            collapsed = path in _collapsed_files(arm)
            row = layout.row(align=True)
            toggle = row.operator('blockblend.motion_toggle_group', text='',
                                  icon='TRIA_RIGHT' if collapsed else 'TRIA_DOWN', emboss=False)
            toggle.file_path = path
            row.label(text=item.label)
            if path:
                sources = motion_files.sources(arm)
                group_clips = [(e, a) for e, a in animlib.action_entries(bpy.data, arm)
                               if a and sources.get(e['id'], ('', ''))[0] == path]
                if group_clips:
                    dirty = any(motion_files.status(context.scene, arm, e, a)[0] == '有改动'
                                for e, a in group_clips)
                    if dirty:
                        save = row.operator('blockblend.motion_save', text='', icon='FILE_TICK', emboss=False)
                        save.anim_id, save.whole_file = group_clips[0][0]['id'], True
                    new = row.operator('blockblend.anim_new', text='', icon='ADD', emboss=False)
                    new.group, new.target_file = group_clips[0][1].blockblend_export_group, path
            return

        entry = animlib.entry_for_id(arm, item.anim_id)
        action = animlib.entry_action(bpy.data, entry) if entry else None
        row = layout.row(align=True)
        if action is not None:
            row.context_pointer_set('blockblend_clip', action)
        if any(r.row_type == 'GROUP' for r in arm.blockblend_motion_rows):
            row.separator(factor=0.6)
        active = action is not None and action == animlib.current_action(arm)
        if active:
            row.prop(item, 'name', text='', emboss=False, icon='ACTION')
        else:
            left = row.row(align=True)
            left.alignment = 'LEFT'
            sel = left.operator('blockblend.motion_select', text=item.name, icon='ACTION', emboss=False)
            sel.anim_id = item.anim_id
            filler = row.row(align=True)
            fill = filler.operator('blockblend.motion_select', text='', emboss=False)
            fill.anim_id = item.anim_id
        if entry and action:
            right = row.row(align=True)
            right.alignment = 'RIGHT'
            state, status_icon = motion_files.status(context.scene, arm, entry, action)
            if state in ('有改动', '未选文件'):
                save = right.operator('blockblend.motion_save', text='', icon=status_icon, emboss=False)
                save.anim_id = item.anim_id
            if active:
                right.label(text='', icon='RADIOBUT_ON')
            else:
                on = item.anim_id in _overlay_ids(arm)
                ov = right.operator('blockblend.motion_overlay', text='',
                                    icon='CHECKBOX_HLT' if on else 'CHECKBOX_DEHLT', emboss=False)
                ov.anim_id = item.anim_id


class BLOCKBLEND_PT_motion_library(bpy.types.Panel):
    bl_label = "BlockBlend · 动画"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = 'object'
    bl_idname = 'BLOCKBLEND_PT_motion_library'
    bl_order = 20

    @classmethod
    def poll(cls, context):
        return _owner(context) is not None

    def draw_header(self, context):
        self.layout.label(text='', icon='ACTION')

    def draw_header_preset(self, context):
        arm = _owner(context)
        count = len(animlib.entries(arm))
        text = f"{arm.name} · {count}" if context.object != arm else str(count)
        self.layout.label(text=text)

    def draw(self, context):
        layout = self.layout
        arm = _owner(context)
        if animlib.entries(arm) and not len(arm.blockblend_motion_rows):
            _schedule_row_sync(arm)
        row = layout.row()
        row.template_list('BLOCKBLEND_UL_motions', '', arm, 'blockblend_motion_rows',
                          arm, 'blockblend_motion_index', rows=5, maxrows=10)
        side = row.column(align=True)
        side.operator('blockblend.anim_new', text='', icon='ADD')
        current, active = animlib.current(arm)
        rem = side.row(align=True)
        rem.enabled = current is not None
        if current is not None:
            rem.operator('blockblend.motion_remove', text='', icon='REMOVE').anim_id = current['id']
        else:
            rem.operator('blockblend.motion_remove', text='', icon='REMOVE')
        side.separator()
        side.menu('BLOCKBLEND_MT_motion_specials', text='', icon='DOWNARROW_HLT')
        if current and active:
            layout.prop(context.scene, 'blockblend_anim_loop', expand=True)
            timing = layout.row(align=True)
            timing.prop(context.scene, 'blockblend_anim_duration')
            timing.prop(context.scene, 'frame_end', text='结束帧')
            timing.operator('blockblend.motion_fit_length', text='', icon='SNAP_ON')
            timing.operator('blockblend.motion_properties', text='', icon='PREFERENCES').anim_id = current['id']


_CLASSES = (BlockBlendMotionRow, BlockBlendMotionSelect, BlockBlendMotionBrowse, BlockBlendMotionToggleGroup,
            BlockBlendMotionOverlay, BlockBlendMotionFitLength,
            BlockBlendMotionFocus, BlockBlendMotionPose, BlockBlendMotionPlay, BlockBlendMotionSave,
            BlockBlendMotionSaveAll, BlockBlendMotionProperties, BlockBlendMotionLoop, BlockBlendMotionSpeed,
            BlockBlendMotionClipboard, BlockBlendMotionRemove, BLOCKBLEND_MT_motion_loop,
            BLOCKBLEND_MT_motion, BLOCKBLEND_MT_motion_specials, BLOCKBLEND_UL_motions,
            BLOCKBLEND_PT_motion_library)


def register():
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Object.blockblend_motion_rows = CollectionProperty(type=BlockBlendMotionRow)
    bpy.types.Object.blockblend_motion_index = IntProperty(default=-1, update=_on_motion_index_changed)
    bpy.types.WindowManager.blockblend_motion_filter = StringProperty(
        name="搜索动画或文件", options={'TEXTEDIT_UPDATE', 'SKIP_SAVE'})
    bpy.types.WindowManager.blockblend_clip_id = StringProperty(options={'SKIP_SAVE'})
    bpy.types.WindowManager.blockblend_clip_rig = StringProperty(options={'SKIP_SAVE'})
    bpy.types.UI_MT_button_context_menu.prepend(_button_menu)
    bpy.app.handlers.animation_playback_pre.append(_on_playback_pre)
    bpy.app.handlers.animation_playback_post.append(_finish_preview)
    bpy.app.handlers.load_pre.append(_clear_previews)
    bpy.app.handlers.load_post.append(_on_load_post)


def unregister():
    for attr, fn in (('animation_playback_pre', _on_playback_pre),
                     ('animation_playback_post', _finish_preview),
                     ('load_pre', _clear_previews),
                     ('load_post', _on_load_post)):
        items = getattr(bpy.app.handlers, attr)
        if fn in items:
            items.remove(fn)
    _clear_previews()
    bpy.types.UI_MT_button_context_menu.remove(_button_menu)
    for owner, name in ((bpy.types.Object, 'blockblend_motion_index'),
                        (bpy.types.Object, 'blockblend_motion_rows'),
                        (bpy.types.WindowManager, 'blockblend_motion_filter'),
                        (bpy.types.WindowManager, 'blockblend_clip_id'),
                        (bpy.types.WindowManager, 'blockblend_clip_rig')):
        if hasattr(owner, name):
            delattr(owner, name)
    motion_files._index.cache_clear()
    _scheduled_syncs.clear()
    _last_motion_index.clear()
    _files.clear()
    _choices.clear()
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)
