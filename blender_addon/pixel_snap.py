"""Snap the result of Blender's own object resize, without replacing its tools.

Blender's increment is a ratio (0.1), and Grid constrains the reference point.
Neither guarantees an integer model dimension for each object in a selection.
This hook runs only during a live object resize; ordinary edits, file loading,
animation playback, and the UV editor never pass through the scaling code.
"""
import math

from . import box_uv, cube_render, model_uv, serialize_mc, texture_template

_session = {}
_busy = False
_PENDING = '_blockblend_resize_uv'
_editors = {}


def snapped_size(size, step=1.0):
    if not size or not math.isfinite(size):
        return size
    # Half way between two sizes, favor the one farther from collapse.
    return math.copysign(max(1, math.floor(abs(size)/step + .500001))*step, size)


def snap_factor(factor, width, sign, inflate, step=1.0):
    """Snap the signed Bedrock size before inflate. Preserve object reflection."""
    if width < 1e-7 or not math.isfinite(factor):
        return factor
    logical = sign*width*abs(factor) - 2*inflate
    desired = snapped_size(logical, step)
    if sign*(desired+2*inflate) <= 1e-6:
        # Do not flip/collapse the rendered shell as a side effect of rounding.
        desired = sign*(math.floor(-2*sign*inflate/step+1e-6)+1)*step
    return math.copysign(abs(desired + 2*inflate)/width, factor)


def _modal(scene, context):
    window = context.window
    windows = (window,) if window else context.window_manager.windows
    for win in windows:
        if win.scene != scene:
            continue
        for op in getattr(win, 'modal_operators', ()):
            if op.bl_idname == 'TRANSFORM_OT_resize':
                return op.as_pointer()
    return None


def _native_view(context):
    """An untouched Blender cube opts in only while the BlockBlend tab is visible."""
    from .ui import SIDEBAR_CATEGORY
    area = context.area
    areas = (area,) if area else getattr(context.screen, 'areas', ())
    return any(a.type == 'VIEW_3D' and a.spaces.active.show_region_ui and
               any(r.type == 'UI' and getattr(r, 'active_panel_category', '') == SIDEBAR_CATEGORY
                   for r in a.regions) for a in areas)


class _Resize:
    def __init__(self, obj, scale):
        mesh = obj.data
        self.scale = scale
        self.refs = model_uv.faces(obj, scale)
        self.original = model_uv.dimensions_at_scale(obj, scale)
        self.inflate = serialize_mc.get_cube_inflate(obj)
        self.signs = cube_render.signs(self.original, self.inflate)
        self.extents = tuple(16*(max(v.co[i] for v in mesh.vertices)-min(v.co[i] for v in mesh.vertices))
                             for i in range(3))
        self.offset = (model_uv.current_offset(obj, self.original, refs=self.refs)
                       if mesh.users == 1 and getattr(mesh, 'is_editable', True) else None)
        self.last = self.scale
        if self.offset is not None:
            self.managed = texture_template.managed(obj)
            self.tex = model_uv.resolution(obj)
            self.mirror = obj['blockblend_bb'].get('mirror', False)
            self.layer = mesh.uv_layers.active.name
            self.loops = tuple(tuple(p.uv) for p in mesh.uv_layers.active.data)

    def apply(self, obj, step):
        scale = list(obj.scale)
        for i, axis in enumerate(model_uv.AXES if step else ()):
            if abs(scale[axis]-self.scale[axis]) <= 1e-6 or obj.lock_scale[axis]:
                continue
            scale[axis] = snap_factor(scale[axis], self.extents[axis],
                                       self.signs[i], self.inflate, step)
        if any(abs(a-b) > 1e-7 for a, b in zip(scale, obj.scale)):
            obj.scale = scale
        self.update_uv(obj)

    def update_uv(self, obj):
        now = tuple(obj.scale)
        if now == self.last or self.offset is None:
            return
        self.last = now
        layer = obj.data.uv_layers.get(self.layer)
        if layer is None or len(layer.data) != len(self.loops):
            return
        if now == self.scale:
            if _PENDING in obj:
                del obj[_PENDING]
            for point, uv in zip(layer.data, self.loops):
                point.uv = uv
        else:
            size = model_uv.dimensions(obj)
            layout = box_uv.islands(obj.name, size, self.mirror)
            if not layout[0].box:
                # Avoid erasing an island on very small or folded signed nets.
                for point, uv in zip(layer.data, self.loops):
                    point.uv = uv
            else:
                offset = model_uv.resized_offset(self.offset, self.original, size, self.tex)
                mapping = box_uv.box_faces(size, offset, self.mirror)
                flipped = any(a*b < 0 for a, b in zip(now, self.scale))
                refs = model_uv.faces(obj) if flipped else self.refs
                model_uv.write_loops(layer, refs, mapping, self.tex)
                if self.managed and _PENDING not in obj:
                    # Blender records the transform's undo step before the
                    # final depsgraph callback. A redo replays this marker.
                    obj[_PENDING] = [*self.original, *self.offset]
        obj.data.update()
        serialize_mc.clear_size_cache()


def _finish(scene, objects):
    changes = {}
    for obj in objects:
        if obj and _PENDING in obj:
            values = tuple(obj[_PENDING])
            del obj[_PENDING]
            if model_uv.is_cube(obj) and model_uv.current_offset(obj) is not None:
                changes[obj] = (values[:3], values[3:])
    if changes:
        try:
            texture_template.reflow(scene, changes)
            scene.blockblend_model_hint = ''
        except (ValueError, RuntimeError, MemoryError) as exc:
            scene.blockblend_model_hint = str(exc) or '贴图过大，请降低倍率'


