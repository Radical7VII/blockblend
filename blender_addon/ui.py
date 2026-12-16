"""BlockBlend sidebar, file operations and native Blender editor integrations."""
import threading

import bpy

from . import coord  # 纯函数模块，不拉 bpy，可在 draw() 里安全调用

SIDEBAR_CATEGORY = "BlockBlend"

# modal 分块导入参数：每个 timer tick 处理的工作项数与 tick 间隔。工作项 =
# 单个对象/关系（bone/cube/parent/rotation/edit_bone/keep_transform），最坏
# 单块 ≈ 60ms（937 cube/240 bone headless 计时，含阶段入口一次性开销：
# mode_set/3 次 flush），约 2 帧，UI 在块间正常重绘，不再一次占死主进程。
_IMPORT_CHUNK = 48
_IMPORT_TICK = 0.03


class _ChunkedImportMixin:
    """modal 分块导入公共逻辑（「同步到 Blender」与「导入 JSON 模型」共用）。

    网络拉取/文件解析在后台线程（纯 IO，不碰 bpy）；bpy 构建在主线程按
    `GeometryImport.step()` 分块执行——导入期间事件循环持续运转，视口/面板
    正常响应，ESC 可取消（cancel 清理已创建对象）。算子声明 UNDO：modal
    完成时 Blender 自动推一个撤销步（整个导入一步撤回；手动 ed.undo_push
    在 modal 内会损坏撤销栈，2026-08-21 实测）。
    """
    _timer = None
    _job = None            # GeometryImport 执行器
    _fetch_thread = None
    _fetch_result = None   # (payload|geometry|None, error)
    _failed = False
    _suspended = False     # watcher 是否已挂起（pull 路径）
    _payload = None        # pull 路径：ack 基线用
    _op_label = "导入"
    _stopped_note = ""     # JSON 路径：导入前是否停了实时同步

    # ── 生命周期（子类 execute/invoke 调用）──────────────────

    def _start_modal(self, context, header_text):
        """注册 timer + modal handler，返回 {'RUNNING_MODAL'}。"""
        wm = context.window_manager
        self._timer = wm.event_timer_add(_IMPORT_TICK, window=context.window)
        wm.modal_handler_add(self)
        area = getattr(context, "area", None)
        if area is not None:
            area.header_text_set(header_text)
        return {'RUNNING_MODAL'}

    def _start_fetch_thread(self, target, *args):
        """The worker owns plain data only, even if ESC releases the operator."""
        from queue import SimpleQueue
        results = self._fetch_result = SimpleQueue()

        def fetch():
            try:
                results.put(target(*args))
            except (OSError, ValueError, AttributeError, IndexError, KeyError, TypeError) as exc:
                results.put((None, str(exc)))

        self._fetch_thread = threading.Thread(target=fetch, daemon=True)
        self._fetch_thread.start()

    # ── modal 回调（子类 _start_job 负责建 job）───────────────

    def modal(self, context, event):
        if event.type == 'ESC' and event.value == 'PRESS':
            self._abort(context, "已取消导入")
            return {'CANCELLED'}
        if event.type != 'TIMER':
            return {'PASS_THROUGH'}  # 其它事件放行：导入期间视口照常操作
        if self._job is None:
            if self._failed:
                return {'CANCELLED'}
            if self._fetch_result.empty():
                return {'RUNNING_MODAL'}
            self._start_job(context)
            if self._job is None:
                return {'CANCELLED'} if self._failed else {'RUNNING_MODAL'}
            wm = context.window_manager
            try:
                wm.progress_begin(0, max(1, self._job.total_units))
            except Exception:
                pass
        try:
            self._job.step(_IMPORT_CHUNK)
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._abort(context, f"{self._op_label}失败: {e}")
            return {'CANCELLED'}
        wm = context.window_manager
        try:
            wm.progress_update(self._job.units_done)
        except Exception:
            pass
        area = getattr(context, "area", None)
        if area is not None:
            area.header_text_set(
                f"BlockBlend: {self._op_label}中 "
                f"{self._job.units_done}/{self._job.total_units}（ESC 取消）")
        if not self._job.done:
            return {'RUNNING_MODAL'}
        self._finish(context)
        return {'FINISHED'}

    # ── 收尾（成功/失败/取消）───────────────────────────────

    def _finish(self, context):
        """导入完成：状态/摘要/单步 Undo。子类可先做 ack 再调 super()。"""
        stats = self._job.stats
        arm = self._job.armature
        # 新导入模型自动成为活动模型；之后多个模型并存时，用户可在面板
        # 明确切换，序列化和动画操作会使用同一选择。
        if arm is not None and hasattr(context.scene, "blockblend_active_armature"):
            context.scene.blockblend_active_armature = arm
        self._cleanup_modal(context, resume=True)
        from datetime import datetime
        scene = context.scene
        scene.blockblend_status = "已导入"
        scene.blockblend_last_sync = datetime.now().strftime("%H:%M:%S")
        scene.blockblend_last_error = ""
        summary = (f"已导入: bones {stats['bones']}, cubes {stats['cubes']}"
                   + (f", meshes {stats['meshes']}" if stats.get('meshes') else "")
                   + (f", animations {stats['animations']}"
                      if stats.get('animations') else "")
                   + ("；已创建骨骼(armature)" if arm is not None else "")
                   + self._stopped_note)
        self.report({'INFO'}, summary)

    def _fail(self, context, msg, status="导入失败"):
        """准备阶段失败（拉取/解析/建执行器）：无对象可清理，直接报错。"""
        self._failed = True
        self._cleanup_modal(context, resume=True)
        scene = context.scene
        scene.blockblend_status = status
        scene.blockblend_last_error = msg
        self.report({'ERROR'}, msg)

    def _abort(self, context, msg):
        """取消/异常：清理已创建对象、恢复上下文、报消息。"""
        if self._job is not None:
            try:
                self._job.cancel()
            except Exception:
                pass
        self._cleanup_modal(context, resume=True)
        scene = context.scene
        scene.blockblend_status = "已取消"
        scene.blockblend_last_error = msg
        self.report({'INFO'}, msg)

    def _cleanup_modal(self, context, resume=False):
        """撤销进度/头部文案，恢复 watcher，移除 timer。"""
        wm = context.window_manager
        try:
            wm.progress_end()
        except Exception:
            pass
        area = getattr(context, "area", None)
        if area is not None:
            try:
                area.header_text_set(None)
            except Exception:
                pass
        if resume and self._suspended:
            try:
                from . import watcher
                watcher.resume()
            except Exception:
                pass
            self._suspended = False
        if self._timer is not None:
            try:
                wm.event_timer_remove(self._timer)
            except Exception:
                pass
            self._timer = None


def _prefs():
    """当前 addon 的偏好设置；未注册/不可用时返回 None。"""
    addon = bpy.context.preferences.addons.get(__package__)
    return addon.preferences if addon is not None else None


def _scale() -> float:
    """Blender 米 → BB 像素换算系数。取不到偏好设置时回退 16.0（1m=16px）。"""
    prefs = _prefs()
    return prefs.blockblend_scale if prefs is not None else 16.0


def _mesh_objects(scene):
    for obj in getattr(scene, "objects", ()) or ():
        if getattr(obj, "type", None) == 'MESH':
            yield obj


def _mcblend_arm(scene):
    """场景里 blockblend mcblend 导入的 armature（动画载体）。"""
    managed = [o for o in (getattr(scene, "objects", ()) or ())
               if getattr(o, "type", None) == 'ARMATURE'
               and o.get("blockblend_bb_bones") is not None]
    selected = getattr(scene, "blockblend_active_armature", None)
    if selected in managed:
        return selected
    active = getattr(bpy.context, "active_object", None)
    if active in managed:
        return active
    if getattr(active, "type", None) == 'EMPTY' and active.parent in managed:
        from . import exporter_hitbox as hb
        if hb.is_marker(active):
            return active.parent
    if managed:
        return managed[0]
    return None


def _panel_arm(context):
    """Controls for a previously imported model don't belong to a plain box."""
    from . import native_export
    return None if native_export.target(context) is not None else _mcblend_arm(context.scene)


def _animation_rig(context):
    """New controls and imports are also available to ordinary armatures."""
    from . import native_export
    subject = native_export.target(context)
    if subject is not None:
        return subject if subject.type == 'ARMATURE' else None
    return _mcblend_arm(context.scene)


def _managed_model_objects(scene, arm):
    """返回指定受管理 armature 及其直属 BlockBlend mesh（cube 与 poly mesh）。"""
    if arm is None:
        return []
    out = [arm]
    for obj in list(getattr(scene, "objects", ()) or ()):
        if (getattr(obj, 'type', None) == 'EMPTY' and getattr(obj, 'parent', None) is arm
                and obj.get('blockblend_type') == 'locator'):
            out.append(obj)
            continue
        if obj is arm or getattr(obj, "type", None) != 'MESH':
            continue
        if getattr(obj, "parent", None) is arm and (
            obj.get("blockblend_bb") is not None
            or getattr(obj, "parent_type", None) == 'BONE'
        ):
            out.append(obj)
    return out


def _stage_old_model(scene, arm):
    """拉取替换前先暂隐旧模型（ESC 取消或导入失败时可无损恢复）。"""
    objs = _managed_model_objects(scene, arm)
    if not objs:
        return None
    saved = []
    for obj in objs:
        prev_hide = bool(getattr(obj, "hide_viewport", False))
        saved.append((obj, prev_hide))
        try:
            obj.hide_viewport = True
        except Exception:
            pass
    return (arm, saved)


def _restore_staged_model(staged):
    if not staged:
        return
    _arm, saved = staged
    for obj, prev_hide in saved:
        try:
            obj.hide_viewport = prev_hide
        except Exception:
            pass


def _finalize_staged_model(scene, staged) -> int:
    if not staged:
        return 0
    arm, _saved = staged
    return _remove_managed_model(scene, arm)


def _remove_managed_model(scene, arm):
    """删除一个 mcblend 导入模型及其直属 BlockBlend 对象。

    只触碰属于指定 armature 的 BlockBlend 对象（含 cube 与 poly mesh）；用户的
    其它 Blender 对象和其它模型保持不变。子对象先删，避免 Blender 在
    删除父级时留下悬挂 parent/孤立 mesh。
    """
    doomed = _managed_model_objects(scene, arm)
    if not doomed:
        return 0
    # 先清理 mesh，再清理 armature；data API 可在 operator/撤销上下文中安全运行。
    for obj in reversed(doomed):
        try:
            bpy.data.objects.remove(obj, do_unlink=True)
        except Exception:
            try:
                scene.objects.unlink(obj)
            except Exception:
                pass
    if getattr(scene, "blockblend_active_armature", None) is arm:
        scene.blockblend_active_armature = None
    return len(doomed)


