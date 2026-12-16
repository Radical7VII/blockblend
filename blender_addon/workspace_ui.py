"""Bind a component directory to a scene. Source identity travels with the rig."""
import json
import hashlib
from pathlib import Path
from collections import defaultdict
from uuid import uuid4

import bpy
import bpy.utils.previews
from bpy.props import BoolProperty, CollectionProperty, EnumProperty, FloatVectorProperty, IntProperty, StringProperty

from . import animlib, exporter_anim, exporter_geo, jsonimport, workspace, workspace_assets, workspace_browser, workspace_thumbs
from .ui import _prefs

LINK = 'blockblend_workspace_source'
BASE = 'blockblend_workspace_snapshot'
ASSETS = 'blockblend_workspace_assets'
_icons = None
_indices = {}


def directory_label(path):
    """Use the component name for pack roots in the picker and its menu."""
    if path.name.lower() in {'rp', 'resource_pack', 'resource_packs'} and path.parent.name:
        return path.parent.name
    return path.name or str(path)


def root(scene):
    if not scene.blockblend_directory:
        raise ValueError('请先选择工作目录')
    return Path(bpy.path.abspath(scene.blockblend_directory)).resolve()


def clear_cache():
    _indices.clear()
    if _icons is not None:
        _icons.clear()
    workspace_thumbs.clear()


def clear_index(scene, context):
    _indices.pop(scene.as_pointer(), None)
    scene.blockblend_models.clear()
    scene.blockblend_model_index = 0
    scene.blockblend_scan_status = ''
    scene.blockblend_model_search = ''
    scene.blockblend_asset_catalog = ''
    if _icons is not None:
        _icons.clear()
    workspace_thumbs.clear()


def browser_index(scene):
    key = scene.as_pointer()
    models = scene.blockblend_models
    identity = (scene.blockblend_directory, len(models), models[0].as_pointer() if models else 0)
    if key not in _indices or _indices[key][0] != identity:
        _indices[key] = identity, workspace_browser.Index(models)
    return _indices[key][1]


def matches(scene):
    return browser_index(scene).matches(
        scene.blockblend_asset_catalog, scene.blockblend_asset_category, scene.blockblend_model_search,
        scene.blockblend_asset_sort, scene.blockblend_asset_reverse)


def select_match(scene, context):
    from .workspace_editor import redraw
    scene.blockblend_model_index = next(iter(matches(scene)), -1)
    redraw(context)


class BlockBlendWorkspaceItem(bpy.types.PropertyGroup):
    relative: StringProperty()
    slot: IntProperty()
    identifier: StringProperty()
    resources: StringProperty()
    has_image: BoolProperty()
    has_clip: BoolProperty()


class BLOCKBLEND_OT_scan_models(bpy.types.Operator):
    bl_idname = 'blockblend.scan_models'
    bl_label = '扫描工作目录'
    bl_description = '重新扫描当前目录，更新模型、贴图和动画列表'

    def execute(self, context):
        scene = context.scene
        try:
            directory = root(scene)
            rows, errors = workspace.scan(directory)
        except (OSError, ValueError) as exc:
            scene.blockblend_scan_status = str(exc)
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        search, catalog = scene.blockblend_model_search, scene.blockblend_asset_catalog
        previous = None
        if 0 <= scene.blockblend_model_index < len(scene.blockblend_models):
            old = scene.blockblend_models[scene.blockblend_model_index]
            previous = (old.relative, old.slot, old.identifier)
        clear_index(scene, context)
        catalogs = {}
        for relative, slot, identifier in rows:
            item = scene.blockblend_models.add()
            item.relative, item.slot, item.identifier = relative, slot, identifier
            item.name = f'{identifier}  ·  {relative}'
            path = directory / relative
            pack = workspace_assets.pack_root(directory, path)
            if pack not in catalogs:
                catalogs[pack] = workspace_assets.Catalog(directory, pack)
            resources = catalogs[pack].resolve(path, identifier)
            item.resources = json.dumps(resources)
            item.has_image, item.has_clip = bool(resources['images']), bool(resources['clips'])
        scene.blockblend_model_search = search
        scene.blockblend_asset_catalog = catalog if catalog in browser_index(scene).counts else ''
        select_match(scene, context)
        if previous in rows and rows.index(previous) in matches(scene):
            scene.blockblend_model_index = rows.index(previous)
        scene.blockblend_scan_status = f'{len(rows)} 个模型，{errors} 项读取失败'
        return {'FINISHED'}


