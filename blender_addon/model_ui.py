"""Native modeling, Box UV and painting controls for the 3D and image editors."""
import bpy

from . import box_uv, jsonimport, model_uv, pixel_snap, props, texture_canvas as canvas, texture_template
from .ui import BlockBlendSection, SIDEBAR_CATEGORY, _draw_texture_sides, _panel_arm


def current_arm(context):
    obj = context.active_object
    return model_uv.armature(obj) or _panel_arm(context)


def _active_obj(context):
    obj = context.active_object
    return obj if model_uv.is_cube(obj) else None


def _cubes(context, arm, scope):
    selected = set(context.selected_objects)
    # Stable scene order matters: equally sized islands keep their input order.
    if arm is None:
        return [obj for obj in context.scene.objects if obj in selected and model_uv.is_loose(obj)]
    return [obj for obj in context.scene.objects if (scope == 'ALL' or obj in selected)
            and model_uv.is_cube(obj, arm)]


def _atlas_peers(context, objects):
    """Only append to an unambiguous, previously generated native atlas."""
    selected = set(objects)
    images = {im for o in selected if (im := canvas.face_image(o))}
    if not images:
        collections = {c for obj in selected for c in obj.users_collection}
        images = {image for c in collections for obj in c.objects
                  if obj not in selected and obj.get('blockblend_bb', {}).get('native')
                  and model_uv.is_loose(obj) and (image := canvas.face_image(obj))
                  and canvas.RESOLUTION in image}
    if len(images) != 1:
        return []
    image = images.pop()
    if canvas.RESOLUTION not in image:
        return []
    return [obj for obj in context.scene.objects if obj not in selected and
            obj.get('blockblend_bb', {}).get('native') and model_uv.is_loose(obj)
            and canvas.face_image(obj) == image]


def _set_size(obj, value):
    try:
        scene = bpy.context.scene
        if scene.blockblend_snap_dimensions:
            old = model_uv.dimensions(obj)
            value = tuple(pixel_snap.snapped_size(x, float(scene.blockblend_grid_step))
                          if abs(x-y) > 1e-5 else y for x, y in zip(value, old))
        model_uv.resize(obj, value)
        props.request_sync(bpy.context.scene)
        bpy.context.scene.blockblend_model_hint = ''
    except ValueError as e:
        bpy.context.scene.blockblend_model_hint = str(e)


def _set_offset(obj, value):
    if obj.get('blockblend_bb', {}).get('box_uv') is None:
        return
    try:
        model_uv.apply_box(obj, value, check=False)
        props.request_sync(bpy.context.scene)
        bpy.context.scene.blockblend_model_hint = ''
    except ValueError as e:
        bpy.context.scene.blockblend_model_hint = str(e)


class BlockBlendBoxMode(bpy.types.Operator):
    bl_idname = 'blockblend.box_mode'
    bl_label = '切换 UV 模式'
    bl_description = '箱型按尺寸重算六面。逐面保留当前展开，允许单独移动各面'
    bl_options = {'REGISTER', 'UNDO'}
    enable: bpy.props.BoolProperty(default=True)

    def execute(self, context):
        objects = _cubes(context, current_arm(context), 'SELECTED')
        if not objects:
            self.report({'WARNING'}, '请先选中方块')
            return {'CANCELLED'}
        try:
            actions = []
            for obj in objects:
                model_uv.assert_editable(obj)
                if self.enable:
                    refs = model_uv.faces(obj)
                    if len(refs) != 6:
                        raise ValueError(f'{obj.name} 缺少面，请保留逐面 UV')
                    meta = obj.get('blockblend_bb', {})
                    offset = model_uv.current_offset(obj)
                    if offset is None and obj.data.uv_layers.active and canvas.face_image(obj):
                        w, h = model_uv.resolution(obj)
                        net = box_uv.box_faces(model_uv.dimensions(obj), mirror=meta.get('mirror'))
                        u, v = refs['north'].pixels(obj.data, (w, h))[0, 0]
                        offset = (round(u-net['north'][0]), round(v-net['north'][1]))
                        x, y, r, b = box_uv.tile_bounds(net)
                        offset = (max(-x, min(w-r, offset[0])), max(-y, min(h-b, offset[1])))
                    actions.append((obj, model_uv.box_map(obj, offset)))
            if self.enable:
                for obj, (net, offset, mirror) in actions:
                    model_uv.write_uv(obj, net, model_uv.resolution(obj), offset=offset, mirror=mirror)
            else:
                for obj in objects:
                    meta = obj.get('blockblend_bb', {})
                    if 'box_uv' in meta:
                        del meta['box_uv']
        except ValueError as e:
            self.report({'ERROR'}, str(e))
            return {'CANCELLED'}
        context.scene.blockblend_model_hint = ''
        props.request_sync(context.scene)
        return {'FINISHED'}