def _cube_inflate_value(obj) -> float:
    """读取 cube 当前 inflate（优先 serialize_mc.get_cube_inflate 契约）。"""
    try:
        from . import serialize_mc
        fn = getattr(serialize_mc, "get_cube_inflate", None)
        if callable(fn):
            return float(fn(obj))
    except Exception:
        pass
    try:
        bb = obj.get("blockblend_bb")
        if bb is not None and "inflate" in bb:
            return float(bb["inflate"])
    except Exception:
        pass
    try:
        return float(obj.get("blockblend_inflate", 0.0))
    except Exception:
        return 0.0


def _set_cube_inflate_value(obj, value: float) -> bool:
    """设置 cube inflate（优先 serialize_mc.set_cube_inflate，回退写元数据并清缓存）。"""
    val = float(value)
    try:
        from . import serialize_mc
        fn = getattr(serialize_mc, "set_cube_inflate", None)
        if callable(fn):
            return bool(fn(obj, val))
    except Exception:
        pass
    try:
        bb = obj.get("blockblend_bb")
        if bb is not None:
            meta = bb.to_dict() if hasattr(bb, "to_dict") else dict(bb)
            meta["inflate"] = val
            obj["blockblend_bb"] = meta
    except Exception:
        pass
    try:
        obj["blockblend_inflate"] = val
    except Exception:
        return False
    try:
        from .serialize_mc import clear_size_cache
        clear_size_cache()
    except Exception:
        pass
    return True


def _draw_wrapped_labels(layout, text: str, width: int = 34):
    """将长错误信息按宽度分段显示，避免在窄 N 面板右侧被截断。"""
    raw = str(text or "").strip()
    if not raw:
        return
    for para in raw.splitlines():
        para = para.strip()
        while len(para) > width:
            layout.label(text=para[:width])
            para = para[width:]
        if para:
            layout.label(text=para)


class BlockBlendPanel(bpy.types.Panel):
    bl_label = SIDEBAR_CATEGORY
    bl_idname = "VIEW3D_PT_blockblend"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = SIDEBAR_CATEGORY

    def draw(self, context):
        from . import exporter_hitbox, model_uv
        layout = self.layout
        scene = context.scene
        arm = _animation_rig(context)
        if arm is None:
            layout.operator("blockblend.import_json", text="导入 .geo.json / .bbmodel", icon='IMPORT')
            if getattr(context.object, 'type', None) != 'MESH':
                layout.label(text="选择立方体，或按 Shift A 添加", icon='INFO')
                return
            if not model_uv.is_cube(context.object):
                layout.label(text="请选择规则的六面立方体", icon='INFO')
                return
        else:
            row = layout.row(align=True)
            row.operator("blockblend.import_json", text="导入模型", icon='IMPORT')
            row.operator("blockblend.import_animation", text="导入动画", icon='ACTION')
            if arm.get("blockblend_bb_bones") is not None:
                _draw_managed_model(layout, scene, arm)
            else:
                layout.label(text=arm.name, icon='ARMATURE_DATA')
        layout.operator("blockblend.open_action_editor", text="打开动作编辑器", icon='ACTION')
        obj = context.object
        if getattr(obj, "type", None) == 'EMPTY' and exporter_hitbox.is_marker(obj):
            _draw_marker(layout.box(), obj)


def _draw_managed_model(layout, scene, arm):
    from . import animlib
    if any(o.type == 'ARMATURE' and o != arm and o.get("blockblend_bb_bones") is not None
           for o in scene.objects):
        layout.prop(scene, "blockblend_active_armature", text="活动模型")
    else:
        layout.label(text=arm.name, icon='ARMATURE_DATA')
    entry, action = animlib.current(arm)
    summary = (f"{action.name} · {_LOOP_TEXTS[entry.get('loop', 'once')]}"
               if entry and action is not None else "查找动作")
    layout.operator("blockblend.anim_find", text=summary, icon='VIEWZOOM')


class BlockBlendSection:
    """All 3D tools are children of the same panel, even across registration modules."""
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = SIDEBAR_CATEGORY
    bl_parent_id = BlockBlendPanel.bl_idname


class BlockBlendMarkersPanel(BlockBlendSection, bpy.types.Panel):
    bl_label = "挂点与标记"
    bl_idname = "VIEW3D_PT_blockblend_markers"
    bl_order = 20
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return _panel_arm(context) is not None

    def draw(self, context):
        self.layout.operator("blockblend.add_locator", text="新建挂点", icon='EMPTY_AXIS')
        _draw_marker_buttons(self.layout.row(align=True))


class BlockBlendExportPanel(BlockBlendSection, bpy.types.Panel):
    bl_label = "导出"
    bl_idname = "VIEW3D_PT_blockblend_export"
    bl_order = 50
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        from . import model_uv, native_export
        subject = native_export.target(context)
        if subject is not None:
            return subject.type == 'ARMATURE' or model_uv.is_cube(subject)
        return _mcblend_arm(context.scene) is not None

    def draw(self, context):
        from . import animlib, native_export
        layout, scene = self.layout, context.scene
        subject = native_export.target(context)
        arm = _mcblend_arm(scene) if subject is None else None
        if subject is not None:
            if subject.type == 'ARMATURE':
                layout.label(text=f"骨架 · {subject.name}", icon='ARMATURE_DATA')
            else:
                layout.label(text=f"选中的方块 · {len(native_export.selected(context))}", icon='MESH_CUBE')
        for kind, label in _EXPORT_KINDS:
            if subject is not None and kind not in native_export.KINDS:
                continue
            row = layout.row(align=True)
            row.operator("blockblend.export_asset", text=label).kind = kind
            if arm is not None and arm.get("blockblend_path_" + kind):
                op = row.operator("blockblend.export_asset", text="", icon='FILE_REFRESH')
                op.kind, op.repeat_last = kind, True
        if arm is None:
            return
        layout.operator("blockblend.export_geometry", text="导出基岩版 Poly Mesh", icon='EXPORT')
        layout.separator()
        layout.prop(scene, "blockblend_identifier", placeholder=f"geometry.{arm.name}")
        layout.prop(scene, "blockblend_manual_bounds")
        if scene.blockblend_manual_bounds:
            layout.prop(scene, "blockblend_bounds")
            layout.prop(scene, "blockblend_offset")
        action = animlib.current_action(arm)
        if action is not None:
            layout.prop(action, "blockblend_export_group")
        layout.prop(scene, "blockblend_numeric")
        if not scene.blockblend_numeric:
            layout.label(text="保留插值、跳变及 Molang 表达式")
        layout.prop(arm, "blockblend_hitbox_fps")
        layout.prop(arm, "blockblend_hitbox_dir", placeholder="默认与动画同目录")


class BlockBlendMorePanel(BlockBlendSection, bpy.types.Panel):
    bl_label = "Blockbench 实时对比预览（可选）"
    bl_idname = "VIEW3D_PT_blockblend_more"
    bl_order = 60
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return _mcblend_arm(context.scene) is None or _panel_arm(context) is not None

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        arm = _mcblend_arm(scene)
        if arm is None:
            layout.operator("blockblend.pull", text="导入模型与动画", icon='IMPORT')
            if scene.blockblend_last_error:
                _draw_wrapped_labels(layout, scene.blockblend_last_error)
            return
        diag = {}
        try:
            from . import watcher
            diag = watcher.get_sync_diagnostics(scene)
        except Exception:
            diag = {}
        state = diag.get("state") or ("synced" if scene.blockblend_enabled else "paused")
        state_ui = {
            "importing": ("导入中…", 'IMPORT'),
            "conflict": ("同步冲突，需处理", 'ERROR'),
            "waiting_confirm": ("编辑中，等待确认…", 'TIME'),
            "sending": ("同步中…", 'SORTTIME'),
            "retrying": ("连接中断，等待重试", 'ERROR'),
            "paused": ("自动同步已暂停", 'PAUSE'),
            "error": ("同步出错", 'ERROR'),
            "synced": ("确认后自动同步", 'LINKED'),
            "idle": ("确认后自动同步", 'LINKED'),
        }
        status_text, status_icon = state_ui.get(
            state, ("确认后自动同步" if scene.blockblend_enabled else "自动同步已暂停",
                    'LINKED' if scene.blockblend_enabled else 'PAUSE'))

        row = layout.row(align=True)
        row.label(text=status_text, icon=status_icon)
        if scene.blockblend_enabled:
            row.operator("blockblend.stop", text="暂停", icon='PAUSE')
        else:
            row.operator("blockblend.start", text="开始同步", icon='PLAY')
        pref_op = row.operator("preferences.addon_show", text="", icon='PREFERENCES')
        if pref_op is not None and __package__:
            pref_op.module = __package__

        layout.prop(scene, "blockblend_sync_camera")


        # 紧凑生产诊断行：绑定工程名/ID、最后确认 revision 与待发送对象数
        proj_name = diag.get("project_name") or ""
        proj_id = diag.get("project_id") or ""
        rev = diag.get("revision", -1)
        pending = int(diag.get("pending_count") or 0)
        if proj_name or proj_id:
            proj_label = proj_name or proj_id[:12]
            rev_suffix = f" · r{rev}" if isinstance(rev, int) and rev >= 0 else ""
            layout.label(text=f"目标：{proj_label}{rev_suffix}", icon='FILE_3D')
        if pending > 0 and state in ("waiting_confirm", "sending", "retrying"):
            layout.label(text=f"待同步变更：{pending} 项", icon='MOD_TIME')

        if scene.blockblend_last_error:
            conflict_code = diag.get("conflict_code") or ""
            box = layout.box()
            box.alert = True
            if conflict_code == "project_mismatch":
                header = "目标工程不匹配"
            elif conflict_code == "revision_stale":
                header = "Blockbench 工程已变更"
            elif conflict_code == "bad_request":
                header = "同步被拒绝"
            elif state == "retrying":
                header = f"同步失败，等待重试（第 {diag.get('retry_attempt', 1)} 次）"
            elif not scene.blockblend_enabled:
                header = "上次错误（自动同步已暂停）"
            else:
                header = "同步出错"
            box.label(text=header, icon='ERROR')
            _draw_wrapped_labels(box, scene.blockblend_last_error)
            if conflict_code in ("project_mismatch", "revision_stale"):
                act = box.column(align=True)
                act.operator("blockblend.pull", text="重新拉取当前工程", icon='IMPORT')
                op = act.operator("blockblend.push", text="强制同步并重新绑定", icon='EXPORT')
                op.force_rebind = True
            else:
                act = box.row(align=True)
                act.operator("blockblend.push", text="立即重试", icon='FILE_REFRESH')
                act.operator("blockblend.clear_error", text="清除", icon='X')
        elif scene.blockblend_last_sync:
            layout.label(text=f"上次同步 {scene.blockblend_last_sync}", icon='CHECKMARK')
        if scene.blockblend_anim_warning:
            layout.label(text=scene.blockblend_anim_warning, icon='INFO')

        box = layout.box()
        box.label(text="手动对齐", icon='FILE_REFRESH')
        box.operator("blockblend.push", text="完整推送到 Blockbench", icon='EXPORT')
        box.operator("blockblend.anim_import", text="仅从 Blockbench 导入动画", icon='IMPORT')
        box.label(text="同一动画会更新本地内容", icon='INFO')
        box = layout.box()
        replace = bool(getattr(scene, "blockblend_replace_on_pull", False))
        box.operator("blockblend.pull",
                     text="拉取并替换当前模型" if replace else "另导入一套模型与动画",
                     icon='IMPORT')
        box.label(
            text="导入成功后将替换当前活动模型" if replace else "会新增对象，不替换当前模型",
            icon='INFO',
        )


