"""BlockBlend's persistent asset editor, registered as a Blender node-space subtype.

There is no node data to edit. The window region draws the resource catalog and
the header owns native Blender search, path and category controls.
"""
import json
from pathlib import Path
from time import monotonic

import bpy
import gpu

from . import workspace_canvas
from .workspace_canvas import Canvas
from .workspace_browser import Layout
from . import workspace_ui as ui, workspace_thumbs
from .ui import _prefs, _split_editor

TYPE = 'BlockBlendAssetTree'
_handler = None
_native_header = None
_keys = []
_click = None
_drag = None
_views = {}
_opened_scenes = set()


class BlockBlendAssetTree(bpy.types.NodeTree):
    bl_idname = TYPE
    bl_label = 'BlockBlend 组件资产'
    bl_icon = 'ASSET_MANAGER'


def active(context):
    return getattr(context.space_data, 'tree_type', None) == TYPE


def redraw(context):
    for window in context.window_manager.windows:
        for area in window.screen.areas:
            if area.ui_type == TYPE:
                area.tag_redraw()


def _redraw_update(self, context):
    redraw(context)


def default_size(scene):
    return scene.get('bb_asset_size', getattr(_prefs(), 'workspace_default_size', 96))


def _open_directory(scene):
    """Use the same source when opening a split or choosing our Editor Type."""
    _opened_scenes.add(scene.as_pointer())
    if not scene.blockblend_directory:
        default = getattr(_prefs(), 'workspace_directory', '')
        if not default:
            return
        scene.blockblend_directory = default
    if scene.blockblend_models and scene.blockblend_models[0].resources:
        return
    try:
        bpy.ops.blockblend.scan_models()
    except RuntimeError:
        # scan_models already reports the reason in the directory popover.
        if not scene.blockblend_scan_status:
            raise


def _open_visible_directories():
    # Direct editor switches don't run our operator. Blender forbids changing
    # scene data in draw(), so resolve the live window again in this timer.
    for window in bpy.context.window_manager.windows:
        if window.scene.as_pointer() in _opened_scenes:
            continue
        area = next((a for a in window.screen.areas if a.ui_type == TYPE), None)
        if area:
            with bpy.context.temp_override(window=window, area=area):
                _open_directory(bpy.context.scene)
                area.tag_redraw()


def show_details():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.ui_type != TYPE:
                continue
            state = _views.get(area.spaces.active.as_pointer())
            if state and not state.details:
                panel = next((r for r in area.regions if r.type == 'UI' and r.width > 1), None)
                if panel and panel.active_panel_category != 'UNSUPPORTED':
                    state.details = True
                    with bpy.context.temp_override(window=window, area=area, region=panel):
                        panel.active_panel_category = '资产'
                    area.tag_redraw()


class BLOCKBLEND_OT_open_editor(bpy.types.Operator):
    bl_idname = 'blockblend.open_asset_editor'
    bl_label = '打开组件资产编辑器'
    bl_description = '在独立分区浏览工作目录，再次点击复用已有分区'

    def execute(self, context):
        area = next((a for a in context.screen.areas if a.ui_type == TYPE), None)
        if not area:
            area = context.area
            if not area or area.type != 'VIEW_3D':
                area = next((a for a in context.screen.areas if a.type == 'VIEW_3D'), area)
            if not area or area.type in {'TOPBAR', 'STATUSBAR'}:
                self.report({'WARNING'}, '请从编辑器类型菜单选择 BlockBlend 组件资产')
                return {'CANCELLED'}
            if area.type == 'VIEW_3D' and not bpy.app.background:
                wide = area.width > area.height * 1.65
                with context.temp_override(area=area):
                    area = _split_editor(context, vertical=wide, factor=.48 if wide else .46)
                if not area:
                    self.report({'WARNING'}, '请从区域左上角的编辑器类型菜单选择 BlockBlend 组件资产')
                    return {'CANCELLED'}
            area.ui_type = TYPE
            area.spaces.active.show_region_ui = False
            area.spaces.active.show_region_toolbar = False
        _open_directory(context.scene)
        area.tag_redraw()
        return {'FINISHED'}


class BLOCKBLEND_OT_asset_directory(bpy.types.Operator):
    bl_idname = 'blockblend.asset_directory'
    bl_label = '选择组件目录'
    bl_description = '浏览文件夹，确认新目录后扫描其中的模型'
    directory: bpy.props.StringProperty(subtype='DIR_PATH')

    def invoke(self, context, event):
        self.directory = context.scene.blockblend_directory or getattr(_prefs(), 'workspace_directory', '')
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        return bpy.ops.blockblend.library_switch(path=self.directory)


