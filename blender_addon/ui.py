"""N 面板「BlockBlend」。

布局：控制按钮（开启/停止，同行紧凑）→ 状态框 → 建模校验框。控件量小，不做折叠。端口/缩放/防抖在偏好设置（Preferences > Add-ons > BlockBlend）。
"""
import threading

import bpy

from . import validate  # 纯函数模块，不拉 bpy，可在 draw() 里安全调用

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

    def _start_fetch_thread(self, target):
        """后台线程执行纯 IO 准备（网络/文件解析）；结果存 _fetch_result。"""
        self._fetch_result = None
        self._fetch_thread = threading.Thread(target=target, daemon=True)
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
        self._cleanup_modal(context, resume=True)
        from datetime import datetime
        scene = context.scene
        scene.blockblend_status = "已导入"
        scene.blockblend_last_sync = datetime.now().strftime("%H:%M:%S")
        scene.blockblend_last_error = ""
        summary = (f"已导入: bones {stats['bones']}, cubes {stats['cubes']}"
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


def _has_action(obj) -> bool:
    ad = getattr(obj, "animation_data", None)
    return ad is not None and getattr(ad, "action", None) is not None


def _loose_parts(obj) -> int:
    """mesh 里互不相连的部分数。贵（要遍历全部边），只在算子里调。

    编辑模式下 `mesh.vertices` 是过期副本（真数据在编辑用 bmesh 里），
    所以按 mode 分流取 bmesh，否则刚挤出来的岛在校验里看不见。
    """
    mesh = getattr(obj, "data", None)
    if mesh is None:
        return 1
    bm = None
    owned = False
    try:
        import bmesh  # 只在算子路径需要；import 失败也走下面的降级分支
        if getattr(obj, "mode", '') == 'EDIT':
            bm = bmesh.from_edit_mesh(mesh)
        else:
            bm = bmesh.new()
            owned = True
            bm.from_mesh(mesh)
        bm.verts.index_update()  # 未 update 时 v.index 可能是 -1
        seen = set()
        parts = 0
        for start in bm.verts:
            if start.index in seen:
                continue
            parts += 1
            seen.add(start.index)
            stack = [start]
            while stack:
                cur = stack.pop()
                for edge in cur.link_edges:
                    nxt = edge.other_vert(cur)
                    if nxt.index not in seen:
                        seen.add(nxt.index)
                        stack.append(nxt)
        return parts
    except Exception:
        # 连通分量算不出来不该阻断整次校验，退化成「单块」少报不误报
        return 1
    finally:
        if owned and bm is not None:
            bm.free()


def _check_obj(obj, scale, loose_parts=1):
    """单个 MESH → [(kind, message)]。loose_parts 由调用方决定要不要花钱算。"""
    mesh = getattr(obj, "data", None)
    if mesh is None:
        return []
    dims = getattr(obj, "dimensions", None)
    return validate.check_cube_object_kinds(
        name=getattr(obj, "name", ""),
        vert_count=len(getattr(mesh, "vertices", ()) or ()),
        poly_count=len(getattr(mesh, "polygons", ()) or ()),
        dims=tuple(dims) if dims is not None else None,
        scale=scale,
        has_action=_has_action(obj),
        loose_parts=loose_parts,
    )


# draw() 每次重绘都会跑便宜扫描；场景对象极多时也要有上界，否则 N 面板拖慢视口
_DRAW_SCAN_LIMIT = 200
# 面板最多列几条问题，其余折成「共 N 条」
_PANEL_ISSUE_LINES = 3


def _scan_cheap(scene, scale, limit=_DRAW_SCAN_LIMIT):
    """便宜扫描（顶点/面数 + dimensions + animation_data），返回问题消息列表。

    不含 loose_parts（要遍历边，见 `_loose_parts`），一律按 1 传入。
    """
    msgs = []
    scanned = 0
    for obj in _mesh_objects(scene):
        if scanned >= limit:
            break
        scanned += 1
        msgs.extend(m for _kind, m in _check_obj(obj, scale))
    return msgs


class BlockBlendPanel(bpy.types.Panel):
    bl_label = "BlockBlend"
    bl_idname = "VIEW3D_PT_blockblend"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "BlockBlend"

    def draw(self, context):
        layout = self.layout
        scene = context.scene

        # 控制：开启 / 停止（双向同步开关；停止 = 双向全停）
        row = layout.row(align=True)
        row.operator("blockblend.start", text="开启", icon='PLAY')
        sub = row.row(align=True)
        sub.enabled = scene.blockblend_enabled
        sub.operator("blockblend.stop", text="停止", icon='CANCEL')

        # 反向同步：从 Blockbench 拉取，mcblend 式导入（armature 骨骼，离线）
        row = layout.row(align=True)
        row.operator("blockblend.pull", text="同步到 Blender", icon='IMPORT')

        # 离线导入：选择 .bbmodel / Bedrock geometry json 文件导入（不连 BB）
        row = layout.row(align=True)
        row.operator("blockblend.import_json", text="导入 JSON 模型", icon='FILE_FOLDER')

        # 连接：端口在偏好设置
        # 动画时间映射：帧号直映（默认）/ 时间归一化
        layout.prop(scene, "blockblend_time_mode")
        # 状态框：状态 + 错误，错误 tooltip 全量
        box = layout.box()
        icon = 'LINKED' if scene.blockblend_status == "已连接" else 'UNLINKED'
        box.label(text=f"状态: {scene.blockblend_status}", icon=icon)
        # 接收端启动失败（端口被占）：BB→BL 推送静默失效，必须在面板明示
        try:
            from . import receiver
            if receiver.start_error:
                box.label(text=receiver.start_error, icon='ERROR')
        except Exception:
            pass
        if scene.blockblend_last_error:
            # Blender label 无 tooltip 参数（报错重灾区）；错误串来自 client.py 均较短，完整显示
            box.label(text=scene.blockblend_last_error, icon='ERROR')
        if scene.blockblend_anim_warning:
            box.label(text=scene.blockblend_anim_warning, icon='INFO')
        if scene.blockblend_last_sync:
            box.label(text=f"上次同步: {scene.blockblend_last_sync}")

        # 建模校验框：正向序列化把 cube 当轴对齐包围盒（size=dimensions、
        # origin 从 bound_box 反推），不看拓扑。球/雕刻网格、多岛 mesh、mesh
        # 动画都会静默变形/丢失，所以在 Blender 侧就说清楚。
        box = layout.box()
        row = box.row(align=True)
        row.operator("blockblend.validate", text="检查模型", icon='CHECKMARK')
        row.operator("blockblend.snap_grid", text="吸附像素网格", icon='SNAP_GRID')
        # draw() 高频重绘：只跑便宜检查，loose_parts 那种要遍历边的留给算子
        msgs = _scan_cheap(scene, _scale())
        for msg in msgs[:_PANEL_ISSUE_LINES]:
            box.label(text=msg, icon='ERROR')
        if len(msgs) > _PANEL_ISSUE_LINES:
            box.label(text=f"…共 {len(msgs)} 条，点「检查模型」看完整结果")
        # 算子写入的完整扫描结果（含连通分量等便宜检查看不见的问题）
        for line in (scene.blockblend_validation or "").split("\n"):
            if line:
                box.label(text=line, icon='INFO')

        # 活动 cube 的 Bedrock 专属属性：inflate 在 Blender 里没有原生载体，
        # 存对象自定义属性并在这里给入口——否则用户根本改不到，正向同步等于
        # 摆设。可见性不设面板开关：直接用 Blender 原生隐藏（按 H / Outliner
        # 眼睛 / 显示器图标），保持原生交互（用户 2026-08-16 决策）。
        obj = getattr(context, "object", None)
        if obj is not None and getattr(obj, "type", None) == 'MESH':
            box = layout.box()
            box.label(text=f"cube 属性: {obj.name}", icon='MESH_CUBE')
            box.operator("blockblend.set_inflate", text="设置 inflate", icon='MOD_OFFSET')
            box.label(text=f"inflate: {float(obj.get('blockblend_inflate', 0.0)):g} px")


class BlockBlendStartOperator(bpy.types.Operator):
    bl_idname = "blockblend.start"
    bl_label = "开启"
    bl_description = "开启同步并立即推送一次全量快照；已开启时点击 = 手动对齐"

    def execute(self, context):
        scene = context.scene
        was = scene.blockblend_enabled
        scene.blockblend_enabled = True  # 首次开启：update 回调触发推送
        if was:
            # 已开启：手动重推（对齐 Blockbench 端状态）
            from . import watcher
            watcher.sync_now()
        return {'FINISHED'}


class BlockBlendStopOperator(bpy.types.Operator):
    bl_idname = "blockblend.stop"
    bl_label = "停止"
    bl_description = "停止同步：取消排队推送与重试，不再响应场景变更（BL→BB 实时停止）；BB→BL 手动拉取不受影响"

    def execute(self, context):
        scene = context.scene
        scene.blockblend_enabled = False
        from . import watcher
        watcher.stop()
        return {'FINISHED'}


class BlockBlendPullOperator(_ChunkedImportMixin, bpy.types.Operator):
    bl_idname = "blockblend.pull"
    bl_label = "同步到 Blender"
    bl_description = ("从 Blockbench 拉取快照，用 mcblend 式导入（armature 骨骼、"
                      "不翻 X 坐标）合并进场景；拉取后保持在线，Blender 编辑"
                      "实时同步回 Blockbench。modal 分块导入：UI 不卡死，"
                      "ESC 取消")
    bl_options = {'REGISTER', 'UNDO'}

    _op_label = "拉取导入"
    _port = 32456
    _was_enabled = False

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
        # 网络 + JSON 解析在后台线程（纯 IO，不碰 bpy）；导入分块在主线程
        self._start_fetch_thread(self._fetch)
        return self._start_modal(context, "BlockBlend: 拉取快照…（ESC 取消）")

    def _fetch(self):
        from .client import SyncClient
        client = SyncClient.shared(self._port)
        payload, error = client.get_snapshot()
        self._fetch_result = (payload, error)

    def _start_job(self, context):
        if self._fetch_result is None:
            return  # 仍在拉取
        payload, error = self._fetch_result
        if payload is None:
            self._fail(context, f"拉取失败: {error}", status="未连接")
            return
        try:
            from .loader import payload_to_geometry
            from .jsonimport import GeometryImport
            geometry = payload_to_geometry(payload)
            # 位图（BB→BL，2026-08-18）：GeometryImport 首阶段按
            # payload.textures 分块创建 images，建材质节点时
            # _ensure_material_nodes 按纹理名赋图——texture 直接带过来。
            # 导入期间挂起 watcher：分块 flush 会持续触发 depsgraph，不挂起
            # 会把半成品场景推给 Blockbench。
            from . import watcher
            watcher.suspend()
            self._suspended = True
            self._payload = payload
            self._job = GeometryImport(context.scene, geometry,
                                       with_armature=True,
                                       textures=payload.get("textures"))
        except Exception as e:
            self._fail(context, f"拉取导入失败: {e}")

    def _finish(self, context):
        # 拉取成功：确保同步开启（拉取后编辑立即可见；已开启则维持原状态）。
        # 首次从关闭开启时抑制 enabled 回调的 sync_now（拉取内容 = BB 内容，
        # 无需立即推回）；force ack 把基线推进到拉取结果，防抖不回声。
        scene = context.scene
        try:
            from . import watcher
            if not self._was_enabled:
                watcher._suppress_next_sync = True
                scene.blockblend_enabled = True
            watcher.ack_fingerprint(self._payload, force=True)
        except Exception:
            pass
        super()._finish(context)


class BlockBlendImportJsonOperator(_ChunkedImportMixin, bpy.types.Operator):
    bl_idname = "blockblend.import_json"
    bl_label = "导入 JSON 模型"
    bl_description = ("从 .bbmodel / Bedrock geometry json 导入模型到 Blender"
                      "（离线纯导入，不开启实时同步；跟 mcblend 一致：keep-transform"
                      " + armature 骨骼）。modal 分块导入：UI 不卡死，ESC 取消")
    # UNDO：modal 算子完成时 Blender 自动推一个撤销步（整个导入一步撤回）
    bl_options = {'REGISTER', 'UNDO'}

    filepath: bpy.props.StringProperty(subtype='FILE_PATH')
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
        self._start_fetch_thread(self._load)
        return self._start_modal(context, "BlockBlend: 解析模型文件…（ESC 取消）")

    def _load(self):
        from .loader import load_geometry_dict
        geometry, error = load_geometry_dict(self.filepath)
        self._fetch_result = (geometry, error)

    def _start_job(self, context):
        if self._fetch_result is None:
            return  # 仍在解析
        geometry, error = self._fetch_result
        if geometry is None:
            self._fail(context, f"导入失败: {error}")
            return
        try:
            from .jsonimport import GeometryImport
            self._job = GeometryImport(context.scene, geometry,
                                       with_armature=True)
        except Exception as e:
            self._fail(context, f"导入失败: {e}")


class BlockBlendValidateOperator(bpy.types.Operator):
    bl_idname = "blockblend.validate"
    bl_label = "检查模型"
    bl_description = ("完整扫描场景 mesh：非盒子网格、含多个分离部分、mesh 动画、"
                      "非整数像素尺寸——这些在导出到 Blockbench 时会静默变形或丢失")

    def execute(self, context):
        scene = context.scene
        scale = _scale()
        # 便宜检查 + 连通分量（贵，所以只在算子里做，不进 draw()）
        objs = list(_mesh_objects(scene))
        flagged = []
        lines = []
        real_problem = False
        for obj in objs:
            kinds = _check_obj(obj, scale, loose_parts=_loose_parts(obj))
            if not kinds:
                continue
            flagged.append(obj)
            real_problem = real_problem or validate.has_real_problem(kinds)
            lines.extend(msg for _kind, msg in kinds)

        total = len(lines)
        if total:
            head = f"检查模型: {len(flagged)}/{len(objs)} 个 mesh 共 {total} 条问题"
            # StringProperty 存全量（面板逐行展示）；条数封顶避免面板被刷爆
            scene.blockblend_validation = "\n".join(
                [head] + lines[:_PANEL_ISSUE_LINES])
            self.report({'WARNING'} if real_problem else {'INFO'},
                        f"{head}；{lines[0]}")
        else:
            scene.blockblend_validation = f"检查模型: {len(objs)} 个 mesh 均正常"
            self.report({'INFO'}, scene.blockblend_validation)
        return {'FINISHED'}


class BlockBlendSnapOperator(bpy.types.Operator):
    bl_idname = "blockblend.snap_grid"
    bl_label = "吸附像素网格"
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
        for obj in targets:
            before = (tuple(obj.location), tuple(obj.dimensions))
            obj.location = [validate.snap_value(v, scale) for v in obj.location]
            dims = list(obj.dimensions)
            snapped = [validate.snap_value(d, scale) for d in dims]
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
            try:
                self.value = float(obj.get("blockblend_inflate", 0.0))
            except (TypeError, ValueError):
                self.value = 0.0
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
            obj["blockblend_inflate"] = float(self.value)
        self.report({'INFO'}, f"{len(selected)} 个 cube 的 inflate = {self.value:g} px")
        return {'FINISHED'}


_classes = (BlockBlendStartOperator, BlockBlendStopOperator,
            BlockBlendPullOperator, BlockBlendImportJsonOperator,
            BlockBlendValidateOperator,
            BlockBlendSnapOperator,
            BlockBlendInflateOperator, BlockBlendPanel)


def register():
    for c in _classes:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(_classes):
        try:
            bpy.utils.unregister_class(c)
        except RuntimeError:
            pass