class BlockBlendStartOperator(bpy.types.Operator):
    bl_idname = "blockblend.start"
    bl_label = "开启"
    bl_description = ("开启核心同步：立即推送一次全量快照，之后编辑确认后"
                      "增量推送（几何+动画关键帧，插帧自动推；按 H 隐藏/"
                      "显示自动同步可见性）。已开启时点击 = 手动对齐")

    def execute(self, context):
        scene = context.scene
        was = scene.blockblend_enabled
        scene.blockblend_enabled = True  # 首次开启：update 回调触发推送
        if was:
            # 已开启：手动重推（对齐 Blockbench 端状态）
            from . import watcher
            watcher.sync_now()
        return {'FINISHED'}


class BlockBlendClearErrorOperator(bpy.types.Operator):
    bl_idname = "blockblend.clear_error"
    bl_label = "清除错误提示"
    bl_description = "清除面板显示的最近一次同步错误与冲突提示"

    def execute(self, context):
        scene = context.scene
        for attr in ("blockblend_last_error", "blockblend_conflict_code",
                     "blockblend_conflict_detail"):
            if hasattr(scene, attr):
                setattr(scene, attr, "")
        return {'FINISHED'}


class BlockBlendStopOperator(bpy.types.Operator):
    bl_idname = "blockblend.stop"
    bl_label = "停止"
    bl_description = "停止核心同步：取消排队推送与重试，不再响应场景变更；BB→BL 手动拉取与手动推送不受影响"

    def execute(self, context):
        scene = context.scene
        scene.blockblend_enabled = False
        from . import watcher
        watcher.stop()
        return {'FINISHED'}


class BlockBlendPullOperator(_ChunkedImportMixin, bpy.types.Operator):
    bl_idname = "blockblend.pull"
    bl_label = "导入模型与动画"
    bl_description = ("从 Blockbench 一次导入模型、贴图和动画，并开启确认后自动同步。"
                      "默认新增一套对象，也可勾选替换当前活动模型。导入期间可取消："
                      "UI 不卡死，ESC 取消")
    bl_options = {'REGISTER', 'UNDO'}

    _op_label = "拉取导入"
    _port = 32456
    _was_enabled = False
    _staged_old_model = None

    def invoke(self, context, event):
        scene = context.scene
        prefs = _prefs()
        self._port = prefs.blockblend_port if prefs is not None else 32456
        self._was_enabled = scene.blockblend_enabled
        scene.blockblend_status = "拉取中…"
        scene.blockblend_last_error = ""
        self._job = None
        self._failed = False
        self._suspended = False
        self._payload = None
        self._staged_old_model = None
        # 网络 + JSON 解析在后台线程（纯 IO，不碰 bpy）；导入分块在主线程
        from .client import SyncClient
        self._start_fetch_thread(SyncClient.shared(self._port).get_snapshot)
        return self._start_modal(context, "BlockBlend: 拉取快照…（ESC 取消）")

    def _start_job(self, context):
        payload, error = self._fetch_result.get()
        if payload is None:
            self._fail(context, f"拉取失败: {error}", status="未连接")
            return
        try:
            from .loader import payload_to_geometry
            from .jsonimport import GeometryImport
            geometry = payload_to_geometry(payload)
            # 替换模式先暂隐旧模型，待导入成功后再删除；ESC 取消/异常时无损恢复
            if getattr(context.scene, "blockblend_replace_on_pull", False):
                old_arm = _mcblend_arm(context.scene)
                if old_arm is not None:
                    self._staged_old_model = _stage_old_model(context.scene, old_arm)
            from . import watcher
            watcher.suspend()
            self._suspended = True
            self._payload = payload
            self._job = GeometryImport(context.scene, geometry,
                                       with_armature=True,
                                       textures=payload.get("textures"),
                                       animations=payload.get("animations"),
                                       active_animation_id=payload.get("active_animation_id"),
                                       playing_animation_ids=payload.get("playing_animation_ids"),
                                       timeline_time=payload.get("timeline_time"),
                                       molang_variables=payload.get("molang_variables"))
        except Exception as e:
            _restore_staged_model(self._staged_old_model)
            self._staged_old_model = None
            self._fail(context, f"拉取导入失败: {e}")

    def _abort(self, context, msg):
        _restore_staged_model(self._staged_old_model)
        self._staged_old_model = None
        super()._abort(context, msg)

    def _finish(self, context):
        # 拉取成功：确保同步开启（拉取后编辑立即可见；已开启则维持原状态）。
        # 首次从关闭开启时抑制 enabled 回调的 sync_now（拉取内容 = BB 内容，
        # 无需立即推回）；force ack 把基线推进到拉取结果，防抖不回声。
        scene = context.scene
        if self._staged_old_model is not None:
            _finalize_staged_model(scene, self._staged_old_model)
            self._staged_old_model = None
        for attr in ("blockblend_anim_warning", "blockblend_conflict_code",
                     "blockblend_conflict_detail"):
            if hasattr(scene, attr):
                try:
                    setattr(scene, attr, "")
                except Exception:
                    pass
        try:
            from . import watcher
            if hasattr(watcher, "bind_project_from_payload"):
                watcher.bind_project_from_payload(scene, self._payload)
            if not self._was_enabled:
                watcher._suppress_next_sync = True
                scene.blockblend_enabled = True
            watcher.ack_fingerprint(self._payload, force=True)
            if hasattr(watcher, "update_live_subscription"):
                watcher.update_live_subscription(scene, self._payload)
        except Exception:
            import traceback
            traceback.print_exc()
        super()._finish(context)


class BlockBlendPushOperator(bpy.types.Operator):
    bl_idname = "blockblend.push"
    bl_label = "推送到 Blockbench"
    bl_description = ("把当前几何+动画关键帧作为数据推到 Blockbench（不等防抖、"
                      "不依赖核心同步开关）。与「同步到 Blender」配对："
                      "那是 BB→BL 拉取，这是 BL→BB 推送")
    bl_options = {'REGISTER'}

    force_rebind: bpy.props.BoolProperty(
        name="强制重新绑定", default=False, options={'HIDDEN'})

    def execute(self, context):
        from . import watcher
        if watcher._suspend_depth:
            self.report({'WARNING'}, "导入进行中，已取消推送（避免半成品覆盖 Blockbench）")
            return {'CANCELLED'}
        if getattr(self, "force_rebind", False):
            watcher.sync_now(manual=True, full=True, force_rebind=True)
        else:
            watcher.sync_now(manual=True, full=True)
        self.report({'INFO'}, "已开始推送，结果见状态框")
        return {'FINISHED'}


class BlockBlendImportJsonOperator(_ChunkedImportMixin, bpy.types.Operator):
    bl_idname = "blockblend.import_json"
    bl_label = "导入 JSON 模型"
    bl_description = ("从 .bbmodel / Bedrock geometry json 导入模型到 Blender"
                      "（离线纯导入，不开启实时同步；跟 mcblend 一致：keep-transform"
                      " + armature 骨骼）。modal 分块导入：UI 不卡死，ESC 取消。"
                      "入口：File > Import > BlockBlend 或 N 面板")
    # UNDO：modal 算子完成时 Blender 自动推一个撤销步（整个导入一步撤回）
    bl_options = {'REGISTER', 'UNDO'}

    filepath: bpy.props.StringProperty(subtype='FILE_PATH')
    texture: bpy.props.StringProperty(name="可选 PNG", subtype='FILE_PATH', options={'SKIP_SAVE'})
    _op_label = "JSON 导入"

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        scene = context.scene
        if not self.filepath:
            scene.blockblend_last_error = "导入失败: 未选择文件"
            self.report({'ERROR'}, "导入失败: 未选择文件")
            return {'CANCELLED'}
        # JSON 导入是离线操作（mcblend 语义，对象不参与同步）：与实时同步
        # 互斥，若已开启先停止（现行为）。
        self._stopped_note = ""
        if scene.blockblend_enabled:
            from . import watcher
            watcher.stop()
            scene.blockblend_enabled = False
            self._stopped_note = "；已停止同步"
        scene.blockblend_status = "导入中…"
        scene.blockblend_last_error = ""
        self._job = None
        self._failed = False
        self._suspended = False
        self._payload = None
        # 文件读取 + JSON 解析在后台线程（纯 IO，不碰 bpy）；导入分块在主线程
        from .asset_io import load_model
        path = bpy.path.abspath(self.filepath)
        texture = bpy.path.abspath(self.texture) if self.texture else None
        self._start_fetch_thread(lambda: (load_model(path, texture), ""))
        return self._start_modal(context, "BlockBlend: 解析模型文件…（ESC 取消）")

    def _start_job(self, context):
        geometry, error = self._fetch_result.get()
        if geometry is None:
            self._fail(context, f"导入失败: {error}")
            return
        try:
            from .jsonimport import GeometryImport
            self._job = GeometryImport(context.scene, geometry,
                                       with_armature=True)
        except Exception as e:
            self._fail(context, f"导入失败: {e}")