class BLOCKBLEND_OT_library_switch(bpy.types.Operator):
    bl_idname = 'blockblend.library_switch'
    bl_label = '切换组件目录'
    path: bpy.props.StringProperty(options={'SKIP_SAVE'})

    @classmethod
    def description(cls, context, properties):
        return f'切换组件目录并扫描模型\n{bpy.path.abspath(properties.path)}'

    def execute(self, context):
        scene = context.scene
        directory = Path(bpy.path.abspath(self.path))
        if not self.path or not directory.is_dir():
            self.report({'WARNING'}, '目录不可用，请重新选择组件目录')
            return {'CANCELLED'}
        if scene.blockblend_directory and directory == Path(bpy.path.abspath(scene.blockblend_directory)):
            # A manually typed path may still be waiting for its first scan.
            if scene.blockblend_models or scene.blockblend_scan_status:
                return {'FINISHED'}
        else:
            scene.blockblend_directory = self.path
        return bpy.ops.blockblend.scan_models()


class BLOCKBLEND_MT_asset_library(bpy.types.Menu):
    bl_label = 'Library'

    def draw(self, context):
        scene, layout = context.scene, self.layout
        paths = [scene.blockblend_directory, getattr(_prefs(), 'workspace_directory', '')]
        for arm in scene.objects:
            if arm.type == 'ARMATURE' and ui.LINK in arm:
                paths.append(json.loads(arm[ui.LINK])['key'][0])
        seen = set()
        for path in filter(None, paths):
            directory = Path(bpy.path.abspath(path))
            if directory in seen:
                continue
            seen.add(directory)
            name = ui.directory_label(directory)
            if path == scene.blockblend_directory:
                layout.label(text=name, icon='CHECKMARK', translate=False)
            else:
                layout.operator('blockblend.library_switch', text=name, icon='FILE_FOLDER',
                                translate=False).path = path
        if seen:
            layout.separator()
        layout.operator_context = 'INVOKE_DEFAULT'
        layout.operator('blockblend.asset_directory', text='选择组件目录…', icon='FILE_FOLDER')
        layout.operator('blockblend.scan_models', text='刷新', icon='FILE_REFRESH')


def _command(layout, action, title, icon='NONE'):
    layout.operator('blockblend.browser_action', text=title, icon=icon).action = action


class BLOCKBLEND_MT_asset_view(bpy.types.Menu):
    bl_label = 'View'

    def draw(self, context):
        layout = self.layout
        layout.prop(context.scene, 'blockblend_show_catalog', text='Toolbar')
        layout.prop(context.space_data, 'show_region_ui', text='Sidebar')
        layout.separator()
        _command(layout, 'REVEAL', 'Frame Selected')
        _command(layout, 'BIGGER', 'Zoom In', 'ZOOM_IN')
        _command(layout, 'SMALLER', 'Zoom Out', 'ZOOM_OUT')
        _command(layout, 'RESET', '重置缩略图大小')
        layout.separator()
        layout.menu('INFO_MT_area')


class BLOCKBLEND_MT_asset_select(bpy.types.Menu):
    bl_label = 'Select'

    def draw(self, context):
        _command(self.layout, 'ALL', 'All')
        _command(self.layout, 'NONE', 'None')
        _command(self.layout, 'INVERT', 'Invert')
        self.layout.separator()
        self.layout.operator_context = 'INVOKE_REGION_WIN'
        self.layout.operator('blockblend.asset_box_select', text='Box Select', icon='BORDER_RECT')


class BLOCKBLEND_MT_asset_catalog(bpy.types.Menu):
    bl_label = 'Catalog'

    def draw(self, context):
        _command(self.layout, 'ROOT', '全部目录')
        _command(self.layout, 'PARENT', '上级目录')
        self.layout.separator()
        _command(self.layout, 'EXPAND', '全部展开')
        _command(self.layout, 'COLLAPSE', '全部折叠')


class BLOCKBLEND_MT_asset(bpy.types.Menu):
    bl_label = 'Asset'

    def draw(self, context):
        layout = self.layout
        selected = layout.column()
        selected.enabled = 0 <= context.scene.blockblend_model_index < len(context.scene.blockblend_models)
        selected.operator('blockblend.open_workspace_model', text='打开模型', icon='IMPORT').index = -1
        _command(selected, 'COPY_NAME', '复制模型标识', 'COPYDOWN')
        _command(selected, 'COPY_PATH', '复制文件路径', 'FILE')
        layout.separator()
        layout.operator('blockblend.save_workspace_model', text='写回活动模型', icon='FILE_TICK')
        layout.operator('blockblend.detach_workspace_model', text='解除活动模型关联', icon='UNLINKED')


class BLOCKBLEND_PT_asset_display(bpy.types.Panel):
    bl_space_type = 'NODE_EDITOR'
    bl_region_type = 'HEADER'
    bl_label = 'Display'
    bl_ui_units_x = 13

    def draw(self, context):
        scene = context.scene
        self.layout.prop(scene, 'blockblend_asset_display', expand=True)
        self.layout.prop(scene, 'blockblend_asset_size', text='Size', slider=True)
        self.layout.prop(scene, 'blockblend_asset_checker')
        self.layout.separator()
        self.layout.label(text='Sort By')
        self.layout.prop(scene, 'blockblend_asset_sort', expand=True)
        self.layout.prop(scene, 'blockblend_asset_reverse')