def snapshot(context, arm, identifier, bindings):
    context.view_layer.update()
    if any(o.type == 'MESH' and not o.parent and o.get('blockblend_bb')
           and not o['blockblend_bb'].get('native') for o in context.scene.objects):
        raise ValueError('场景有未绑定的模型网格，请先绑定到所属骨架，避免混入源文件')
    payload = exporter_geo.snapshot(context.scene, arm, animations=bool(bindings))
    linked = {b['id']: b['name'] for b in bindings}
    clips = {}
    for anim in payload.get('animations', []):
        uid = anim['id']
        if uid in linked:
            name = linked[uid]
            data = exporter_anim.animation_file(payload, [dict(anim, name=name)], numeric=False)
            clips[uid] = data['animations'][name]
    geo = exporter_geo.geometry(payload, arm.name, identifier,
                                texture_size=arm.get('blockblend_texture_size', [16, 16]))
    ids = defaultdict(list)
    for cube in payload['cubes']:
        ids[cube['bone']].append(cube['id'])
    bones = geo['minecraft:geometry'][0]['bones']
    for bone, source in zip(bones, (b for b in payload['bones'] if b['id'] != 'bb_root')):
        for cube, uid in zip(bone.get('cubes', []), ids[source['id']]):
            cube['_uid'] = uid
    return bones, clips


def bind_material(arm, image):
    from .importer import _ensure_material_nodes
    mat = bpy.data.materials.new('BB · ' + image.name)
    _ensure_material_nodes(mat, image.name)
    if hasattr(mat, 'surface_render_method'):
        mat.surface_render_method = 'DITHERED'
    elif hasattr(mat, 'blend_method'):
        mat.blend_method = 'HASHED'
    for obj in arm.children:
        if obj.type == 'MESH' and not obj.data.materials:
            obj.data.materials.append(mat)
    arm['bb_workspace_material'] = mat.name


def show_active(scene, context):
    active = scene.blockblend_active_armature
    for obj in list(context.view_layer.objects):
        if obj is None:  # The view layer can still be rebuilding after a new import.
            continue
        arm = obj if obj.type == 'ARMATURE' else obj.parent
        if not arm or LINK not in arm:
            continue
        if scene.blockblend_isolate_models and active and LINK in active and arm != active:
            if not obj.hide_get():
                obj['blockblend_workspace_hidden'] = True
                obj.hide_set(True)
        elif obj.get('blockblend_workspace_hidden'):
            obj.hide_set(False)
            del obj['blockblend_workspace_hidden']


def activate(context, arm, *, frame=True):
    if arm.name not in context.view_layer.objects:
        raise ValueError('模型不在当前视图层')
    if getattr(context.space_data, 'local_view', None) and context.area.type == 'VIEW_3D':
        for obj in (arm, *arm.children_recursive):
            obj.local_view_set(context.space_data, True)
    for obj in context.selected_objects:
        obj.select_set(False)
    arm.hide_set(False)
    arm.select_set(True)
    context.view_layer.objects.active = arm
    context.scene.blockblend_active_armature = arm
    animlib.show_timeline(context.scene, arm)
    if not bpy.app.background:
        focus_view(context, arm, frame=frame)