class BlockBlendExportGeometryOperator(bpy.types.Operator):
    bl_idname = "blockblend.export_geometry"
    bl_label = "导出基岩版 Poly Mesh"
    bl_description = "将当前骨架、cube 和 Poly Mesh（包含 UV）导出为 MesHY 兼容的 Bedrock geometry JSON"
    bl_options = {'REGISTER'}

    filepath: bpy.props.StringProperty(subtype='FILE_PATH')
    filename_ext = ".geo.json"

    def invoke(self, context, event):
        self.filepath = f"{context.scene.name}.geo.json"
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        if not self.filepath:
            self.report({'ERROR'}, "请先选择导出文件")
            return {'CANCELLED'}
        try:
            import json
            import re
            from .serialize_mc import serialize_mc_scene
            from .loader import payload_to_bedrock_geometry
            payload = serialize_mc_scene(context.scene, scale=_scale())
            if not payload.get("meshes"):
                self.report({'ERROR'}, "当前同步骨架没有 Poly Mesh")
                return {'CANCELLED'}
            name = re.sub(r'[^a-z0-9_.-]+', '_', context.scene.name.lower())
            geometry = payload_to_bedrock_geometry(payload, f"geometry.{name}")
            with open(self.filepath, "w", encoding="utf-8") as stream:
                json.dump(geometry, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
        except (OSError, ValueError, TypeError) as exc:
            self.report({'ERROR'}, f"导出失败: {exc}")
            return {'CANCELLED'}
        self.report({'INFO'}, "已导出 Bedrock Poly Mesh（含逐角 UV）")
        return {'FINISHED'}


class BlockBlendSnapOperator(bpy.types.Operator):
    bl_idname = "blockblend.snap_grid"
    bl_label = "一次性对齐位置与尺寸"
    bl_description = ("把选中对象（未选中则全场景 mesh）的位置与尺寸吸附到 "
                      "Bedrock 像素网格（步长 1/缩放系数），消除小数尺寸")
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        scene = context.scene
        scale = _scale()
        if scale <= 0.0:
            self.report({'ERROR'}, "缩放系数必须大于 0（偏好设置 > BlockBlend）")
            return {'CANCELLED'}

        selected = [o for o in (context.selected_objects or ())
                    if getattr(o, "type", None) == 'MESH']
        targets = selected or list(_mesh_objects(scene))

        changed = 0
        bone_tail_fn = None
        try:
            from . import serialize_mc
            bone_tail_fn = getattr(serialize_mc, "bone_tail_offset", None)
        except Exception:
            bone_tail_fn = None
        for obj in targets:
            before = (tuple(obj.location), tuple(obj.dimensions))
            loc = list(obj.location)
            # mcblend BONE-parented cube 的 location.y 含 -tail_offset（默认 -0.3 = -4.8px），
            # 直接吸附会令 BB 端偏离 0.2px；需先补回 tail 再吸附并还原。
            tail = 0.0
            if (getattr(obj, "parent_type", None) == 'BONE'
                    and getattr(obj, "parent", None) is not None
                    and hasattr(obj, "get")
                    and obj.get("blockblend_bb") is not None):
                if callable(bone_tail_fn):
                    try:
                        tail = float(bone_tail_fn(
                            obj.parent, getattr(obj, "parent_bone", "") or ""))
                    except Exception:
                        tail = 0.3
                else:
                    tail = 0.3
            snapped_loc = [
                coord.snap_value(loc[0], scale),
                coord.snap_value(loc[1] + tail, scale) - tail,
                coord.snap_value(loc[2], scale),
            ]
            obj.location = snapped_loc
            dims = list(obj.dimensions)
            snapped = [coord.snap_value(d, scale) for d in dims]
            for i in range(3):
                # 吸附到 0 会把对象压成一个面（scale 归零后再也吸不回来），
                # 这类分量保持原值——用户要的是对齐不是销毁
                if snapped[i] <= 0.0 < dims[i]:
                    snapped[i] = dims[i]
            obj.dimensions = snapped
            if (tuple(obj.location), tuple(obj.dimensions)) != before:
                changed += 1

        scope = "选中" if selected else "全场景"
        self.report({'INFO'},
                    f"已吸附{scope} {changed}/{len(targets)} 个对象到 1/{scale:g} 网格")
        return {'FINISHED'}


class BlockBlendInflateOperator(bpy.types.Operator):
    bl_idname = "blockblend.set_inflate"
    bl_label = "设置 inflate"
    bl_description = ("设置选中 cube 的 Bedrock inflate（沿法线整体外扩的像素数，"
                      "做盔甲层/外套层用）；存对象自定义属性，随 .blend 保存")
    bl_options = {'REGISTER', 'UNDO'}

    # 类内注解声明（运行时赋值读回 _PropertyDeferred 不生效，与
    # AddonPreferences 同一条硬边界）
    value: bpy.props.FloatProperty(
        name="inflate", description="外扩像素数（可为负 = 内缩）",
        default=0.0, soft_min=-16.0, soft_max=16.0)

    def invoke(self, context, event):
        obj = getattr(context, "object", None)
        if obj is not None:
            self.value = _cube_inflate_value(obj)
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        selected = [o for o in (context.selected_objects or ())
                    if getattr(o, "type", None) == 'MESH']
        if not selected:
            obj = getattr(context, "object", None)
            selected = [obj] if obj is not None and getattr(obj, "type", None) == 'MESH' else []
        if not selected:
            self.report({'ERROR'}, "请先选中至少一个 mesh 对象")
            return {'CANCELLED'}
        for obj in selected:
            _set_cube_inflate_value(obj, float(self.value))
        # 自定义属性写入不触发 Blender depsgraph：显式走确认同步入口
        scene = getattr(context, "scene", None)
        if scene is not None and getattr(scene, "blockblend_enabled", False):
            try:
                from . import watcher
                watcher._request_sync()
            except Exception:
                pass
        self.report({'INFO'}, f"{len(selected)} 个 cube 的 inflate = {self.value:g} px")
        return {'FINISHED'}



# ── 动画管理（动作库，2026-09-06）────────────────────────────
# 见 docs/specs/2026-09-06 动画管理（v2）：库里有哪些动画/顺序/loop/来源的
# 注册表 = mcblend armature 上的 blockblend_anims（animlib.entries）；内容
# action 是每条动画的载体。动作库逻辑在 animlib（纯、可 offline 测），这里
# 只是薄算子 + 面板。

def _sync_action_now(action, context):
    """手动推送动画元数据更新（整库由 serialize_mc 序列化，无需临时切 active action）。"""
    from . import watcher
    if not context.scene.blockblend_enabled or watcher._suspend_depth:
        return
    try:
        watcher.sync_now(manual=True)
    except Exception:
        pass


def _notify_anim_active(context):
    """当前动画变了 → 通知 BB 设成当前(Animation.select)。"""
    from . import animlib, watcher
    if not context.scene.blockblend_enabled:
        return
    arm = _mcblend_arm(context.scene)
    cur = animlib.current_action(arm) if arm else None
    if cur is None:
        return
    aid = animlib._g(cur, "blockblend_id")
    if aid:
        watcher._send_anim_active(str(aid))


def _anim_registry(arm) -> list:
    """arm 动作库注册表(blockblend_anims)：缺省先迁移旧动作库再返回。

    2026-09-06 v2 起库的身份=注册表(列表序=BB 序)。面板绘制/操作前调用，
    旧文件第一次进入时把 bpy.data.actions 里带 blockblend_id 的动画迁进
    注册表,之后一律只动注册表(新建即末尾追加、删除显式)。
    """
    import bpy as _b
    from . import animlib
    if arm is None:
        return []
    try:
        animlib.ensure_entries(arm, _b.data.actions)
        return animlib.entries(arm)
    except Exception:
        return []


def _sync_now_guarded(context):
    """非当前场景的手动推（删除动画后让增量 diff 产出 deleted）。"""
    from . import watcher
    if not context.scene.blockblend_enabled or watcher._suspend_depth:
        return
    try:
        watcher.sync_now(manual=True)
    except Exception:
        pass


_LOOP_TEXTS = {"once": "单次", "loop": "循环", "hold": "保持"}


def _cube_metadata(obj):
    return obj.get("blockblend_bb") if getattr(obj, "type", None) == 'MESH' else None


def _draw_texture_sides(layout, obj):
    from .cube_render import SIDES
    mat = getattr(obj, 'active_material', None)
    if mat and mat.node_tree and any(node.type == 'TEX_IMAGE' and node.image
                                     for node in mat.node_tree.nodes):
        front = mat.get(SIDES) == 'front'
        row = layout.row(align=True)
        row.label(text='贴图面向')
        for mode, text in [('double', '双面'), ('front', '仅正面')]:
            row.operator('blockblend.texture_sides', text=text,
                         depress=(mode == 'front') == front).mode = mode


class BlockBlendModelLighting(bpy.types.Operator):
    bl_idname = 'blockblend.model_lighting'
    bl_label = '切换模型光照'
    bl_description = ('为当前模型的贴图材质使用 Blockbench 默认光照并将场景颜色变换切到 Standard，'
                      '或恢复场景光照和原颜色变换。请在材质预览或渲染模式下查看')
    bl_options = {'REGISTER', 'UNDO'}

    enable: bpy.props.BoolProperty(name='Blockbench 光照', default=True)

    def execute(self, context):
        from .preview_material import set_lighting
        arm = _mcblend_arm(context.scene)
        if not arm:
            return {'CANCELLED'}
        count = set_lighting(context.scene, arm, self.enable)
        if not count:
            self.report({'INFO'}, '没有可切换的原生贴图材质')
        else:
            self.report({'INFO'}, f'已切换 {count} 个材质，请在材质预览或渲染模式查看')
        return {'FINISHED'}


class BlockBlendTextureSides(bpy.types.Operator):
    bl_idname = 'blockblend.texture_sides'
    bl_label = '设置贴图面向'
    bl_description = ('修改共用当前贴图材质的所有方块。仅正面会显示负尺寸反向外壳，'
                      '请在材质预览或渲染模式下查看')
    bl_options = {'REGISTER', 'UNDO'}

    mode: bpy.props.EnumProperty(items=[('double', '双面', ''), ('front', '仅正面', '')])

    @classmethod
    def poll(cls, context):
        obj = context.object
        return (_cube_metadata(obj) is not None and obj.mode == 'OBJECT'
                and obj.active_material is not None and obj.active_material.node_tree is not None)

    def execute(self, context):
        from . import cube_render
        mat = context.object.active_material
        try:
            changed = cube_render.change_sides(bpy.data.objects, mat, self.mode)
        except ValueError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        if not changed:
            self.report({'ERROR'}, '当前材质使用自定义节点，已保留原有连接')
            return {'CANCELLED'}
        return {'FINISHED'}


class BLOCKBLEND_PT_object_cube(bpy.types.Panel):
    bl_label = "BlockBlend"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = 'object'

    @classmethod
    def poll(cls, context):
        return _cube_metadata(getattr(context, "object", None)) is not None

    def draw(self, context):
        obj = context.object
        meta = _cube_metadata(obj)
        if meta.get("type") == "mesh":
            self.layout.prop(obj, "blockblend_mesh_shading")
        else:
            self.layout.prop(obj, "blockblend_cube_inflate")
            self.layout.prop(obj, "blockblend_cube_mirror")
            _draw_texture_sides(self.layout, obj)


class BLOCKBLEND_PT_bone_props(bpy.types.Panel):
    bl_label = "BlockBlend 骨骼组"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = 'bone'

    @classmethod
    def poll(cls, context):
        arm = getattr(context, "object", None)
        return (getattr(context, "bone", None) is not None
                and getattr(arm, "type", None) == 'ARMATURE'
                and arm.get("blockblend_bb_bones") is not None)

    def draw(self, context):
        bone = context.bone
        self.layout.prop(bone, "blockblend_group_hidden")
        stored = context.object.get("blockblend_bb_bones", {}).get(bone.name, {})
        for key, label in (("pivot", "Pivot (px)"), ("rotation", "Rotation (°)")):
            value = stored.get(key)
            if value is not None:
                self.layout.label(text=f"{label}  " + ", ".join(map(str, value)))


def _action_editor_mode(context):
    from . import native_export
    return (getattr(getattr(context, "space_data", None), "mode", None) == 'ACTION'
            and native_export.target(context) is None)


def _split_editor(context, *, vertical=False, factor=.44):
    """Split the invoking area, returning the new right or lower region."""
    area = context.area
    original = set(context.screen.areas)
    if not bpy.ops.screen.area_split.poll():
        return None
    bpy.ops.screen.area_split(direction='VERTICAL' if vertical else 'HORIZONTAL', factor=factor)
    new_area = next((a for a in context.screen.areas if a not in original), None)
    if new_area:
        return (max((area, new_area), key=lambda a: a.x) if vertical else
                min((area, new_area), key=lambda a: a.y))


def _frame_editor(window, area, operator, is_current):
    """Wait for Blender to lay out the window region before framing content."""
    if bpy.app.background:
        return

    def fit():
        try:
            if not is_current(area):
                return
            region = next(r for r in area.regions if r.type == 'WINDOW')
            with bpy.context.temp_override(window=window, area=area, region=region):
                if operator.poll():
                    operator()
        except (StopIteration, ReferenceError, RuntimeError):
            return
    bpy.app.timers.register(fit, first_interval=.15)


def draw_action_header(self, context):
    from . import animlib
    if not _action_editor_mode(context):
        return
    arm = _mcblend_arm(context.scene)
    if arm is None:
        return
    entry, _ = animlib.current(arm)
    row = self.layout.row(align=True)
    row.operator("blockblend.anim_find", text="", icon='VIEWZOOM')
    if entry is not None:
        row.operator("blockblend.anim_loop", text=_LOOP_TEXTS[entry["loop"]]).anim_id = entry["id"]


class BlockBlendActionRangeOperator(bpy.types.Operator):
    bl_idname = "blockblend.anim_range"
    bl_label = "从场景对齐动作范围"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        from . import animlib, props
        scene = context.scene
        arm = _mcblend_arm(scene)
        action = animlib.current_action(arm)
        if action is None:
            return {'CANCELLED'}
        action.use_frame_range = True
        # Blender clamps each endpoint against the other.
        action.frame_start = min(action.frame_end, scene.frame_start)
        action.frame_end = scene.frame_end
        action.frame_start = scene.frame_start
        animlib.reconcile_native_actions(bpy.data, arm, scene)
        props.request_sync(scene, animation=True)
        return {'FINISHED'}


def _draw_action_panel(layout, context):
    from . import animlib, molang_ui, props
    scene = context.scene
    entry, action = animlib.current(_mcblend_arm(scene))
    if entry is None:
        layout.label(text="按 I 插入关键帧或选择动作", icon='INFO')
        return
    layout.prop(scene, "blockblend_anim_loop", expand=True)
    layout.prop(action, "blockblend_export_group")
    layout.operator("blockblend.anim_range", icon='PREVIEW_RANGE')
    for field in props._ANIM_MOLANG_PROPS:
        layout.prop(scene, f"blockblend_anim_{field}")
    molang_ui.draw_keyframe_controls(layout.box(), context)


class BLOCKBLEND_PT_action_editor(bpy.types.Panel):
    bl_label = "动画"
    bl_idname = "BLOCKBLEND_PT_action_editor"
    bl_space_type = 'DOPESHEET_EDITOR'
    bl_region_type = 'UI'
    bl_category = SIDEBAR_CATEGORY

    @classmethod
    def poll(cls, context):
        if getattr(context.space_data, 'mode', None) != 'ACTION':
            return False
        arm = _animation_rig(context)
        return arm is not None and (arm.get('blockblend_bb_bones') is not None
                                    or getattr(arm.animation_data, 'action', None) is not None)

    def draw(self, context):
        arm = _animation_rig(context)
        if arm.get('blockblend_bb_bones') is None:
            # An event can be the first operation that registers a native rig.
            self.layout.label(text=arm.animation_data.action.name, icon='ACTION')
        else:
            _draw_action_panel(self.layout, context)


class BlockBlendAnimUseOperator(bpy.types.Operator):
    """把动作库里某条动画设为当前编辑（切 armature active action + 恢复帧长）。"""
    bl_idname = "blockblend.anim_use"
    bl_label = "设为当前编辑动画"
    bl_options = {'REGISTER', 'UNDO'}
    anim_id: bpy.props.StringProperty()

    def execute(self, context):
        from . import animlib, watcher
        arm = _mcblend_arm(context.scene)
        if arm is None:
            self.report({'ERROR'}, "无 blockblend armature")
            return {'CANCELLED'}
        e = animlib.entry_for_id(arm, self.anim_id)
        if e is None:
            self.report({'ERROR'}, f"找不到动画 id={self.anim_id}")
            return {'CANCELLED'}
        if not animlib.activate(context.scene, arm, e["id"]):
            self.report({'ERROR'}, f"激活动画失败（无内容 action）: {e['name']}")
            return {'CANCELLED'}
        if hasattr(watcher, "note_action_activated"):
            watcher.note_action_activated(context.scene, arm)
        _notify_anim_active(context)
        self.report({'INFO'}, f"当前编辑动画: {e['name']}")
        return {'FINISHED'}


class BlockBlendAnimLoopOperator(bpy.types.Operator):
    """轮换动画 loop：once→loop→hold→once。当前动画改完即推给 BB。"""
    bl_idname = "blockblend.anim_loop"
    bl_label = "循环形式"
    bl_options = {'REGISTER', 'UNDO'}
    anim_id: bpy.props.StringProperty()

    def execute(self, context):
        import bpy as _b
        from . import animlib
        arm = _mcblend_arm(context.scene)
        if arm is None:
            self.report({'ERROR'}, "无 blockblend armature")
            return {'CANCELLED'}
        lp = animlib.cycle_entry_loop(arm, self.anim_id, _b.data)
        if lp is None:
            self.report({'ERROR'}, "找不到动画")
            return {'CANCELLED'}
        e = animlib.entry_for_id(arm, self.anim_id)
        a = animlib.entry_action(_b.data, e) if e is not None else None
        if a is not None:
            _sync_action_now(a, context)
        self.report({'INFO'}, f"{(e or {}).get('name', '?')} loop -> {lp}")
        return {'FINISHED'}


class BlockBlendAnimNewOperator(bpy.types.Operator):
    """新建一条动画（动作库新 action），设为当前编辑。"""
    bl_idname = "blockblend.anim_new"
    bl_label = "新建基岩版动作并设置分组和时长"
    bl_options = {'REGISTER', 'UNDO'}

    name: bpy.props.StringProperty(name="动作名称", default="animation.idle", options={'SKIP_SAVE'})
    group: bpy.props.StringProperty(name="导出分组", default="default", options={'SKIP_SAVE'})
    loop: bpy.props.EnumProperty(name="播放方式", items=[
        (key, text, "") for key, text in _LOOP_TEXTS.items()], default="once")
    duration_mode: bpy.props.EnumProperty(name="时长", items=[
        ('SECONDS', "秒", ""), ('FRAMES', "帧", ""), ('SCENE', "跟随场景", "")])
    seconds: bpy.props.FloatProperty(name="时长（秒）", default=1, min=0, precision=4)
    frames: bpy.props.IntProperty(name="帧间隔", default=24, min=1, max=1048573)

    def invoke(self, context, event):
        from . import animlib
        action = animlib.current_action(_mcblend_arm(context.scene))
        if action:
            self.group = action.blockblend_export_group
            prefix, sep, _ = action.name.rpartition(".")
            self.name = (prefix + sep if sep else "animation.") + "new"
        self.frames = round(coord.effective_fps(context.scene))
        return context.window_manager.invoke_props_dialog(self, width=380)

    def _end(self, scene):
        if self.duration_mode == 'SCENE':
            return scene.frame_end
        if self.duration_mode == 'FRAMES':
            return 1 + self.frames
        return 1 + self.seconds * coord.effective_fps(scene)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "name")
        layout.prop(self, "group")
        layout.prop(self, "loop", expand=True)
        layout.separator()
        layout.prop(self, "duration_mode", expand=True)
        if self.duration_mode != 'SCENE':
            layout.prop(self, "seconds" if self.duration_mode == 'SECONDS' else "frames")
        end = self._end(context.scene)
        fps = coord.effective_fps(context.scene)
        layout.label(text=f"第 1 → {end:g} 帧    ·    {(end - 1) / fps:.4g} 秒    ·    {fps:g} FPS",
                     icon='TIME')
        if bpy.data.actions.get(self.name.strip()):
            layout.label(text="名称已存在，Blender 将自动添加编号", icon='INFO')

    def execute(self, context):
        from . import animlib
        scene = context.scene
        arm = _mcblend_arm(scene)
        if arm is None:
            self.report({'ERROR'}, "请先选择 BlockBlend 骨架")
            return {'CANCELLED'}
        name, group = self.name.strip(), self.group.strip() or "default"
        end = self._end(scene)
        if not name or not 1 <= end <= 1048574:
            self.report({'ERROR'}, "请输入动作名称，结束帧须在 1 到 1048574 之间")
            return {'CANCELLED'}
        if group in (".", "..") or any(c in group for c in '/\\:*?"<>|'):
            self.report({'ERROR'}, "导出分组须为有效文件名")
            return {'CANCELLED'}
        _anim_registry(arm)
        action = bpy.data.actions.new(name)
        action.blockblend_export_group = group
        manual = self.duration_mode != 'SCENE'
        if manual:
            action.use_frame_range = True
            action.frame_end = end
            action.frame_start = 1
        e = animlib.add_entry(bpy.data, arm, action=action, loop=self.loop,
                              frame_start=1 if manual else scene.frame_start, frame_end=round(end))
        if not animlib.activate(scene, arm, e["id"]):
            animlib.remove_entry(bpy.data, arm, e["id"])
            self.report({'ERROR'}, "新建动画激活失败")
            return {'CANCELLED'}
        scene.frame_set(scene.frame_start)
        # 立即手动推一次，等 /sync 确认 ACK 后再发 /anim-active，避免 BB 侧尚未建好动画
        from . import watcher
        if hasattr(watcher, "note_action_activated"):
            watcher.note_action_activated(context.scene, arm)
        if context.scene.blockblend_enabled and not watcher._suspend_depth:
            watcher.sync_now(manual=True, post_anim_active=str(e["id"]))
        self.report({'INFO'}, f"新建动画: {e['name']}")
        return {'FINISHED'}