class BLOCKBLEND_PT_asset_filter(bpy.types.Panel):
    bl_space_type = 'NODE_EDITOR'
    bl_region_type = 'HEADER'
    bl_label = 'Filter'
    bl_ui_units_x = 11

    def draw(self, context):
        self.layout.label(text='显示模型')
        self.layout.column(align=True).prop(context.scene, 'blockblend_asset_category', expand=True)


class BLOCKBLEND_PT_asset_settings(bpy.types.Panel):
    bl_space_type = 'NODE_EDITOR'
    bl_region_type = 'HEADER'
    bl_label = '组件资产'
    bl_ui_units_x = 17

    def draw(self, context):
        scene, layout = context.scene, self.layout
        layout.label(text='工作目录')
        row = layout.row(align=True)
        row.prop(scene, 'blockblend_directory', text='')
        row.operator('blockblend.scan_models', text='', icon='FILE_REFRESH')
        if scene.blockblend_scan_status:
            layout.label(text=scene.blockblend_scan_status, icon='INFO')
        layout.separator()
        layout.prop(scene, 'blockblend_show_catalog', text='显示目录')
        layout.prop(context.space_data, 'show_region_ui', text='显示资产详情')
        if ui.BLOCKBLEND_OT_detach_model.poll(context):
            layout.separator()
            ui.draw_active(layout, scene)


class BLOCKBLEND_PT_asset_info(bpy.types.Panel):
    bl_space_type = 'NODE_EDITOR'
    bl_region_type = 'UI'
    bl_category = '资产'
    bl_label = 'Asset'
    bl_order = -1

    @classmethod
    def poll(cls, context):
        return active(context)

    def draw(self, context):
        scene, layout = context.scene, self.layout
        if not 0 <= scene.blockblend_model_index < len(scene.blockblend_models):
            layout.label(text='未选中资产', icon='INFO')
            return
        item = scene.blockblend_models[scene.blockblend_model_index]
        info = json.loads(item.resources or '{}')
        layout.label(text=item.identifier, icon='OBJECT_DATA')
        ui.draw_path(layout, item.relative)
        layout.operator('blockblend.open_workspace_model', text='打开模型', icon='IMPORT').index = -1
        for note in info.get('notes', []):
            layout.label(text=note, icon='INFO')
        for field, title, icon in (('images', '贴图', 'IMAGE_DATA'), ('clips', '动画', 'ACTION')):
            items = info.get(field, ())
            if not items:
                continue
            if hasattr(layout, 'panel'):
                heading, body = layout.panel('bb_asset_'+field, default_closed=False)
            else:
                heading, body = layout.row(), layout.column()
            heading.label(text=f'{title}  {len(items)}', icon=icon)
            if body:
                for value in items:
                    if field == 'images':
                        ui.draw_texture(body, scene, value)
                    else:
                        body.label(text=value.removeprefix('animation.'), icon='ACTION')
        if ui.BLOCKBLEND_OT_detach_model.poll(context):
            layout.separator()
            layout.label(text='活动模型')
            ui.draw_active(layout, scene)


class BLOCKBLEND_MT_asset_menus(bpy.types.Menu):
    bl_label = ''

    def draw(self, context):
        for suffix in ('_view', '_select', '_library', '_catalog', ''):
            self.layout.menu('BLOCKBLEND_MT_asset'+suffix)


def header(self, context):
    if not active(context):
        if _native_header:
            _native_header(self, context)
        return
    layout, scene = self.layout, context.scene
    if _native_header:
        layout.template_header()
    width = context.area.width / context.preferences.system.ui_scale
    if width < 540:
        layout.menu('BLOCKBLEND_MT_asset_menus', text='', icon='COLLAPSEMENU')
    else:
        BLOCKBLEND_MT_asset_menus.draw_collapsible(context, layout)
    layout.separator_spacer()
    layout.prop_with_popover(scene, 'blockblend_asset_display', panel='BLOCKBLEND_PT_asset_display',
                             text='', icon_only=True)
    search = layout.row(align=True)
    search.ui_units_x = min(8, max(3, (width-190)/20))
    search.prop(scene, 'blockblend_model_search', text='', icon='VIEWZOOM')
    category = scene.blockblend_asset_category
    label = {'IMAGE': '有贴图', 'CLIP': '有动画', 'NONE': '未关联'}.get(category, '')
    layout.popover(panel='BLOCKBLEND_PT_asset_filter', text=label if width >= 630 else '', icon='FILTER')
    layout.popover(panel='BLOCKBLEND_PT_asset_settings', text='', icon='PREFERENCES')


def _view(context):
    key = context.space_data.as_pointer()
    if key not in _views:
        _views[key] = Layout(default_size(context.scene))
    return _views[key]