def _restore(_source):
    import bpy
    scene = bpy.context.scene
    if scene and bpy.context.mode == 'OBJECT':
        _finish(scene, scene.objects)
    # Image editors are not part of Blender's undo snapshot. When an undo
    # removes the last image ID, a pinned editor otherwise stays empty.
    if scene and _editors:
        from . import texture_canvas as canvas
        by_id = {getattr(o, 'session_uid', o.name): o for o in scene.objects}
        for window in bpy.context.window_manager.windows:
            for area in window.screen.areas:
                if area.type != 'IMAGE_EDITOR' or area.as_pointer() not in _editors:
                    continue
                users, pin = _editors[area.as_pointer()]
                for uid in users:
                    obj = by_id.get(uid)
                    if obj and obj.type == 'MESH' and (image := canvas.face_image(obj)):
                        area.spaces.active.image = image
                        area.spaces.active.use_image_pin = pin
                        area.tag_redraw()
                        break
    _editors.clear()


def _before_history(_source):
    import bpy
    from . import texture_canvas as canvas
    _clear()
    scene = bpy.context.scene
    if not scene or bpy.context.mode != 'OBJECT':
        return
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type != 'IMAGE_EDITOR':
                continue
            space = area.spaces.active
            if space.image and canvas.RESOLUTION in space.image:
                users = [getattr(obj, 'session_uid', obj.name) for obj in scene.objects if obj.type == 'MESH'
                         and obj.get('blockblend_bb') and canvas.face_image(obj) == space.image]
                _editors[area.as_pointer()] = users, space.use_image_pin


def _update(scene, graph):
    global _busy
    if _busy or not (scene.blockblend_snap_dimensions or scene.blockblend_fit_atlas):
        return
    import bpy
    context = bpy.context
    if context.mode != 'OBJECT' or context.scene != scene:
        return
    key = scene.as_pointer()
    op = _modal(scene, context)
    if not op and key not in _session:
        return
    _busy = True
    try:
        previous, batch = _session.get(key, (None, {}))
        if previous != op:
            # Esc restores the scale via Blender. Restore the exact original
            # loop floats here, so cancellation leaves the UVs untouched too.
            for name, action in batch.items():
                obj = scene.objects.get(name)
                if model_uv.is_cube(obj) and tuple(obj.scale) == action.scale:
                    action.update_uv(obj)
            _session.pop(key, None)
            _finish(scene, (scene.objects.get(name) for name in batch))
            if not op:
                return
            batch = {}
            # Gizmos can apply their first delta before the first graph update.
            # During update_pre the evaluated copy still holds the scale at
            # mouse-down. Use only its transform, never the modified geometry.
            depsgraph = context.view_layer.depsgraph
            native = _native_view(context)
            for obj in context.selected_editable_objects:
                if (not native and not obj.get('blockblend_bb', {}).get('size')):
                    continue
                if (not model_uv.is_cube(obj) or obj.mode != 'OBJECT' or len(obj.data.vertices) != 8
                        or obj.data.shape_keys):
                    continue
                if not scene.blockblend_snap_dimensions and not texture_template.managed(obj):
                    continue
                try:
                    scale = tuple(obj.evaluated_get(depsgraph).scale)
                    batch[obj.name] = _Resize(obj, scale)
                except ValueError:
                    continue
            _session[key] = op, batch
        step = float(scene.blockblend_grid_step) if scene.blockblend_snap_dimensions else None
        for name, action in batch.items():
            obj = scene.objects.get(name)
            if obj and obj.mode == 'OBJECT':
                action.apply(obj, step)
    finally:
        _busy = False


def _clear(_source=None, _context=None):
    _session.clear()
    _editors.clear()


def register():
    import bpy
    from bpy.app import handlers
    bpy.types.Scene.blockblend_fit_atlas = bpy.props.BoolProperty(
        name='缩放时调整贴图', default=True,
        description='确认缩放后更新自动生成的箱型贴图，按当前尺寸规则扩展或裁掉多余的透明边')
    bpy.types.Scene.blockblend_snap_dimensions = bpy.props.BoolProperty(
        name='缩放时对齐像素', default=True, update=_clear,
        description='使用原生 S 或缩放手柄时，按方块的实际边长吸附。保留外扩和未变动的轴')
    bpy.types.Scene.blockblend_grid_step = bpy.props.EnumProperty(
        name='尺寸步长', default='1', items=(('1', '1 px', '整像素'),
            ('0.5', '½ px', '半像素'), ('0.25', '¼ px', '四分之一像素'),
            ('0.125', '⅛ px', '八分之一像素')))
    if not bpy.app.background:
        handlers.depsgraph_update_pre.append(handlers.persistent(_update))
        handlers.load_pre.append(handlers.persistent(_clear))
        handlers.undo_pre.append(handlers.persistent(_before_history))
        handlers.redo_pre.append(handlers.persistent(_before_history))
        handlers.undo_post.append(handlers.persistent(_restore))
        handlers.redo_post.append(handlers.persistent(_restore))
    handlers.load_pre.append(handlers.persistent(texture_template.clear_previews))


def unregister():
    import bpy
    from bpy.app import handlers
    for bucket, fn in ((handlers.depsgraph_update_pre, _update),
                       (handlers.load_pre, _clear), (handlers.undo_pre, _before_history),
                       (handlers.redo_pre, _before_history),
                       (handlers.undo_post, _restore), (handlers.redo_post, _restore),
                       (handlers.load_pre, texture_template.clear_previews)):
        if fn in bucket:
            bucket.remove(fn)
    _clear()
    texture_template.clear_previews()
    del bpy.types.Scene.blockblend_grid_step
    del bpy.types.Scene.blockblend_fit_atlas
    del bpy.types.Scene.blockblend_snap_dimensions