def _set_square(props, enabled):
    if not enabled:
        props.sizing = 'TIGHT'
    elif props.sizing == 'TIGHT':
        props.sizing = 'SQUARE'


def _set_rounding(props, enabled, mode):
    if enabled:
        props.sizing = mode
    elif props.sizing == mode:
        props.sizing = 'SQUARE'


class BlockBlendTemplate(bpy.types.Operator):
    bl_idname = 'blockblend.texture_template'
    bl_label = '生成箱型 UV 与贴图'
    bl_description = '按方块尺寸自动排布，创建内嵌 PNG 并设置像素材质。保留原文件'
    bl_options = {'REGISTER', 'UNDO'}
    name: bpy.props.StringProperty(name='贴图名称', default='atlas.png')
    scope: bpy.props.EnumProperty(name='范围', options={'SKIP_SAVE'}, items=(
        ('ALL', '整个模型', '重排当前模型的所有方块，包含隐藏部件'),
        ('SELECTED', '选中方块', '仅为选中方块建图'),
        ('APPEND', '追加选中方块', '在已有单张贴图上追加，其他方块的像素坐标不动')))
    density: bpy.props.EnumProperty(name='像素密度', items=tuple(
        (str(n), f'{16*n}×', f'每格 {16*n} 像素，每个 UV 单位对应 {n} 个图像像素')
        for n in box_uv.DENSITIES))
    style: bpy.props.EnumProperty(name='新面底色', items=(
        ('GUIDE', '六面彩色模板', 'Blockbench 方向色和一像素描边'),
        ('LINE', '仅描边', '面内透明'), ('SOLID', '纯色', '统一底色'),
        ('CLEAR', '全透明', '从透明画布开始')))
    color: bpy.props.FloatVectorProperty(name='底色', subtype='COLOR_GAMMA', size=3,
                                         default=(.85, .85, .85), min=0, max=1)
    padding: bpy.props.BoolProperty(name='方块间留一格', default=False)
    # Store one policy for undo, redo and scripts. The controls below expose
    # its flags without admitting conflicting combinations of rounding rules.
    sizing: bpy.props.EnumProperty(name='画布尺寸', default='TIGHT', items=(
        ('TIGHT', '按实际占用', '宽高分别贴合 UV，去掉右侧和下方多余的透明区域'),
        ('POWER', 'Blockbench · 2 的幂', '正方形，按最长边向上取到 2 的幂，最小 16 像素'),
        ('STEP16', 'Blockbench · 16 的倍数', '正方形，按最长边向上取到 16 的倍数'),
        ('SQUARE', '正方形（1:1）', '按实际占用的长边补齐短边，不拉伸六面 UV')))
    square: bpy.props.BoolProperty(name='正方形（1:1）', options={'SKIP_SAVE'},
        description='按最长边补齐透明区域。关闭后按 UV 的实际宽高生成',
        get=lambda p: p.sizing != 'TIGHT', set=_set_square)
    power_of_two: bpy.props.BoolProperty(name='2 的幂（Blockbench）', options={'SKIP_SAVE'},
        description='自动启用 1:1，PNG 边长向上取到 16、32、64、128 等，与 Blockbench 一致',
        get=lambda p: p.sizing == 'POWER', set=lambda p, value: _set_rounding(p, value, 'POWER'))
    step16: bpy.props.BoolProperty(name='16 的倍数', options={'SKIP_SAVE'},
        description='自动启用 1:1，PNG 边长向上取到最近的 16 的倍数，与 2 的幂互斥',
        get=lambda p: p.sizing == 'STEP16', set=lambda p, value: _set_rounding(p, value, 'STEP16'))
    # Accept scripts saved with the old power=True/False operator signature.
    power: bpy.props.BoolProperty(options={'HIDDEN', 'SKIP_SAVE'})
    keep: bpy.props.BoolProperty(name='保留已有绘制', default=True,
        description='保留绘制和导入的图案，未绘制的模板按新尺寸重新生成')
    protect: bpy.props.BoolProperty(name='保留原有细节', default=True,
        description='如果箱型面积不够，自动改用逐面 UV，避免缩小原图')
    reuse: bpy.props.BoolProperty(name='保留原有箱型共用区', default=False,
        description='已共用贴图位置的相同箱型保持共用，包括镜像复制')

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT' and (_active_obj(context) is not None
                                             or current_arm(context) is not None)

    def invoke(self, context, event):
        arm = current_arm(context)
        self.name = (arm or context.active_object).name + '.png'
        cubes = _cubes(context, arm, 'SELECTED')
        if not arm:
            peers = _atlas_peers(context, cubes)
            self.scope = 'APPEND' if peers else 'SELECTED'
            members = peers or cubes
        else:
            self.reuse = True
            members = _cubes(context, arm, 'ALL')
            selected = set(cubes)
            peers = [o for o in members if o not in selected and canvas.face_image(o)]
            self.scope = 'APPEND' if peers and any(not canvas.face_image(o) for o in cubes) else 'ALL'
            if self.scope == 'APPEND':
                members = peers
        # Restore the actual template's choices, even after reopening the .blend.
        images = {canvas.face_image(o) for o in members} - {None}
        if len(images) == 1:
            image = images.pop()
            if canvas.TEMPLATE in image and canvas.RESOLUTION in image:
                if not any(self.properties.is_property_set(k, ghost=False) for k in ('sizing', 'power')):
                    self.sizing = canvas.settings(image)['sizing']
                density = canvas.pixel_density(image)
                if density and not self.properties.is_property_set('density', ghost=False):
                    self.density = str(density)
        return context.window_manager.invoke_props_dialog(self, width=380)

    def _options(self, context):
        arm = current_arm(context)
        objects = _cubes(context, arm, self.scope)
        auto = not arm and not self.properties.is_property_set('scope')
        append = self.scope == 'APPEND'
        peers = _atlas_peers(context, objects) if not arm and (auto or append) else ()
        sizing = self.sizing
        if not self.properties.is_property_set('sizing'):
            if self.properties.is_property_set('power'):
                sizing = box_uv.sizing_mode(power=self.power)
            elif append or peers:
                sizing = None  # Inherit on direct operator calls without a dialog.
        options = dict(density=int(self.density), padding=self.padding, sizing=sizing, keep=self.keep,
                       style=self.style, protect=self.protect, reuse=self.keep and self.reuse,
                       append=append or bool(peers), peers=peers,
                       color=(*[round(v*255) for v in self.color], 255))
        return arm, objects, options

    def _preview(self, context):
        # Drawing the popup can be frequent. Recompute only on layout changes.
        key = self.scope, self.density, self.sizing, self.padding, self.keep, self.protect, self.reuse
        if getattr(self, '_preview_key', None) != key:
            self._preview_key = key
            try:
                arm, objects, options = self._options(context)
                plan = texture_template.plan(arm, objects, measure=True, **options)
                w, h = plan.size
                d = plan.density
                self._summary = f'UV {w} × {h}    ·    PNG {w*d} × {h*d} px    ·    {16*d}×'
                self._detail = f'箱型 {len(plan.offsets)}    逐面 {len(objects)-len(plan.offsets)}    共用 {len(plan.shared)}'
            except (ValueError, RuntimeError, MemoryError) as exc:
                self._summary, self._detail = str(exc) or '内存不足，请降低像素密度', ''
        box = self.layout.box()
        box.label(text=self._summary, icon='IMAGE_DATA' if self._detail else 'ERROR')
        if self._detail:
            box.label(text=self._detail)

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.prop(self, 'name')
        if current_arm(context):
            layout.prop(self, 'scope')
        else:
            objects = _cubes(context, None, 'SELECTED')
            layout.label(text=f'选中 {len(objects)} 个立方体', icon='MESH_CUBE')
            if _atlas_peers(context, objects):
                row = layout.row(align=True)
                row.prop_enum(self, 'scope', 'SELECTED', text='单独建图')
                row.prop_enum(self, 'scope', 'APPEND', text='追加到已有贴图')
        if self.scope != 'APPEND':
            layout.prop(self, 'density')
        layout.prop(self, 'style')
        if self.style == 'SOLID':
            layout.prop(self, 'color')
        sizes = layout.column(align=True)
        sizes.prop(self, 'square')
        sizes.prop(self, 'power_of_two')
        sizes.prop(self, 'step16')
        layout.prop(self, 'padding')
        layout.prop(self, 'keep')
        if self.keep:
            layout.prop(self, 'protect')
            layout.prop(self, 'reuse')
        layout.separator()
        self._preview(context)
        if not self.keep:
            layout.label(text='所选区域会改用新底色。', icon='ERROR')

    def execute(self, context):
        try:
            arm, objects, options = self._options(context)
            image, template = texture_template.build(arm, objects, name=self.name, **options)
        except (ValueError, RuntimeError, MemoryError) as exc:
            self.report({'ERROR'}, str(exc) or '内存不足，请降低像素密度')
            return {'CANCELLED'}
        if context.active_object not in objects:
            if objects[0].visible_get():
                objects[0].select_set(True)
                context.view_layer.objects.active = objects[0]
        for area in context.screen.areas if context.screen else ():
            if area.type == 'VIEW_3D' and area == context.area:
                _texture_view(area.spaces.active)
        props.request_sync(context.scene)
        count = len(template.offsets)
        self.report({'INFO'}, f'{image.name}  ·  {image.size[0]} × {image.size[1]} px  ·  '
                    f'箱型 {count}，逐面 {len(objects)-count}，共用 {len(template.shared)}')
        return {'FINISHED'}