def current_view(context):
    state = _view(context)
    scene, region = context.scene, context.region
    if (scene.as_pointer() not in _opened_scenes and not bpy.app.background
            and not bpy.app.timers.is_registered(_open_visible_directories)):
        bpy.app.timers.register(_open_visible_directories)
    scale = context.preferences.system.ui_scale
    width, height = region.width/scale, region.height/scale
    if not context.space_data.show_region_ui:
        state.details = False
    if (not state.details and context.space_data.show_region_ui
            and not bpy.app.timers.is_registered(show_details)):
        bpy.app.timers.register(show_details, first_interval=.15)
    if context.preferences.system.use_region_overlap:
        width -= sum(r.width/scale for r in context.area.regions if r.type == 'UI' and r.width > 1)
    # Middle mouse and touch gestures use Blender's own View2D. Map its
    # delta to the same scroll and size values as the header and keyboard.
    view = region.view2d
    center = view.region_to_view(region.width//2, region.height//2)[1]
    units = abs(view.region_to_view(0, 100)[1] - view.region_to_view(0, 0)[1])/100
    if state.previous and units:
        old_units, old_center, dims = state.previous
        if dims == (region.width, region.height):
            if abs(old_units-units) > 1.e-5:
                state.size = min(256., max(32., state.size*old_units/units))
            else:
                state.scroll += (old_center-center)/(units*scale)
    state.previous = units, center, (region.width, region.height)
    left = scene.blockblend_catalog_width if scene.blockblend_show_catalog else 0
    state.arrange(ui.browser_index(scene), ui.matches(scene), scene.blockblend_model_index,
                  max(1, width), height, left, scene.blockblend_asset_display == 'LIST')
    return state


def draw():
    ctx = bpy.context
    if not active(ctx):
        return
    old = gpu.state.blend_get()
    try:
        gpu.state.blend_set('ALPHA')
        Canvas(ctx).draw(ctx, current_view(ctx))
        draw_drag()
    finally:
        gpu.state.blend_set(old)


def get_size(scene):
    space = bpy.context.space_data
    state = _views.get(space.as_pointer()) if space else None
    return round(state.size) if state else default_size(scene)


def set_size(scene, value):
    scene['bb_asset_size'] = value
    space = bpy.context.space_data
    if space and space.as_pointer() in _views:
        _views[space.as_pointer()].size = value


def viewport_at(window, x, y):
    """Use window coordinates across editors, excluding region overlays and headers."""
    def contains(rect):
        return rect.width > 1 and rect.height > 1 and (
            rect.x <= x < rect.x + rect.width and rect.y <= y < rect.y + rect.height)

    for area in window.screen.areas:
        if area.type != 'VIEW_3D' or not contains(area):
            continue
        if any(contains(r) and r.type in {'UI', 'TOOLS', 'HEADER', 'TOOL_HEADER',
                                        'ASSET_SHELF', 'ASSET_SHELF_HEADER'} for r in area.regions):
            return None
        for region in area.regions:
            if region.type == 'WINDOW' and contains(region):
                return area, region
    return None


def placement(context, x, y):
    from bpy_extras import view3d_utils
    region, rv = context.region, context.region_data
    pos = (x - region.x, y - region.y)
    cursor = context.scene.cursor.location
    direction = view3d_utils.region_2d_to_vector_3d(region, rv, pos)
    if abs(direction.z) > .08:
        origin = view3d_utils.region_2d_to_origin_3d(region, rv, pos, clamp=rv.view_distance * 2)
        distance = (cursor.z - origin.z) / direction.z
        if not rv.is_perspective or distance > 0:
            return origin + direction * distance
    # A front/side view has no useful intersection with the horizontal plane.
    return view3d_utils.region_2d_to_location_3d(region, rv, pos, cursor)


def draw_drag():
    context = bpy.context
    if _drag is None or context.window != _drag.window:
        return
    region = context.region
    x, y = _drag.x - region.x, _drag.y - region.y
    if not (0 <= x < region.width and 0 <= y < region.height):
        return
    old = gpu.state.blend_get()
    try:
        canvas = Canvas(context)
        x, y = x/canvas.scale + 15, y/canvas.scale + 8
        if _drag.pixels is not None:
            canvas.thumbnail(x, y+19, 60, _drag.pixels)
        canvas.rect(x, y, 146, 19, canvas.theme.space.back[:3])
        canvas.text(x+3, y+5, _drag.name, 140)
    finally:
        gpu.state.blend_set(old)


class AssetDrag:
    def __init__(self, context, item, event):
        self.window = context.window
        self.workspace = context.workspace
        self.name = item.identifier
        self.pixels = workspace_thumbs.request(ui.root(context.scene), item)
        self.handler = bpy.types.SpaceView3D.draw_handler_add(draw_drag, (), 'WINDOW', 'POST_PIXEL')
        self.window.cursor_modal_set('HAND_CLOSED')
        self.workspace.status_text_set('拖到 3D 视口松开以打开模型    ·    Esc 或右键取消')
        self.move(event)

    def move(self, event):
        self.x, self.y = event.mouse_x, event.mouse_y
        self.refresh()

    def refresh(self):
        for area in self.window.screen.areas:
            if area.type == 'VIEW_3D' or area.ui_type == TYPE:
                area.tag_redraw()

    def finish(self):
        global _drag
        _drag = None
        bpy.types.SpaceView3D.draw_handler_remove(self.handler, 'WINDOW')
        self.window.cursor_modal_restore()
        self.workspace.status_text_set(None)
        self.refresh()


def _zoom(scene, factor):
    scene.blockblend_asset_size = min(256, max(32, round(scene.blockblend_asset_size * factor)))


def action(context, command):
    scene, view = context.scene, _view(context)
    indices = ui.matches(scene)
    if command in {'BIGGER', 'SMALLER'}:
        _zoom(scene, 1.2 if command == 'BIGGER' else 1/1.2)
    elif command == 'RESET':
        scene.blockblend_asset_size = getattr(_prefs(), 'workspace_default_size', 96)
    elif command == 'REVEAL':
        view.reveal()
    elif command in {'ALL', 'NONE', 'INVERT'}:
        if command == 'INVERT':
            view.selected = set(indices)-view.selected
        else:
            view.selected = set(indices) if command == 'ALL' else set()
        if view.selection not in view.selected:
            view.selection = next((i for i in indices if i in view.selected), -1)
        scene.blockblend_model_index = view.anchor = view.selection
    elif command == 'ROOT':
        scene.blockblend_asset_catalog = ''
    elif command == 'PARENT':
        scene.blockblend_asset_catalog = scene.blockblend_asset_catalog.rpartition('/')[0]
    elif command in {'EXPAND', 'COLLAPSE'}:
        view.closed = set() if command == 'EXPAND' else set(ui.browser_index(scene).children) | {''}
        view.tree_scroll = 0.
    elif command in {'COPY_NAME', 'COPY_PATH'}:
        items = [scene.blockblend_models[i] for i in indices if i in view.selected]
        if not items:
            return {'CANCELLED'}
        context.window_manager.clipboard = '\n'.join(
            item.identifier if command == 'COPY_NAME' else str(ui.root(scene)/item.relative) for item in items)
    redraw(context)
    return {'FINISHED'}


class BLOCKBLEND_OT_browser_action(bpy.types.Operator):
    bl_idname = 'blockblend.browser_action'
    bl_label = '浏览组件资产'
    bl_options = {'INTERNAL'}
    action: bpy.props.StringProperty(options={'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return active(context)

    def execute(self, context):
        return action(context, self.action)


def _xy(context, event):
    scale = context.preferences.system.ui_scale
    return event.mouse_region_x / scale, event.mouse_region_y / scale


def _box_select(context, view, extend=False, subtract=False):
    x0, y0, x1, y1 = view.box
    l, r = sorted((x0, x1))
    b, t = sorted((y0, y1))
    inside = [i for i, x, y in view.tiles() if
              x+3 <= r and y+3 <= t and x+view.pitch-3 >= l and y+view.step-3 >= b]
    if subtract:
        view.selected.difference_update(inside)
    elif extend:
        view.selected.update(inside)
    else:
        view.selected = set(inside)
    view.box = None
    view.selection = next((i for i in reversed(inside) if i in view.selected), next(iter(view.selected), -1))
    context.scene.blockblend_model_index = view.anchor = view.selection
    redraw(context)


class BLOCKBLEND_OT_asset_box_select(bpy.types.Operator):
    bl_idname = 'blockblend.asset_box_select'
    bl_label = 'Box Select'
    bl_options = {'INTERNAL'}

    @classmethod
    def poll(cls, context):
        return active(context)

    def invoke(self, context, event):
        context.window.cursor_modal_set('CROSSHAIR')
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def cancel(self, context):
        _view(context).box = None
        context.window.cursor_modal_restore()
        redraw(context)

    def modal(self, context, event):
        if event.type in {'ESC', 'RIGHTMOUSE', 'WINDOW_DEACTIVATE'}:
            self.cancel(context)
            return {'CANCELLED'}
        if event.type == 'TIMER':
            return {'PASS_THROUGH'}
        view = _view(context)
        x, y = _xy(context, event)
        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            view.box = x, y, x, y
        if view.box:
            view.box = (*view.box[:2], max(view.left, min(view.width, x)), min(view.height, max(0, y)))
            context.area.tag_redraw()
            if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
                context.window.cursor_modal_restore()
                _box_select(context, view, event.shift, event.ctrl)
                return {'FINISHED'}
        return {'RUNNING_MODAL'}


def _show_hint():
    pending = False
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.ui_type != TYPE:
                continue
            state = _views.get(area.spaces.active.as_pointer())
            if not state or not state.hover or state.hover[0] not in {'item', 'library', 'refresh', 'catalog'}:
                continue
            elapsed = monotonic()-state.hover_time
            if elapsed >= 3.8:
                state.hover = None
                state.hint = False
                area.tag_redraw()
                continue
            if not state.hint and elapsed >= .65:
                state.hint = True
                area.tag_redraw()
            pending = True
    return .15 if pending else None


def _hover(context, view, hit, x, y):
    moved = view.pointer and (abs(x-view.pointer[0]) > 4 or abs(y-view.pointer[1]) > 4)
    if hit != view.hover or (hit and moved):
        view.hover = hit
        view.hint = False
        view.pointer = x, y
        view.hover_time = monotonic()
        if hit and hit[0] in {'item', 'library', 'refresh', 'catalog'} and context.preferences.view.show_tooltips:
            if not bpy.app.timers.is_registered(_show_hint):
                bpy.app.timers.register(_show_hint, first_interval=.6)
        context.area.tag_redraw()


class BLOCKBLEND_OT_catalog_event(bpy.types.Operator):
    bl_idname = 'blockblend.catalog_event'
    bl_label = '浏览组件资产'
    bl_options = {'INTERNAL'}
    task = ''
    index = -1

    @classmethod
    def poll(cls, context):
        return active(context) and getattr(context.region, 'type', None) == 'WINDOW'

    def invoke(self, context, event):
        global _click
        scene = context.scene
        view = current_view(context)
        indices = view.indices
        x, y = _xy(context, event)
        hit = view.hit(x, y)
        if event.type == 'MOUSEMOVE':
            _hover(context, view, hit, x, y)
            return {'PASS_THROUGH'}
        _hover(context, view, None, x, y)
        previous, _click = _click, None
        kind, target = hit or ('blank', None)
        if event.type in {'WHEELUPMOUSE', 'WHEELDOWNMOUSE'}:
            direction = 1 if event.type == 'WHEELDOWNMOUSE' else -1
            if x < view.left:
                view.tree_scroll += direction*60
            elif event.ctrl:
                view.zoom_at(x, y)
                _zoom(scene, 1.2**(-direction))
            else:
                view.scroll += direction*(view.height*.8 if event.shift else max(34., view.step*.55))
        elif event.type == 'T':
            scene.blockblend_show_catalog = not scene.blockblend_show_catalog
        elif event.type == 'R':
            return bpy.ops.blockblend.scan_models()
        elif event.type == 'A':
            return action(context, 'NONE' if event.alt else 'ALL')
        elif event.type == 'I':
            return action(context, 'INVERT')
        elif event.type == 'C':
            return action(context, 'COPY_PATH' if event.shift else 'COPY_NAME')
        elif event.type == 'NUMPAD_PERIOD':
            return action(context, 'REVEAL')
        elif event.type == 'BACK_SPACE':
            return action(context, 'PARENT')
        elif event.type in {'PAGE_UP', 'PAGE_DOWN'}:
            view.scroll += view.height * (-.9 if event.type == 'PAGE_UP' else .9)
        elif event.type in {'LEFT_ARROW', 'RIGHT_ARROW', 'UP_ARROW', 'DOWN_ARROW', 'HOME', 'END'}:
            if not indices:
                return {'CANCELLED'}
            pos = indices.index(scene.blockblend_model_index) if scene.blockblend_model_index in indices else -1
            delta = {'LEFT_ARROW': -1, 'RIGHT_ARROW': 1, 'UP_ARROW': -view.columns,
                     'DOWN_ARROW': view.columns, 'HOME': -len(indices), 'END': len(indices)}
            target = indices[min(len(indices)-1, max(0, pos+delta[event.type]))]
            scene.blockblend_model_index = view.select(target, event.shift)
        elif event.type == 'RIGHTMOUSE':
            if kind == 'item' and target not in view.selected:
                scene.blockblend_model_index = view.select(target)
            if kind in {'catalog', 'expand'}:
                scene.blockblend_asset_catalog = target
            redraw(context)
            return bpy.ops.wm.call_menu(name='BLOCKBLEND_MT_asset_catalog' if x < view.left else 'BLOCKBLEND_MT_asset')
        elif event.type == 'LEFTMOUSE':
            if kind in {'library', 'refresh'}:
                # A menu opened on PRESS consumes that same click's RELEASE
                # as a selection of whichever row lies under the pointer.
                self.task = kind
                context.window_manager.modal_handler_add(self)
                return {'RUNNING_MODAL'}
            if kind == 'catalog':
                scene.blockblend_asset_catalog = target
                view.scroll = 0
            elif kind == 'expand':
                view.closed.symmetric_difference_update({target})
            elif kind in {'scroll', 'tree_scroll', 'resize'}:
                self.task = kind
                self.start = x, y
                self.before = view.left if kind == 'resize' else (
                    view.tree_scroll if kind == 'tree_scroll' else view.scroll)
                if kind == 'resize':
                    context.window.cursor_modal_set('SCROLL_X')
                else:
                    bottom, size, speed = view.bar(kind == 'tree_scroll')
                    if not bottom <= y <= bottom+size:
                        self.before += (bottom+size/2-y)*speed
                        setattr(view, kind, self.before)
                context.area.tag_redraw()
                context.window_manager.modal_handler_add(self)
                return {'RUNNING_MODAL'}
            elif kind == 'item':
                if event.ctrl or event.shift:
                    scene.blockblend_model_index = view.select(target, event.shift, event.ctrl)
                    redraw(context)
                    return {'FINISHED'}
                scene.blockblend_model_index = view.select(target)
                now = monotonic()
                identity = (context.area.as_pointer(), scene.blockblend_models[target].as_pointer())
                delay = context.preferences.inputs.mouse_double_click_time/1000
                self.double = bool(previous and previous[0] == identity and now-previous[1] <= delay)
                self.press = identity, now
                self.start = event.mouse_x, event.mouse_y
                self.task, self.index = 'item', target
                self.threshold = max(1, context.preferences.inputs.drag_threshold_mouse)
                redraw(context)
                context.window_manager.modal_handler_add(self)
                return {'RUNNING_MODAL'}
            elif kind == 'blank':
                if not scene.blockblend_directory:
                    return bpy.ops.blockblend.asset_directory('INVOKE_DEFAULT')
                self.task = 'box'
                view.box = x, y, x, y
                context.window_manager.modal_handler_add(self)
                return {'RUNNING_MODAL'}
        elif event.type in {'RET', 'NUMPAD_ENTER'}:
            if scene.blockblend_model_index in indices and bpy.ops.blockblend.open_workspace_model.poll():
                return bpy.ops.blockblend.open_workspace_model(index=scene.blockblend_model_index)
            self.report({'WARNING'}, '请选择模型，暂停同步并切换到物体模式')
            return {'CANCELLED'}
        redraw(context)
        return {'FINISHED'}

    def cancel(self, context):
        if self.task == 'resize':
            context.scene.blockblend_catalog_width = int(self.before)
            context.window.cursor_modal_restore()
        if self.task == 'box':
            _view(context).box = None
            redraw(context)
        if _drag is not None:
            _drag.finish()

    def modal(self, context, event):
        global _click, _drag
        if event.type in {'ESC', 'RIGHTMOUSE', 'WINDOW_DEACTIVATE'}:
            self.cancel(context)
            return {'CANCELLED'}
        if event.type not in {'MOUSEMOVE', 'LEFTMOUSE'}:
            return {'PASS_THROUGH'} if event.type == 'TIMER' else {'RUNNING_MODAL'}
        if self.task in {'library', 'refresh'}:
            if event.type != 'LEFTMOUSE' or event.value != 'RELEASE':
                return {'RUNNING_MODAL'}
            if _view(context).hit(*_xy(context, event)) != (self.task, None):
                return {'CANCELLED'}
            if not context.scene.blockblend_directory:
                bpy.ops.blockblend.asset_directory('INVOKE_DEFAULT')
            elif self.task == 'library':
                bpy.ops.wm.call_menu(name='BLOCKBLEND_MT_asset_library')
            else:
                return bpy.ops.blockblend.scan_models()
            return {'FINISHED'}
        if self.task != 'item':
            view = _view(context)
            x, y = _xy(context, event)
            if self.task == 'resize':
                context.scene.blockblend_catalog_width = round(min(view.width-135, max(132, x)))
            elif self.task == 'box':
                view.box = (*view.box[:2], max(x, view.left), min(view.height, max(0, y)))
            else:
                _, _, speed = view.bar(self.task == 'tree_scroll')
                setattr(view, self.task, self.before+(self.start[1]-y)*speed)
            redraw(context)
            if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
                if self.task == 'resize':
                    context.window.cursor_modal_restore()
                if self.task == 'box':
                    _box_select(context, view, event.shift, event.ctrl)
                return {'FINISHED'}
            return {'RUNNING_MODAL'}
        items = context.scene.blockblend_models
        if self.index >= len(items) or items[self.index].as_pointer() != self.press[0][1]:
            self.cancel(context)
            return {'CANCELLED'}
        x, y = event.mouse_x, event.mouse_y
        if _drag is None and max(abs(x-self.start[0]), abs(y-self.start[1])) >= self.threshold:
            _drag = AssetDrag(context, items[self.index], event)
        if event.type == 'MOUSEMOVE':
            if _drag:
                _drag.move(event)
            return {'RUNNING_MODAL'}
        if event.value != 'RELEASE':
            return {'RUNNING_MODAL'}
        if _drag is None:
            if not self.double:
                _click = self.press
                return {'FINISHED'}
            if bpy.ops.blockblend.open_workspace_model.poll():
                return bpy.ops.blockblend.open_workspace_model(index=self.index)
        else:
            _drag.finish()
            target = viewport_at(context.window, x, y)
            if target is None:
                return {'CANCELLED'}
            area, region = target
            with context.temp_override(area=area, region=region):
                if bpy.ops.blockblend.open_workspace_model.poll():
                    point = placement(context, x, y)
                    return bpy.ops.blockblend.open_workspace_model(index=self.index, drop_location=point)
        self.report({'WARNING'}, '请暂停实时同步并切换到物体模式')
        return {'CANCELLED'}


CLASSES = (BlockBlendAssetTree, BLOCKBLEND_OT_open_editor, BLOCKBLEND_OT_asset_directory,
           BLOCKBLEND_OT_library_switch, BLOCKBLEND_OT_browser_action, BLOCKBLEND_OT_asset_box_select,
           BLOCKBLEND_MT_asset_view, BLOCKBLEND_MT_asset_select, BLOCKBLEND_MT_asset_library,
           BLOCKBLEND_MT_asset_catalog, BLOCKBLEND_MT_asset, BLOCKBLEND_MT_asset_menus, BLOCKBLEND_PT_asset_display,
           BLOCKBLEND_PT_asset_filter, BLOCKBLEND_PT_asset_settings, BLOCKBLEND_PT_asset_info,
           BLOCKBLEND_OT_catalog_event)


@bpy.app.handlers.persistent
def _clear_browser(*_):
    global _click
    if _drag is not None:
        _drag.finish()
    _click = None
    for callback in (show_details, _show_hint, _open_visible_directories):
        if bpy.app.timers.is_registered(callback):
            bpy.app.timers.unregister(callback)
    _opened_scenes.clear()
    _views.clear()
    workspace_canvas.clear()
    ui.clear_cache()


def register():
    global _handler, _native_header
    bpy.types.Scene.blockblend_show_catalog = bpy.props.BoolProperty(
        name='显示目录', default=True, update=_redraw_update)
    bpy.types.Scene.blockblend_catalog_width = bpy.props.IntProperty(
        name='目录宽度', default=240, min=132, max=640, update=_redraw_update)
    bpy.types.Scene.blockblend_asset_display = bpy.props.EnumProperty(
        name='显示方式', items=[('GRID', '缩略图', '', 'IMGDISPLAY', 0),
                             ('LIST', '列表', '', 'SHORTDISPLAY', 1)], update=_redraw_update)
    bpy.types.Scene.blockblend_asset_size = bpy.props.IntProperty(
        name='缩略图大小', min=32, max=256, default=96, get=get_size, set=set_size,
        update=_redraw_update)
    bpy.types.Scene.blockblend_asset_checker = bpy.props.BoolProperty(
        name='透明棋盘格', description='在缩略图下显示棋盘格，检查贴图的透明与半透明区域', default=False,
        update=_redraw_update)
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.app.handlers.load_pre.append(_clear_browser)
    # Preserve native node headers and third-party extensions in their original
    # order. Only route Blender's built-in controls for our own editor subtype.
    node_header = bpy.types.NODE_HT_header
    node_header.append(header)
    callbacks = getattr(node_header.draw, '_draw_funcs', ())
    for index, func in enumerate(callbacks):
        if getattr(func, '__module__', '') == 'bl_ui.space_node' and getattr(func, '__qualname__', '') == 'NODE_HT_header.draw':
            _native_header = func
            node_header.remove(header)
            callbacks[index] = header
            break
    if bpy.app.background:
        return
    _handler = bpy.types.SpaceNodeEditor.draw_handler_add(draw, (), 'WINDOW', 'POST_PIXEL')
    config = bpy.context.window_manager.keyconfigs.addon
    if config:
        keymap = config.keymaps.new(name='Node Editor', space_type='NODE_EDITOR')

        def bind(km, event, operator='blockblend.catalog_event', value='PRESS', **options):
            binding = km.keymap_items.new(operator, event, value, head=True, **options)
            _keys.append((km, binding))

        generic = config.keymaps.new(name='Node Generic', space_type='NODE_EDITOR')
        bind(generic, 'T')
        for event in ('LEFTMOUSE', 'RIGHTMOUSE', 'RET', 'NUMPAD_ENTER', 'HOME', 'END',
                      'PAGE_UP', 'PAGE_DOWN', 'BACK_SPACE', 'R', 'A', 'NUMPAD_PERIOD'):
            bind(keymap, event)
        bind(keymap, 'MOUSEMOVE', value='ANY', any=True)
        bind(keymap, 'B', 'blockblend.asset_box_select')
        bind(keymap, 'A', alt=True)
        bind(keymap, 'I', ctrl=True)
        bind(keymap, 'C', ctrl=True)
        bind(keymap, 'C', ctrl=True, shift=True)
        for mods in ({'shift': True}, {'ctrl': True}, {'ctrl': True, 'shift': True}):
            bind(keymap, 'LEFTMOUSE', **mods)
        frames = config.keymaps.new(name='Frames', space_type='EMPTY')
        for event in ('LEFT_ARROW', 'RIGHT_ARROW', 'UP_ARROW', 'DOWN_ARROW'):
            bind(frames, event, repeat=True)
            bind(frames, event, shift=True, repeat=True)
        # Use file browser wheel scrolling and Ctrl+wheel sizing. Middle
        # mouse, +/- and trackpad gestures still use Blender's View2D.
        view = config.keymaps.new(name='View2D', space_type='EMPTY')
        for event in ('WHEELUPMOUSE', 'WHEELDOWNMOUSE'):
            bind(view, event)
            bind(view, event, ctrl=True)
            bind(view, event, shift=True)


def unregister():
    global _handler, _native_header
    if _clear_browser in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.remove(_clear_browser)
    _clear_browser()
    for keymap, key in _keys:
        keymap.keymap_items.remove(key)
    _keys.clear()
    if _handler is not None:
        bpy.types.SpaceNodeEditor.draw_handler_remove(_handler, 'WINDOW')
        _handler = None
    callbacks = getattr(bpy.types.NODE_HT_header.draw, '_draw_funcs', ())
    if _native_header and header in callbacks:
        callbacks[callbacks.index(header)] = _native_header
    else:
        bpy.types.NODE_HT_header.remove(header)
    _native_header = None
    del bpy.types.Scene.blockblend_asset_display, bpy.types.Scene.blockblend_catalog_width
    del bpy.types.Scene.blockblend_show_catalog
    del bpy.types.Scene.blockblend_asset_size, bpy.types.Scene.blockblend_asset_checker
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
