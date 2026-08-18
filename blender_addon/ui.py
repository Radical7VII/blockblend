"""N 面板「BlockBlend」。

布局：控制按钮（开启/停止，同行紧凑）→ 状态框 → 建模校验框。控件量小，不做折叠。端口/缩放/防抖在偏好设置（Preferences > Add-ons > BlockBlend）。
"""
import math

import bpy

from . import validate  # 纯函数模块，不拉 bpy，可在 draw() 里安全调用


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

        # 反向同步：从 Blockbench 拉取全量快照合并进当前场景（BB 为权威）
        row = layout.row(align=True)
        row.operator("blockblend.pull", text="同步到 Blender", icon='IMPORT')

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
        row.operator("blockblend.tex_closest", text="材质采样 Closest", icon='TEXTURE')
        row.operator("blockblend.pivot_scan", text="扫描枢轴偏移", icon='ORIENTATION_GIMBAL')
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


class BlockBlendPullOperator(bpy.types.Operator):
    bl_idname = "blockblend.pull"
    bl_label = "同步到 Blender"
    bl_description = "手动从 Blockbench 拉取全量快照合并进当前场景（BB→BL 唯一通道，Blockbench 为权威源）"

    def execute(self, context):
        scene = context.scene
        from datetime import datetime
        from .client import SyncClient
        from .importer import apply_snapshot
        prefs = _prefs()
        port = prefs.blockblend_port if prefs is not None else 32456
        scale = prefs.blockblend_scale if prefs is not None else 16.0

        client = SyncClient.shared(port)
        payload, error = client.get_snapshot()
        if payload is None:
            scene.blockblend_status = "未连接"
            scene.blockblend_last_error = f"拉取失败: {error}"
            self.report({'ERROR'}, f"拉取失败: {error}")
            return {'CANCELLED'}

        stats, warnings = apply_snapshot(scene, payload, scale)
        # 方向感知：与 receiver._tick 对齐——刚 apply 的内容就是 BB 的权威内容，
        # 不刷 ack 基线的话 depsgraph → 防抖 → 序列化指纹 ≠ _last_acked_fp，
        # 会把刚拉下来的快照原样推回 BB（一次冗余回声往返）。
        # 延迟 import：watcher 顶层拉 bpy，且与 ui 互为调用方，避免循环依赖。
        from . import watcher
        # force=True：apply 的 depsgraph 变更已触发防抖 dirty，若只按普通 ack
        #（_dirty 分支 merge 不动基线），execute 返回后防抖会推全量把 BL 表示
        # 覆盖回 BB → 用户实测拉取后 BB 全部偏移（2026-08-18）。force 清
        # dirty/timer + 用 BB 权威内容覆盖基线 → 拉取后静默，编辑才推。
        watcher.ack_fingerprint(payload, force=True)
        scene.blockblend_status = "已连接"
        scene.blockblend_last_sync = datetime.now().strftime("%H:%M:%S")
        scene.blockblend_last_error = "; ".join(warnings) if warnings else ""
        # 手动拉取后自动开启 BL→BB 实时同步：不开启的话用户后续编辑不推送
        #（watcher 的 depsgraph 推送依赖 blockblend_enabled）。**不立即推全量**
        #（设 _suppress_next_sync）：拉取刚把 BB 内容应用到 BL，立即 sync_now
        # 会把 BL 的表示覆盖回 BB 导致错位（用户实测，2026-08-18）。用户后续
        # 编辑走 depsgraph 增量推（拉取后 BL 值 = BB 内容，增量一致不错位）。
        was_enabled = scene.blockblend_enabled
        if not was_enabled:
            watcher._suppress_next_sync = True
            scene.blockblend_enabled = True  # props 回调同步消费标志并跳过 sync_now
            watcher._suppress_next_sync = False  # 兜底：无回调环境（测试桩）也复位
        summary = (f"已同步: bones {stats['bones']}, cubes {stats['cubes']}, "
                   f"动画 {stats['animations']}, 删除 {stats['deleted']}"
                   + ("；已开启实时同步（编辑时推送）" if not was_enabled else ""))
        self.report({'INFO'}, summary)
        return {'FINISHED'}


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


class BlockBlendTexClosestOperator(bpy.types.Operator):
    bl_idname = "blockblend.tex_closest"
    bl_label = "材质采样 Closest"
    bl_description = ("把场景所有材质的图像纹理采样设为 Closest（最近邻），"
                      "Minecraft 像素风保持锐利。BB 同步的材质在拉取时已设，"
                      "手动指定图像后可用此按钮补设")

    def execute(self, context):
        scene = context.scene
        from .importer import _set_material_closest
        changed = _set_material_closest(scene)
        self.report({'INFO'}, f"已将 {changed} 个材质图像采样设为 Closest")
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


class BlockBlendPivotScanOperator(bpy.types.Operator):
    bl_idname = "blockblend.pivot_scan"
    bl_label = "扫描枢轴偏移"
    bl_description = ("列出「盒体中心相对 cube 枢轴(pivot) 偏移」超过阈值的 mesh。"
                      "Minecraft 模型的 pivot 应在关节处、盒体围绕它旋转；pivot 若远离盒体，"
                      "Blender 里网格就看起来离空对象原点很远。数值供你在 Blockbench 里核对/归位 pivot")
    bl_options = {'REGISTER'}

    # 类内注解声明（运行时赋值读回 _PropertyDeferred 不生效，同 inflate 硬边界）
    threshold: bpy.props.FloatProperty(
        name="阈值", description="盒体中心相对枢轴偏移超过多少 BB 像素才列出",
        default=4.0, soft_min=0.0, soft_max=32.0)

    def execute(self, context):
        scene = context.scene
        scale = _scale()
        if scale <= 0.0:
            self.report({'ERROR'}, "缩放系数必须大于 0（偏好设置 > BlockBlend）")
            return {'CANCELLED'}
        rows = []
        total = 0
        for obj in _mesh_objects(scene):
            total += 1
            off = validate.box_center_pivot_offset_bb(
                getattr(obj, "bound_box", None), scale)
            if off is None:
                continue
            mag = math.sqrt(off[0] ** 2 + off[1] ** 2 + off[2] ** 2)
            if mag < self.threshold:
                continue
            rows.append((mag, obj.name, off))
        rows.sort(key=lambda r: r[0], reverse=True)

        if not rows:
            scene.blockblend_validation = (
                f"扫描枢轴偏移: {total} 个 mesh 盒体中心与枢轴偏移均 < {self.threshold:g}px")
            self.report({'INFO'}, scene.blockblend_validation)
            return {'FINISHED'}
        head = f"枢轴偏移: {len(rows)}/{total} 个 mesh 盒体中心距枢轴 ≥ {self.threshold:g}px"
        lines = [head] + [
            f"{name}: 枢轴偏移 [{off[0]:.1f}, {off[1]:.1f}, {off[2]:.1f}] px，总 {mag:.1f}px"
            for mag, name, off in rows
        ]
        scene.blockblend_validation = "\n".join(lines)
        self.report({'WARNING'}, f"{head}；{lines[1]}")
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
            BlockBlendPullOperator, BlockBlendValidateOperator,
            BlockBlendSnapOperator, BlockBlendTexClosestOperator,
            BlockBlendInflateOperator, BlockBlendPivotScanOperator,
            BlockBlendPanel)


def register():
    for c in _classes:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(_classes):
        try:
            bpy.utils.unregister_class(c)
        except RuntimeError:
            pass