def _texture_view(space):
    shading = space.shading
    if shading.type == 'SOLID':
        shading.color_type = 'TEXTURE'
        shading.light = 'FLAT'


def _area_options(context, area):
    return context.temp_override(area=area, region=next(r for r in area.regions if r.type == 'WINDOW'))


class BlockBlendNativeGrid(bpy.types.Operator):
    bl_idname = 'blockblend.native_grid'
    bl_label = '设置 Blender 像素网格'
    bl_options = {'REGISTER', 'UNDO'}
    absolute: bpy.props.BoolProperty(name='对齐绝对网格', default=False)

    @classmethod
    def description(cls, context, properties):
        usage = ('将移动参考点对齐到绝对网格' if properties.absolute else
                 '按相对增量移动，拉单面时保留奇数宽方块的半格偏移')
        return (f'{usage}。设置当前视口网格并打开整个场景的 Blender 移动吸附，'
                'Shift Tab 切换。改变步长后可再次点击设置')

    @classmethod
    def poll(cls, context):
        return context.area and context.area.type == 'VIEW_3D'

    def execute(self, context):
        step = float(context.scene.blockblend_grid_step)
        ts = context.scene.tool_settings
        space = context.space_data
        space.overlay.grid_scale = step/jsonimport.MINECRAFT_SCALE_FACTOR
        if self.absolute and 'GRID' in ts.bl_rna.properties['snap_elements'].enum_items:
            ts.snap_elements = {'GRID'}
        else:
            ts.snap_elements = {'INCREMENT'}
            if hasattr(ts, 'use_snap_grid_absolute'):
                ts.use_snap_grid_absolute = self.absolute
        ts.use_snap = ts.use_snap_translate = True
        if context.scene.blockblend_snap_dimensions:
            ts.use_snap_scale = False
        self.report({'INFO'}, f'Blender 网格 {step:g} 模型像素，Shift Tab 切换吸附')
        return {'FINISHED'}