class BlockBlendAnimDupOperator(bpy.types.Operator):
    """复制当前动画（含关键帧）为新动画并设为当前。"""
    bl_idname = "blockblend.anim_dup"
    bl_label = "复制动画"
    bl_options = {'REGISTER', 'UNDO', 'INTERNAL'}
    anim_id: bpy.props.StringProperty()

    def execute(self, context):
        import bpy as _b
        from . import animlib, watcher
        arm = _mcblend_arm(context.scene)
        if arm is None:
            self.report({'ERROR'}, "无 blockblend armature")
            return {'CANCELLED'}
        if self.anim_id:
            src_e = animlib.entry_for_id(arm, self.anim_id)
        else:
            src_e, _ = animlib.current(arm)
        if src_e is None:
            self.report({'ERROR'}, "无当前动画可复制")
            return {'CANCELLED'}
        src = animlib.entry_action(_b.data, src_e)
        if src is None:
            src = None
        new_a = src.copy() if src is not None else _b.data.actions.new("Animation")
        new_a.name = f"{src_e.get('name') or 'animation'} copy"
        n = animlib.add_entry(
            _b.data, arm, action=new_a,
            name=new_a.name, loop=src_e.get("loop") or "once",
            frame_start=src_e.get("frame_start"),
            frame_end=src_e.get("frame_end"),
            extra={k: src_e.get(k) for k in animlib.ANIM_FIELDS
                   if src_e.get(k)})
        if not animlib.activate(context.scene, arm, n["id"]):
            self.report({'ERROR'}, "复制动画激活失败")
            return {'CANCELLED'}
        if hasattr(watcher, "note_action_activated"):
            watcher.note_action_activated(context.scene, arm)
        if context.scene.blockblend_enabled and not watcher._suspend_depth:
            watcher.sync_now(manual=True, post_anim_active=str(n["id"]))
        self.report({'INFO'}, f"已复制为: {n['name']}")
        return {'FINISHED'}