def focus_view(context, arm, *, frame):
    from mathutils import Vector
    views = [a for a in context.screen.areas if a.type == 'VIEW_3D']
    if not views:
        return
    prefs = _prefs()
    view = context.area if context.area in views else max(views, key=lambda a: a.width*a.height)
    space = view.spaces.active
    if (arm.get('bb_workspace_material') and getattr(prefs, 'workspace_material_preview', True)
            and space.shading.type == 'SOLID'):
        space.shading.type = 'MATERIAL'
    rv = space.region_3d
    if not frame or not getattr(prefs, 'workspace_frame', True) or rv.view_perspective == 'CAMERA' or space.lock_object:
        return
    points = [obj.matrix_world @ Vector(corner) for obj in arm.children
              if obj.type == 'MESH' and obj.visible_get() for corner in obj.bound_box]
    if not points:
        return
    center = Vector([(min(axis) + max(axis)) / 2 for axis in zip(*points)])
    radius = max((point - center).length for point in points)
    aspect = view.width / max(1, view.height)
    rv.view_location = center
    rv.view_distance = max(.05, radius * 1.85 * max(aspect, 1/max(.1, aspect)) * space.lens/50)


class BLOCKBLEND_OT_open_model(bpy.types.Operator):
    bl_idname = 'blockblend.open_workspace_model'
    bl_label = '打开或切换模型'
    bl_options = {'UNDO'}
    index: IntProperty(default=-1, options={'SKIP_SAVE'})
    drop_location: FloatVectorProperty(size=3, subtype='TRANSLATION', options={'HIDDEN', 'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT' and not context.scene.blockblend_enabled

    def execute(self, context):
        scene = context.scene
        idx = self.index if self.index >= 0 else scene.blockblend_model_index
        if not 0 <= idx < len(scene.blockblend_models):
            return {'CANCELLED'}
        scene.blockblend_model_index = idx
        item = scene.blockblend_models[idx]
        job = None
        try:
            directory = root(scene)
            path = workspace.source(directory, item.relative)
            animlib.remember_timeline(scene, scene.blockblend_active_armature)
            key = [str(directory), item.relative, item.slot, item.identifier]
            for arm in scene.objects:
                if arm.type == 'ARMATURE' and LINK in arm and json.loads(arm[LINK])['key'] == key:
                    activate(context, arm)
                    return {'FINISHED'}
            _, _, model = workspace.read(path, item.slot, item.identifier)
            digest = workspace.fingerprint(model)
            if not item.resources:
                raise ValueError('工作目录列表来自旧版本，请重新扫描')
            assets = json.loads(item.resources)
            clips, bindings = workspace_assets.load_clips(directory, assets)
            images = workspace_assets.load_images(directory, assets)
            model['_blockblend_clips'] = clips
            order = {}
            for bone in model['bones']:
                for cube in bone.get('cubes', []):
                    cube['id'] = uuid4().hex
                    order[cube['id']] = len(order)
            job = jsonimport.GeometryImport(scene, {'minecraft:geometry': [model]}, with_armature=True)
            while not job.done:
                job.step(1 << 30)
            arm = job.armature
            arm.name = item.identifier
            if images:
                bind_material(arm, images[0])
            if bindings:
                for binding, action in zip(bindings, job._offline_job.created):
                    binding['id'] = action['blockblend_id']
            bones, snapshots = snapshot(context, arm, item.identifier, bindings)
            for binding in bindings:
                binding['base'] = snapshots[binding['id']]
            from .motion_files import mark_saved
            mark_saved(scene, arm, bindings)
            links = [dict(name=image.name, path=Path(image[workspace_assets.IMAGE_KEY]).relative_to(directory).as_posix())
                     for image in images]
            arm[ASSETS] = json.dumps(bindings)
            for bone in bones:
                bone.get('cubes', []).sort(key=lambda cube: order[cube['_uid']])
            arm[LINK] = json.dumps(dict(key=key, digest=digest, images=links, count=len(bindings)))
            arm[BASE] = json.dumps(bones)
            # Keep placement on the rig object alone. Rest-space geometry and
            # animation keys remain relative to the component's original origin.
            dropped = self.properties.is_property_set('drop_location')
            if dropped:
                arm.location = self.drop_location
                context.view_layer.update()
                arm['blockblend_workspace_placement'] = list(arm.matrix_world.translation)
            activate(context, arm, frame=not dropped)
            if assets['notes']:
                self.report({'WARNING'}, '；'.join(assets['notes'][:3]))
        except Exception as exc:
            if job:
                job.cancel()
            self.report({'ERROR'}, f'打开失败：{exc}')
            return {'CANCELLED'}
        return {'FINISHED'}


class BLOCKBLEND_OT_save_model(bpy.types.Operator):
    bl_idname = 'blockblend.save_workspace_model'
    bl_label = '保存活动模型到源文件'
    bl_description = '写回修改过的几何、贴图和动画，共享资源会影响所有引用它的模型。原文件旁保留上一版备份'

    @classmethod
    def poll(cls, context):
        arm = context.scene.blockblend_active_armature
        return (context.mode == 'OBJECT' and not context.scene.blockblend_enabled
                and arm is not None and LINK in arm)

    def execute(self, context):
        scene = context.scene
        arm = scene.blockblend_active_armature
        try:
            link = json.loads(arm[LINK])
            directory, relative, slot, identifier = link['key']
            if root(scene) != Path(directory) or arm.name not in scene.objects:
                raise ValueError('活动模型不属于当前工作目录或场景')
            path = workspace.source(directory, relative)
            bindings = json.loads(arm.get(ASSETS, '[]'))
            bones, snapshots = snapshot(context, arm, identifier, bindings)
            changes = []
            digest = workspace.save(path, slot, identifier, link['digest'], json.loads(arm[BASE]), bones, changes)
            workspace_assets.stage_clips(directory, bindings, snapshots, changes)
            updates = workspace_assets.stage_images(directory, link.get('images', []), changes)
            workspace.commit(changes)
            from .motion_files import mark_saved
            mark_saved(scene, arm, bindings)
            if changes:
                _icons.clear()
                workspace_thumbs.clear()
            for image, current, content in updates:
                image.pack(data=content, data_len=len(content))
                image['bb_png_pixels'] = current
                image['bb_png_digest'] = hashlib.sha256(content).hexdigest()
            arm[ASSETS] = json.dumps(bindings)
            link['digest'] = digest
            arm[LINK] = json.dumps(link)
            arm[BASE] = json.dumps(bones)
        except Exception as exc:
            self.report({'ERROR'}, f'保存失败：{exc}')
            return {'CANCELLED'}
        self.report({'INFO'}, f'已保存 {identifier} · 写入 {len(changes)} 个文件')
        return {'FINISHED'}


class BLOCKBLEND_OT_detach_model(bpy.types.Operator):
    bl_idname = 'blockblend.detach_workspace_model'
    bl_label = '解除关联并保留场景副本'
    bl_description = '保留当前模型和编辑，再次从列表打开时读取磁盘版本'
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        return BLOCKBLEND_OT_save_model.poll(context)

    def execute(self, context):
        arm = context.scene.blockblend_active_armature
        del arm[LINK], arm[BASE]
        if ASSETS in arm:
            del arm[ASSETS]
        return {'FINISHED'}


def draw_path(layout, relative):
    for part in Path(relative).parts:
        layout.label(text=part, icon='FILE_FOLDER' if part != Path(relative).name else 'FILE')


def draw_texture(layout, scene, relative):
    row = layout.row(align=True)
    try:
        path = workspace.source(root(scene), relative, '.png')
        key = str(path)
        if key not in _icons:
            _icons.load(key, key, 'IMAGE')
        row.template_icon(icon_value=_icons[key].icon_id, scale=1.8)
    except (ValueError, RuntimeError, OSError):
        row.label(text='', icon='ERROR')
    row.label(text=Path(relative).name)


class BLOCKBLEND_OT_asset_browser(bpy.types.Operator):
    bl_idname = 'blockblend.asset_browser'
    bl_label = 'BlockBlend · 组件资产浏览器'
    bl_description = '浏览工作目录，选择模型并加载关联贴图与动画'

    def invoke(self, context, event):
        return bpy.ops.blockblend.open_asset_editor()

    def execute(self, context):
        # Keep the script entry point for opening the selected resource.
        return bpy.ops.blockblend.open_workspace_model(index=context.scene.blockblend_model_index)


class BLOCKBLEND_OT_texture_variant(bpy.types.Operator):
    bl_idname = 'blockblend.workspace_texture'
    bl_label = '切换模型贴图'
    bl_options = {'UNDO'}
    index: IntProperty()

    def execute(self, context):
        arm = context.scene.blockblend_active_armature
        info = json.loads(arm[LINK])['images'][self.index]
        image = bpy.data.images.get(info['name'])
        mat = bpy.data.materials.get(arm.get('bb_workspace_material', ''))
        if not image or not mat:
            self.report({'WARNING'}, '找不到关联图像或材质')
            return {'CANCELLED'}
        from .importer import _ensure_material_nodes
        _ensure_material_nodes(mat, image.name)
        return {'FINISHED'}


def draw_active(layout, scene):
    arm = scene.blockblend_active_armature
    if not arm or LINK not in arm:
        return
    source = json.loads(arm[LINK])
    images = source.get('images', [])
    layout.label(text=Path(source['key'][1]).name, icon='FILE')
    layout.label(text=f"{len(images)} 张贴图 · {source.get('count', 0)} 条动画", icon='LINKED')
    if len(images) > 1:
        for i, image in enumerate(images):
            layout.operator('blockblend.workspace_texture', text=image['name'], icon='IMAGE_DATA').index = i
    layout.operator('blockblend.save_workspace_model', icon='FILE_TICK')


CLASSES = (BlockBlendWorkspaceItem, BLOCKBLEND_OT_scan_models, BLOCKBLEND_OT_open_model,
           BLOCKBLEND_OT_save_model, BLOCKBLEND_OT_detach_model, BLOCKBLEND_OT_texture_variant,
           BLOCKBLEND_OT_asset_browser)


def register():
    global _icons
    _icons = bpy.utils.previews.new()
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    scene = bpy.types.Scene
    scene.blockblend_asset_catalog = StringProperty(name='目录', update=select_match)
    scene.blockblend_asset_sort = EnumProperty(name='排序方式', items=[
        ('CATALOG', '按目录', ''), ('NAME', '按名称', ''), ('FILE', '按文件名', '')], update=select_match)
    scene.blockblend_asset_reverse = BoolProperty(name='反向排序', update=select_match)
    scene.blockblend_asset_category = EnumProperty(items=[
        ('ALL', '全部模型', ''), ('IMAGE', '有贴图', ''), ('CLIP', '有动画', ''),
        ('NONE', '未关联', '')], update=select_match)
    scene.blockblend_directory = StringProperty(name='组件或资源包目录', subtype='DIR_PATH', update=clear_index)
    scene.blockblend_models = CollectionProperty(type=BlockBlendWorkspaceItem)
    scene.blockblend_model_index = IntProperty()
    scene.blockblend_model_search = StringProperty(name='搜索标识或路径', update=select_match,
                                                   options={'TEXTEDIT_UPDATE'})
    scene.blockblend_scan_status = StringProperty()
    scene.blockblend_isolate_models = BoolProperty(name='只显示当前工作目录模型', get=lambda s: getattr(_prefs(), 'workspace_isolate', True))


def unregister():
    global _icons
    clear_cache()
    bpy.utils.previews.remove(_icons)
    _icons = None
    del bpy.types.Scene.blockblend_asset_category
    scene = bpy.types.Scene
    del scene.blockblend_asset_catalog, scene.blockblend_asset_sort, scene.blockblend_asset_reverse
    del scene.blockblend_isolate_models
    del scene.blockblend_model_search
    del scene.blockblend_scan_status, scene.blockblend_model_index, scene.blockblend_models, scene.blockblend_directory
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