def _view_pair(context, image, split):
    screen = context.screen
    views = [a for a in screen.areas if a.type == 'VIEW_3D']
    view = context.area if context.area in views else max(views, key=lambda a: a.width*a.height, default=None)
    images = [a for a in screen.areas if a.type == 'IMAGE_EDITOR' and
              a.spaces.active.mode in {'VIEW', 'UV'} and (not a.spaces.active.image or a.spaces.active.image == image
              or canvas.RESOLUTION in a.spaces.active.image)]
    slot = context.area if context.area in images else next(iter(images), None)
    if view and not slot and split and view.width > 660:
        areas = {a.as_pointer() for a in screen.areas}
        with _area_options(context, view):
            if bpy.ops.screen.area_split(direction='VERTICAL', factor=.38) == {'FINISHED'}:
                new = next((a for a in screen.areas if a.as_pointer() not in areas), None)
                if new:
                    slot, view = sorted([view, new], key=lambda area: area.x)
                    slot.type = 'IMAGE_EDITOR'
    return view, slot


class BlockBlendOpenUV(bpy.types.Operator):
    bl_idname = 'blockblend.open_uv'
    bl_label = '编辑 UV'
    bl_description = '使用 Blender 原生 UV 编辑器，整块选中并按真实贴图像素的角点吸附。G 移动，Tab 返回'

    @classmethod
    def poll(cls, context):
        return context.mode in {'OBJECT', 'EDIT_MESH'} and _active_obj(context) is not None

    def execute(self, context):
        obj = _active_obj(context)
        image = canvas.face_image(obj)
        if not image:
            self.report({'WARNING'}, '请先生成贴图，原生吸附需要图片尺寸')
            return {'CANCELLED'}
        if any(o.type == 'MESH' and (not model_uv.is_cube(o)
               or model_uv.armature(o) != model_uv.armature(obj)
               or canvas.face_image(o) != image) for o in context.selected_objects):
            self.report({'WARNING'}, '请选择同一模型中共用同一贴图的方块')
            return {'CANCELLED'}
        view, area = _view_pair(context, image, True)
        if not view or not area:
            self.report({'WARNING'}, '请加宽 3D 视口或先打开一个 UV 编辑器')
            return {'CANCELLED'}
        if context.mode == 'OBJECT':
            with _area_options(context, view):
                bpy.ops.object.mode_set(mode='EDIT')
                bpy.ops.mesh.select_all(action='SELECT')
        area.ui_type = 'UV'
        space = area.spaces.active
        space.image = image
        space.use_image_pin = True
        uv = space.uv_editor
        space.overlay.show_overlays = True
        uv.pixel_round_mode = 'CORNER'
        uv.show_pixel_coords = True
        if hasattr(uv, 'grid_shape_source'):
            uv.grid_shape_source = 'PIXEL'
            uv.show_grid_over_image = True
            space.overlay.show_grid_background = True
        with _area_options(context, area):
            if bpy.ops.uv.select_all.poll():
                bpy.ops.uv.select_all(action='SELECT')
            if bpy.ops.image.view_all.poll():
                bpy.ops.image.view_all(fit_view=True)
        area.tag_redraw()
        return {'FINISHED'}