class BlockBlendAnimRenameOperator(bpy.types.Operator):
    """重命名动画（BB name = action name）。"""
    bl_idname = "blockblend.anim_rename"
    bl_label = "重命名动画"
    bl_options = {'REGISTER', 'UNDO', 'INTERNAL'}
    anim_id: bpy.props.StringProperty()
    new_name: bpy.props.StringProperty(name="新名字")

    def invoke(self, context, event):
        from . import animlib
        arm = _mcblend_arm(context.scene)
        cur_e, cur_a = animlib.current(arm) if arm else (None, None)
        if cur_e is None:
            self.report({'ERROR'}, "无当前动画可改名")
            return {'CANCELLED'}
        self.anim_id = cur_e["id"]
        self.new_name = cur_e.get("name") or (
            getattr(cur_a, "name", "animation") if cur_a is not None
            else "animation")
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        import bpy as _b
        from . import animlib
        arm = _mcblend_arm(context.scene)
        if arm is None or not animlib.set_entry_name(_b.data, arm,
                                                    self.anim_id,
                                                    self.new_name):
            self.report({'ERROR'}, "找不到动画")
            return {'CANCELLED'}
        e = animlib.entry_for_id(arm, self.anim_id)
        a = animlib.entry_action(_b.data, e) if e is not None else None
        if a is not None:
            _sync_action_now(a, context)
        self.report({'INFO'}, f"已改名: {(e or {}).get('name', self.new_name)}")
        return {'FINISHED'}


class BlockBlendAnimDeleteOperator(bpy.types.Operator):
    """删除动画（动作库移除 action；若是当前先摘除）。"""
    bl_idname = "blockblend.anim_delete"
    bl_label = "从模型动作库删除动画"
    bl_options = {'REGISTER', 'UNDO'}
    anim_id: bpy.props.StringProperty()

    def execute(self, context):
        import bpy as _b
        from . import animlib
        arm = _mcblend_arm(context.scene)
        if arm is None:
            self.report({'ERROR'}, "无 blockblend armature")
            return {'CANCELLED'}
        name = ""
        if self.anim_id:
            e = animlib.entry_for_id(arm, self.anim_id)
            if e is not None:
                name = str(e.get("name") or self.anim_id)
        if not animlib.remove_entry(_b.data, arm, self.anim_id):
            self.report({'ERROR'}, "无当前动画可删除")
            return {'CANCELLED'}
        # 删除回推：手动推一次，增量 diff 产出 deleted（该 id 若曾在基线里，
        # BB 端即删；从未同步过的 no-op）。若删的是当前编辑，remove 已摘除，
        # 序列化不含它 → 同样进 deleted。
        _sync_now_guarded(context)
        self.report({'INFO'}, f"已删除动画: {name or self.anim_id}")
        return {'FINISHED'}



class BlockBlendAnimImportOperator(bpy.types.Operator):
    """从 Blockbench 拉取快照，把 BB 已有动画导入 Blender 动作库（不重建几何）。

    受控 BB→BL 一次性（仅动画、仅按钮）：每条 BB 动画 → 带 blockblend_id 的
    action，导入后可点选为当前编辑、改 loop/帧长并随 BL→BB 推回。
    """
    bl_idname = "blockblend.anim_import"
    bl_label = "从 Blockbench 导入动画"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        import bpy as _b
        scene = context.scene
        arm = _mcblend_arm(scene)
        if arm is None:
            self.report({'ERROR'}, "无 blockblend armature（先导入模型）")
            return {'CANCELLED'}
        prefs = _prefs()
        port = prefs.blockblend_port if prefs is not None else 32456
        try:
            from .client import SyncClient
            payload, err = SyncClient.shared(port).get_snapshot()
        except Exception as e:  # noqa: BLE001
            self.report({'ERROR'}, f"拉取失败: {e}")
            return {'CANCELLED'}
        if payload is None:
            self.report({'ERROR'}, f"拉取失败: {err}")
            return {'CANCELLED'}
        anims = payload.get("animations") or []
        if not anims:
            self.report({'WARNING'}, "Blockbench 里没有动画可导入")
            return {'FINISHED'}
        warnings: list = []
        from . import watcher
        watcher.suspend()
        try:
            from .jsonimport import import_animations_into
            n = import_animations_into(scene, _b.data, arm, anims,
                                       warnings=warnings)
            if hasattr(watcher, "bind_project_from_payload"):
                watcher.bind_project_from_payload(scene, payload)
            watcher.ack_fingerprint(payload, force=True)
        except Exception as e:  # noqa: BLE001
            self.report({'ERROR'}, f"导入动画失败: {e}")
            return {'CANCELLED'}
        finally:
            watcher.resume()
        msg = f"已导入 {n} 条动画到动作库"
        if warnings:
            msg += f"；{len(warnings)} 条提示（首条: {warnings[0]}）"
        self.report({'INFO'}, msg)
        return {'FINISHED'}


def _selected_model_bone(context, arm, bones):
    if getattr(context, "object", None) != arm:
        return None
    active = getattr(bones, "active", None)
    if arm.mode == 'EDIT':
        return active if getattr(active, "select", False) else None
    if arm.mode == 'POSE':
        pose_bone = getattr(context, "active_pose_bone", None)
        if pose_bone is not None and (getattr(pose_bone, "select", False)
                                      or getattr(bones.get(pose_bone.name), "select", False)):
            return bones.get(pose_bone.name)
    if active is not None and (getattr(active, "select", False)
                               or getattr(arm.pose.bones.get(active.name), "select", False)):
        return active
    return None


def _bone_pivots(arm, centered):
    from .serialize_mc import _as_dict, _collect_bone_rest
    metadata = _as_dict(arm.get("blockblend_bb_bones")) or {}
    return _collect_bone_rest(arm, metadata, centered)[2]


class BlockBlendAddCubeOperator(bpy.types.Operator):
    bl_idname = "blockblend.add_cube"
    bl_label = "在已导入模型的骨骼下创建方块"
    bl_options = {'REGISTER', 'UNDO', 'INTERNAL'}

    size_x: bpy.props.FloatProperty(name="X (px)", default=4.0, min=0.001)
    size_y: bpy.props.FloatProperty(name="Y (px)", default=4.0, min=0.001)
    size_z: bpy.props.FloatProperty(name="Z (px)", default=4.0, min=0.001)
    name: bpy.props.StringProperty(name="名称", default="cube")

    @classmethod
    def poll(cls, context):
        return _mcblend_arm(context.scene) is not None

    def execute(self, context):
        from . import jsonimport, modeling, props, serialize_mc
        arm = _mcblend_arm(context.scene)
        if arm is None:
            return {'CANCELLED'}
        size = (self.size_x, self.size_y, self.size_z)
        # Managed geometry uses the same Minecraft scale as import and export.
        scale = jsonimport.MINECRAFT_SCALE_FACTOR
        try:
            vertices, faces = modeling.pixel_box(size, scale)
        except ValueError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        bones = serialize_mc._bones_of(arm)
        selected = _selected_model_bone(context, arm, bones)
        target = selected if selected is not None else next(
            (b for b in bones if b.parent is None), next(iter(bones), None))
        if target is None:
            self.report({'ERROR'}, "模型没有可绑定的骨骼")
            return {'CANCELLED'}
        centered = bool(arm.get("blockblend_centered_grid", True))
        pivot = _bone_pivots(arm, centered).get(target.name)
        if pivot is None:
            pivot = serialize_mc._pivot_from_bl(serialize_mc._head(target), centered)
        offset = (0.0, 0.0, 0.0) if selected is not None else coord.to_bl_vec(
            [-v for v in pivot], scale)
        tail = serialize_mc.bone_tail_offset(arm, target.name)

        mesh = bpy.data.meshes.new(self.name)
        mesh.from_pydata(vertices, [], faces)
        mesh.update()
        layer = mesh.uv_layers.new(name="UVMap")
        tex_size = tuple(arm.get('blockblend_texture_size') or (16, 16))
        use_box = min(size) >= 1
        jsonimport._apply_bb_cube_uv(
            mesh, jsonimport._bb_default_uv_for(size, fractional=not use_box), layer, *tex_size)
        obj = bpy.data.objects.new(self.name, mesh)
        context.collection.objects.link(obj)
        obj.parent = arm
        obj.parent_type = 'BONE'
        obj.parent_bone = target.name
        obj.rotation_mode = 'XZY'
        obj.location = (offset[0], offset[1] - tail, offset[2])
        obj.matrix_parent_inverse.identity()
        modeling.assign_cube_id(obj, {
            "size": list(size), "mirror": False, "inflate": 0.0,
            "uv_convention": "blockbench", "texture_size": list(tex_size),
            **({"box_uv": [0, 0]} if use_box else {}),
        })
        serialize_mc.sync_group_visibility(arm, context.scene.objects)
        if context.mode == 'OBJECT' and not obj.hide_get():
            for old in context.selected_objects:
                old.select_set(False)
            obj.select_set(True)
            context.view_layer.objects.active = obj
        props.request_sync(context.scene)
        return {'FINISHED'}