def _draw_grid(layout, context):
    settings = context.scene.tool_settings
    row = layout.row(align=True)
    row.prop(settings, 'use_snap', text='', icon='SNAP_ON' if settings.use_snap else 'SNAP_OFF')
    row.operator('blockblend.native_grid', text='按格移动').absolute = False
    row.operator('blockblend.native_grid', text='对齐网格').absolute = True


def _draw_cube(layout, context, obj):
    layout.prop(obj, 'name', text='', icon='MESH_CUBE')
    row = layout.row(align=True)
    for i, axis in enumerate('XYZ'):
        row.prop(obj, 'blockblend_pixel_size', index=i, text=axis)
    layout.prop(obj, 'blockblend_cube_inflate', text='外扩 (px)')
    net = model_uv.current_offset(obj)
    box = layout.box()
    row = box.row(align=True)
    row.operator('blockblend.box_mode', text='箱型 UV', depress=net is not None).enable = True
    row.operator('blockblend.box_mode', text='逐面 UV', depress=net is None).enable = False
    if net is not None:
        row = box.row(align=True)
        for i, axis in enumerate('UV'):
            row.prop(obj, 'blockblend_uv_offset', index=i, text=axis)
        row.prop(obj, 'blockblend_cube_mirror', text='', icon='MOD_MIRROR', toggle=True)
        w, h = model_uv.resolution(obj)
        extent = box_uv.tile_bounds(box_uv.box_faces(model_uv.dimensions(obj), net))
        if extent[0] < 0 or extent[1] < 0 or extent[2] > w or extent[3] > h:
            box.label(text='超出画布，请移动或重排', icon='ERROR')
    if context.scene.blockblend_model_hint:
        layout.label(text=context.scene.blockblend_model_hint, icon='INFO')


class BlockBlendModelPanel(BlockBlendSection, bpy.types.Panel):
    bl_label = '方块建模'
    bl_idname = 'VIEW3D_PT_blockblend_model'
    bl_order = 10

    @classmethod
    def poll(cls, context):
        if _active_obj(context) is not None:
            return True
        return (context.mode == 'OBJECT' and getattr(context.active_object, 'type', None) != 'EMPTY'
                and current_arm(context) is not None)

    def draw(self, context):
        layout = self.layout
        arm = current_arm(context)
        obj = _active_obj(context)
        managed = arm and 'blockblend_bb_bones' in arm
        if obj and obj.mode == 'OBJECT':
            _draw_cube(layout, context, obj)
        elif context.mode != 'OBJECT':
            if context.mode == 'EDIT_MESH':
                layout.prop(context.scene, 'blockblend_grid_step', text='网格步长')
                _draw_grid(layout, context)
                layout.operator('blockblend.open_uv', icon='UV')
                layout.label(text='在 UV 编辑器按 G 移动')
            layout.operator('object.mode_set', text='返回物体模式', icon='OBJECT_DATA').mode = 'OBJECT'
            return
        row = layout.row(align=True)
        row.prop(context.scene, 'blockblend_snap_dimensions', toggle=True, icon='ORIENTATION_LOCAL')
        row.prop(context.scene, 'blockblend_grid_step', text='')
        _draw_grid(layout, context)
        if managed:
            row = layout.row(align=True)
            if obj:
                row.operator('blockblend.mirror_selected', icon='MOD_MIRROR')
            row.operator('blockblend.snap_grid', text='位置与尺寸取整', icon='SNAP_GRID')
        layout.separator()
        layout.operator('blockblend.texture_template', text='生成箱型 UV 与贴图', icon='UV')
        image = canvas.face_image(obj) if obj else None
        if image:
            if canvas.RESOLUTION in image:
                layout.prop(context.scene, 'blockblend_fit_atlas')
            layout.label(text=f'{image.name}    {image.size[0]} × {image.size[1]}', icon='IMAGE_DATA')
            row = layout.row(align=True)
            row.operator('blockblend.open_uv', text='编辑 UV', icon='UV')
            row.operator('object.mode_set', text='原生绘制', icon='BRUSH_DATA').mode = 'TEXTURE_PAINT'
            _draw_texture_sides(layout, obj)
        if managed:
            row = layout.row(align=True)
            row.operator('blockblend.model_lighting', text='Blockbench 光照', icon='SHADING_TEXTURE').enable = True
            row.operator('blockblend.model_lighting', text='场景光照', icon='SHADING_RENDERED').enable = False


class BlockBlendUVPanel(bpy.types.Panel):
    bl_label = 'UV 像素吸附'
    bl_idname = 'IMAGE_PT_blockblend_uv'
    bl_space_type = 'IMAGE_EDITOR'
    bl_region_type = 'UI'
    bl_category = SIDEBAR_CATEGORY

    @classmethod
    def poll(cls, context):
        return context.space_data.mode == 'UV' and _active_obj(context) is not None

    def draw(self, context):
        layout, space = self.layout, context.space_data
        uv = space.uv_editor
        layout.prop(uv, 'pixel_round_mode', text='像素取整')
        layout.prop(uv, 'show_pixel_coords', text='显示像素坐标')
        if hasattr(uv, 'show_grid_over_image'):
            layout.prop(uv, 'show_grid_over_image', text='叠加网格')
        layout.prop(uv, 'lock_bounds', text='限制在图像内')
        if space.image:
            w, h = model_uv.resolution(context.active_object)
            layout.label(text=f'图像 {space.image.size[0]} × {space.image.size[1]} px')
            layout.label(text=f'UV 空间 {w} × {h}')
        layout.label(text='A 全选    G 移动    Tab 返回')


_CLASSES = (BlockBlendBoxMode, BlockBlendTemplate, BlockBlendNativeGrid,
            BlockBlendOpenUV, BlockBlendModelPanel, BlockBlendUVPanel)


def register():
    pixel_snap.register()
    bpy.types.Object.blockblend_pixel_size = bpy.props.FloatVectorProperty(
        name='尺寸 (px)', description='方块局部尺寸，单位为模型像素。箱型 UV 随尺寸更新',
        subtype='XYZ', size=3, precision=3, step=100, get=model_uv.dimensions, set=_set_size)
    bpy.types.Object.blockblend_uv_offset = bpy.props.FloatVectorProperty(
        name='UV 偏移', size=2, step=100, precision=3, get=lambda o:
            model_uv.current_offset(o) or (0, 0), set=_set_offset)
    bpy.types.Scene.blockblend_model_hint = bpy.props.StringProperty(options={'SKIP_SAVE'})
    for cls in _CLASSES:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)
    del bpy.types.Scene.blockblend_model_hint
    del bpy.types.Object.blockblend_pixel_size
    del bpy.types.Object.blockblend_uv_offset
    pixel_snap.unregister()