def _mirror_cube(context, source, arm, pivots, plane_x):
    from mathutils import Matrix
    from . import modeling, serialize_mc
    from .jsonimport import MINECRAFT_SCALE_FACTOR

    mesh = source.data.copy()
    for vertex in mesh.vertices:
        vertex.co = modeling.reflected_x(vertex.co)
    mesh.flip_normals()
    mesh.update()

    obj = source.copy()
    obj.data = mesh
    obj.name = modeling.mirrored_name(source.name)
    context.collection.objects.link(obj)
    meta = serialize_mc._as_dict(source["blockblend_bb"])
    meta["mirror"] = not meta.get("mirror", False)
    # Reflected face loops carry their UVs. Keep the per-face metadata on those faces.
    for key in ("uv", "uv_faces"):
        if isinstance(meta.get(key), dict):
            faces = meta[key]
            meta[key] = {{"east": "west", "west": "east"}.get(side, side): val
                         for side, val in faces.items()}
    modeling.assign_cube_id(obj, meta)

    if source.parent == arm and source.parent_type == 'BONE':
        source_bone = source.parent_bone
        other = modeling.mirrored_name(source_bone)
        target_bone = other if other in pivots else source_bone
        obj.parent_bone = target_bone
        old_tail = serialize_mc.bone_tail_offset(arm, source_bone)
        new_tail = serialize_mc.bone_tail_offset(arm, target_bone)
        source_pivot = pivots.get(source_bone, (0.0, 0.0, 0.0))
        target_pivot = pivots.get(target_bone, source_pivot)
        pivot_delta = (2 * plane_x - source_pivot[0] - target_pivot[0],
                       source_pivot[1] - target_pivot[1],
                       source_pivot[2] - target_pivot[2])
        translation = coord.to_bl_vec(pivot_delta, MINECRAFT_SCALE_FACTOR)
    else:
        old_tail = new_tail = 0.0
        translation = coord.to_bl_vec((2 * plane_x, 0.0, 0.0), MINECRAFT_SCALE_FACTOR)
        # Unparented cubes also serialize in armature space.
        obj.parent = arm
        obj.parent_type = 'OBJECT'

    euler = (source.rotation_euler if source.rotation_mode == 'XZY'
             else source.matrix_basis.to_quaternion().to_euler('XZY'))
    obj.rotation_mode = 'XZY'
    obj.rotation_euler = modeling.reflected_rotation(euler)
    reflection = Matrix.Diagonal((-1.0, 1.0, 1.0, 1.0))
    if source.parent is None:
        parent_inverse = arm.matrix_world.inverted_safe()
    else:
        parent_inverse = source.matrix_parent_inverse
    shift = (translation[0], translation[1] + old_tail - new_tail, translation[2])
    loc = modeling.reflected_x(source.location)
    if parent_inverse.is_identity:
        obj.location = tuple(a + b for a, b in zip(loc, shift))
        obj.matrix_parent_inverse.identity()
    else:
        obj.location = loc
        obj.matrix_parent_inverse = Matrix.Translation(shift) @ reflection @ parent_inverse @ reflection
    return obj


class BlockBlendMirrorSelectedOperator(bpy.types.Operator):
    bl_idname = "blockblend.mirror_selected"
    bl_label = "X 镜像复制"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return getattr(context, "mode", None) == 'OBJECT' and _mcblend_arm(context.scene) is not None

    def execute(self, context):
        from . import props, serialize_mc
        arm = _mcblend_arm(context.scene)
        if arm is None:
            return {'CANCELLED'}
        sources = [obj for obj in context.selected_objects
                   if _cube_metadata(obj) is not None and _cube_metadata(obj).get("type") != "mesh"
                   and (obj.parent is None or obj.parent == arm)]
        if not sources:
            self.report({'WARNING'}, "请选择当前模型的方块")
            return {'CANCELLED'}
        centered = bool(arm.get("blockblend_centered_grid", True))
        pivots = _bone_pivots(arm, centered)
        copies = [_mirror_cube(context, obj, arm, pivots, 0.0 if centered else 8.0)
                  for obj in sources]
        for obj in sources:
            obj.select_set(False)
        serialize_mc.sync_group_visibility(arm, context.scene.objects)
        visible = [obj for obj in copies if not obj.hide_get()]
        for obj in visible:
            obj.select_set(True)
        if visible:
            context.view_layer.objects.active = visible[-1]
        serialize_mc.clear_size_cache()
        props.request_sync(context.scene)
        return {'FINISHED'}


class BlockBlendImportAnimation(_ChunkedImportMixin, bpy.types.Operator):
    bl_idname = "blockblend.import_animation"
    bl_label = "BlockBlend Bedrock Animation (.animation.json)"
    bl_options = {'REGISTER', 'UNDO'}
    filepath: bpy.props.StringProperty(subtype='FILE_PATH')
    _op_label = "动画导入"

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        from . import watcher
        self._arm = _animation_rig(context)
        if self._arm is None:
            self.report({'ERROR'}, "请先选择骨架")
            return {'CANCELLED'}
        path = bpy.path.abspath(self.filepath)
        self._failed, self._job = False, None
        watcher.suspend()
        self._suspended = True
        from .exporter_anim import parse_file
        self._start_fetch_thread(lambda: (parse_file(path), ""))
        return self._start_modal(context, "BlockBlend: 解析动画文件…")

    def _start_job(self, context):
        from .exporter_anim import AnimationImport
        animations, error = self._fetch_result.get()
        if animations is None:
            self._fail(context, f"动画导入失败: {error}")
            return
        self._job = AnimationImport(context.scene, self._arm, animations)

    def _finish(self, context):
        self._cleanup_modal(context, resume=True)
        if self._job.warnings:
            self.report({'WARNING'}, self._job.warnings[0])
        self.report({'INFO'}, f"已导入 {len(self._job.created)} 条动画")


class BlockBlendAddLocator(bpy.types.Operator):
    bl_idname = "blockblend.add_locator"
    bl_label = "在选中骨骼下新建 Bedrock Locator"
    bl_options = {'REGISTER', 'UNDO'}
    name: bpy.props.StringProperty(name="名称", default="locator")

    def execute(self, context):
        from .jsonimport import create_locator
        arm = _mcblend_arm(context.scene)
        if not arm or arm.mode == 'EDIT' or not arm.data.bones.active:
            self.report({'ERROR'}, "请在姿态模式选中骨骼")
            return {'CANCELLED'}
        create_locator(context.scene, arm, arm.data.bones.active.name, self.name)
        return {'FINISHED'}


def _draw_marker_buttons(layout):
    layout.operator("blockblend.add_marker", text="新建判定框", icon='CUBE').kind = 'hitbox'
    layout.operator("blockblend.add_marker", text="新建刀光轨", icon='EMPTY_AXIS').kind = 'trail'


def _draw_marker(box, obj):
    from . import animlib
    trail = obj["blockblend_type"] == "trail"
    label = "刀光轨" if trail else "攻击判定框"
    active = bool(obj["blockblend_active"])
    box.label(text=f"{label} · {'生效' if active else '未生效'}",
              icon='CHECKBOX_HLT' if active else 'CHECKBOX_DEHLT')
    box.prop(obj, '["blockblend_active"]', text="生效")
    row = box.row(align=True)
    row.operator("blockblend.key_marker", text="插帧开启", icon='KEY_HLT').active = True
    row.operator("blockblend.key_marker", text="插帧关闭", icon='KEY_DEHLT').active = False
    arm = obj.parent
    aid = obj.get("blockblend_action_id")
    current = animlib.current_action(arm)
    if aid:
        entry = animlib.entry_for_id(arm, aid)
        scope = entry["name"] if entry else "动作已丢失"
    else:
        scope = "全部动作"
    box.label(text=f"适用：{scope}", icon='ACTION')
    row = box.row(align=True)
    bind = row.row(align=True)
    bind.enabled = current is not None
    bind.operator("blockblend.bind_marker", text="绑定当前动作").all_actions = False
    row.operator("blockblend.bind_marker", text="全部动作").all_actions = True
    if trail:
        box.prop(obj, "blockblend_trail_axis")
    box.prop(obj, '["blockblend_hit_group"]', text="判定组", placeholder="默认使用动画名")
    box.prop(obj, '["blockblend_damage_mult"]', text="伤害倍率")
    box.prop(obj, '["blockblend_impact_mult"]', text="冲击倍率")
    box.prop(obj, '["blockblend_stop_ticks"]', text="停顿 Tick")
    box.prop(obj, '["blockblend_vfx_tag"]', text="特效标签")


class BlockBlendAddMarker(bpy.types.Operator):
    bl_idname = "blockblend.add_marker"
    bl_label = "新建攻击判定框 / 刀光轨"
    bl_description = "在选中骨骼或骨架根下创建标记，并切换到对象模式编辑"
    bl_options = {'REGISTER', 'UNDO'}
    kind: bpy.props.EnumProperty(name="类型", items=(
        ('hitbox', "攻击判定框", ""), ('trail', "刀光轨", "")))

    @classmethod
    def poll(cls, context):
        return context.mode in {'OBJECT', 'POSE', 'EDIT_ARMATURE'} and _mcblend_arm(context.scene) is not None

    def execute(self, context):
        from . import animlib, exporter_hitbox as hb, serialize_mc
        arm = _mcblend_arm(context.scene)
        obj = context.object
        if context.mode != 'OBJECT' and obj != arm:
            self.report({'ERROR'}, "请先将选中骨架设为活动模型")
            return {'CANCELLED'}
        # Commit edit bones before parenting. EditBone references expire on mode change.
        selected = _selected_model_bone(context, arm, serialize_mc._bones_of(arm))
        bone = selected.name if selected is not None else None
        if obj is not None and obj.parent == arm and obj.parent_type == 'BONE' and hb.is_marker(obj):
            bone = obj.parent_bone
        try:
            if context.mode != 'OBJECT':
                bpy.ops.object.mode_set(mode='OBJECT')
            marker = hb.create_marker(arm, self.kind, bone=bone, action=animlib.current_action(arm))
        except (ValueError, KeyError, RuntimeError) as exc:
            self.report({'ERROR'}, f"新建标记失败：{exc}")
            return {'CANCELLED'}
        for old in context.selected_objects:
            old.select_set(False)
        marker.select_set(True)
        context.view_layer.objects.active = marker
        return {'FINISHED'}


class _MarkerOperator:
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        from . import exporter_hitbox as hb
        return context.object is not None and hb.is_marker(context.object)


class BlockBlendKeyMarker(_MarkerOperator, bpy.types.Operator):
    bl_idname = "blockblend.key_marker"
    bl_label = "在当前帧设置标记生效状态"
    active: bpy.props.BoolProperty(name="生效", default=True)

    def execute(self, context):
        from . import exporter_hitbox as hb
        scene = context.scene
        try:
            hb.key_active(context.object, scene.frame_current + scene.frame_subframe, self.active)
        except (ValueError, RuntimeError) as exc:
            self.report({'ERROR'}, f"插帧失败：{exc}")
            return {'CANCELLED'}
        return {'FINISHED'}


class BlockBlendBindMarker(_MarkerOperator, bpy.types.Operator):
    bl_idname = "blockblend.bind_marker"
    bl_label = "设置标记适用动作"
    all_actions: bpy.props.BoolProperty(name="全部动作")

    def execute(self, context):
        from . import animlib
        obj = context.object
        aid = "" if self.all_actions else animlib.active_id(obj.parent)
        if aid is None:
            self.report({'ERROR'}, "请先在所属骨架上选择动作")
            return {'CANCELLED'}
        obj["blockblend_action_id"] = aid
        return {'FINISHED'}


_PAIRED_EXPORTS = ('current', 'group', 'batch')
_EXPORT_KINDS = (('geo', '模型 .geo.json'), ('current', '当前动作 .animation.json'),
                 ('group', '当前分组 .animation.json'), ('batch', '按分组批量导出'),
                 ('hitbox', '当前动作 .hitbox.json'),
                 ('bbmodel', '完整工程 .bbmodel'), ('png', '贴图 PNG'))


class BlockBlendExport(bpy.types.Operator):
    bl_idname = "blockblend.export_asset"
    bl_label = "导出 / 按上次路径重新导出"
    filepath: bpy.props.StringProperty(subtype='FILE_PATH')
    directory: bpy.props.StringProperty(subtype='DIR_PATH')
    kind: bpy.props.StringProperty(default='geo', options={'HIDDEN'})
    repeat_last: bpy.props.BoolProperty(options={'HIDDEN', 'SKIP_SAVE'})
    group: bpy.props.StringProperty(name="分组", options={'SKIP_SAVE'})
    identifier: bpy.props.StringProperty(name="模型标识", options={'SKIP_SAVE'})

    def _subject(self, context):
        from . import native_export
        if not self.repeat_last and self.kind in native_export.KINDS:
            return native_export.target(context)
        return None

    def draw(self, context):
        if self._subject(context) is not None:
            if self.kind in {'geo', 'bbmodel'}:
                self.layout.prop(self, 'identifier')
            return
        if self.kind == 'group':
            self.layout.prop(self, 'group')
        if self.kind in _PAIRED_EXPORTS:
            self.layout.prop(context.scene, 'blockblend_numeric')
        if self.kind in _PAIRED_EXPORTS or self.kind == 'hitbox':
            arm = _mcblend_arm(context.scene)
            if arm is not None:
                self.layout.prop(arm, 'blockblend_hitbox_fps')
                if self.kind in _PAIRED_EXPORTS:
                    self.layout.prop(arm, 'blockblend_hitbox_dir', placeholder="默认与动画同目录")

    def invoke(self, context, event):
        from . import asset_io, animlib
        subject = self._subject(context)
        arm = subject or _mcblend_arm(context.scene)
        if arm is None:
            self.report({'ERROR'}, "请选择立方体或骨架")
            return {'CANCELLED'}
        previous = None if subject else arm.get("blockblend_path_" + self.kind)
        if self.repeat_last:
            return self.execute(context)
        if subject:
            self.identifier = 'geometry.' + subject.name
            action = getattr(subject.animation_data, 'action', None)
        else:
            action = animlib.current_action(arm)
        if self.kind == 'group':
            self.group = action.blockblend_export_group if action else 'default'
        if self.kind in asset_io.SUFFIXES:
            stem = self.group or (action.name if self.kind in ('current', 'hitbox') and action else arm.name)
            self.filepath = previous or bpy.path.clean_name(stem) + asset_io.SUFFIXES[self.kind]
        else:
            self.directory = previous or ""
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        from . import asset_io, native_export
        scene = context.scene
        subject = self._subject(context)
        arm = subject or _mcblend_arm(scene)
        if arm is None:
            self.report({'ERROR'}, "请选择立方体或骨架")
            return {'CANCELLED'}
        key = "blockblend_path_" + self.kind
        suffix = asset_io.SUFFIXES.get(self.kind)
        path = arm.get(key) if self.repeat_last else (self.filepath if suffix else self.directory)
        if not path:
            self.report({'ERROR'}, "请选择导出路径")
            return {'CANCELLED'}
        if suffix and not path.lower().endswith(suffix):
            path += suffix
        bounds = (*scene.blockblend_bounds, scene.blockblend_offset) if scene.blockblend_manual_bounds else None
        directory = arm.blockblend_hitbox_dir if subject is None and self.kind in _PAIRED_EXPORTS else ""
        group = None
        if self.kind == 'group':
            group = arm.get("blockblend_last_group") if self.repeat_last else self.group
        try:
            if subject is not None:
                files = native_export.export(context, subject, self.kind, bpy.path.abspath(path),
                                             identifier=self.identifier)
            else:
                files = asset_io.export(scene, arm, self.kind, bpy.path.abspath(path),
                                        group=group, numeric=scene.blockblend_numeric,
                                        fps=arm.blockblend_hitbox_fps,
                                        hitbox_dir=bpy.path.abspath(directory) if directory else None,
                                        identifier=scene.blockblend_identifier, bounds=bounds)
        except (OSError, ValueError, KeyError, RuntimeError) as exc:
            self.report({'ERROR'}, f"导出失败: {exc}")
            return {'CANCELLED'}
        if subject is None:
            arm[key] = path
        if self.kind == 'group' and not self.repeat_last:
            arm["blockblend_last_group"] = self.group
        if files:
            self.report({'INFO'}, f"已导出 {len(files)} 个文件：{path}")
        return {'FINISHED'}


_classes = (BlockBlendStartOperator, BlockBlendStopOperator,
            BlockBlendClearErrorOperator,
            BlockBlendPullOperator, BlockBlendPushOperator,
            BlockBlendImportJsonOperator, BlockBlendExportGeometryOperator,
            BlockBlendImportAnimation, BlockBlendAddLocator, BlockBlendExport,
            BlockBlendAddMarker, BlockBlendKeyMarker, BlockBlendBindMarker,
            BlockBlendSnapOperator,
            BlockBlendInflateOperator, BlockBlendTextureSides, BlockBlendModelLighting,
            BlockBlendAnimUseOperator, BlockBlendAnimLoopOperator,
            BlockBlendAnimNewOperator, BlockBlendAnimDupOperator,
            BlockBlendAnimRenameOperator, BlockBlendAnimDeleteOperator,
            BlockBlendAnimImportOperator,
            BlockBlendPanel, BlockBlendMarkersPanel, BlockBlendExportPanel, BlockBlendMorePanel,
            BLOCKBLEND_PT_action_editor, BLOCKBLEND_PT_object_cube, BLOCKBLEND_PT_bone_props,
            BlockBlendActionRangeOperator, BlockBlendAddCubeOperator,
            BlockBlendMirrorSelectedOperator)


def menu_func_import(self, context):
    """File > Import shares the same operators as the sidebar."""
    self.layout.operator(
        "blockblend.import_json",
        text="BlockBlend (.bbmodel / .json)",
        icon='FILE_FOLDER')
    self.layout.operator("blockblend.import_animation", icon='ACTION')


def menu_func_export(self, context):
    self.layout.operator("blockblend.export_asset", text="Blockbench (.bbmodel)").kind = 'bbmodel'
    self.layout.operator("blockblend.export_asset", text="BlockBlend Bedrock Model (.geo.json)").kind = 'geo'
    self.layout.operator("blockblend.export_asset", text="Bedrock Animation (.animation.json)").kind = 'current'


def menu_func_add_marker(self, context):
    if _panel_arm(context) is not None:
        self.layout.separator()
        _draw_marker_buttons(self.layout)


_UI_CALLBACKS = (
    ("TOPBAR_MT_file_import", menu_func_import),
    ("TOPBAR_MT_file_export", menu_func_export),
    ("DOPESHEET_HT_header", draw_action_header),
    ("VIEW3D_MT_add", menu_func_add_marker),
    ("VIEW3D_MT_pose", menu_func_add_marker),
    ("VIEW3D_MT_edit_armature", menu_func_add_marker),
)


def register():
    for c in _classes:
        bpy.utils.register_class(c)
    for name, callback in _UI_CALLBACKS:
        owner = getattr(bpy.types, name, None)
        if owner is not None:
            owner.append(callback)


def unregister():
    for name, callback in reversed(_UI_CALLBACKS):
        try:
            getattr(bpy.types, name).remove(callback)
        except (ValueError, AttributeError, RuntimeError):
            pass
    for c in reversed(_classes):
        try:
            bpy.utils.unregister_class(c)
        except RuntimeError:
            pass
