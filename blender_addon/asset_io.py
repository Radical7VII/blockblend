"""File operations shared by Blender operators and the headless CLI."""
import base64
from pathlib import Path

from . import animlib, exporter_anim, exporter_bbmodel, exporter_geo, exporter_hitbox, loader

SUFFIXES = {'geo': '.geo.json', 'current': exporter_anim.SUFFIX, 'hitbox': exporter_hitbox.SUFFIX,
            'group': exporter_anim.SUFFIX, 'bbmodel': '.bbmodel'}


def load_model(path, texture=None):
    geometry, error = loader.load_geometry_dict(path)
    if error:
        raise ValueError(error)
    if texture:
        png = Path(texture)
        data = png.read_bytes()
        if not data.startswith(b'\x89PNG\r\n\x1a\n'):
            raise ValueError('需要 PNG 贴图')
        model = geometry['minecraft:geometry'][0] if 'minecraft:geometry' in geometry else geometry
        model['_blockblend_textures'] = [{'name': png.name, 'source': base64.b64encode(data).decode('ascii')}]
        for bone in model['bones']:
            for cube in bone.get('cubes', []):
                cube['texture'] = png.name
    return geometry


def export(scene, arm, kind, path, *, group=None, numeric=True, identifier='', bounds=None,
           payload=None, with_hitbox=True, hitbox_dir=None, fps=30, scale=1.0, batch=False):
    import bpy
    from . import molang_preview
    if kind == 'png':
        return exporter_bbmodel.export_png(exporter_bbmodel.textures(arm), path)
    if payload is None:
        payload = exporter_geo.snapshot(scene, arm, animations=kind != 'geo')
    size = arm.get('blockblend_texture_size', [16, 16])
    if kind == 'geo':
        content = exporter_geo.geometry(payload, arm.name, identifier, bounds, size)
    elif kind == 'bbmodel':
        aliases = {}
        images = exporter_bbmodel.textures(arm, aliases)
        content = exporter_bbmodel.project(payload, arm.name, images, identifier, size, aliases=aliases)
        from .cube_render import SIDES
        for texture in content['textures']:
            image = bpy.data.images.get(texture['name'])
            if image and image.get(SIDES) in ('front', 'double'):
                texture['render_sides'] = image[SIDES]
        variables = molang_preview.variable_text(scene, arm)
        if variables:
            content['animation_variable_placeholders'] = variables
            content['variable_placeholders'] = variables
        if getattr(arm, 'blockblend_inputs', ()):
            from .preview_ui import button_data
            content['variable_placeholder_buttons'] = button_data(arm)
        elif arm.get('blockblend_placeholder_buttons'):
            import json
            content['variable_placeholder_buttons'] = json.loads(arm['blockblend_placeholder_buttons'])
        group_names = {e['id']: a.get('export_group') for e, a in animlib.action_entries(bpy.data, arm) if a}
        for source, animation in zip(payload['animations'], content['animations']):
            group_name = group_names.get(source['id'])
            if group_name:
                animation['group_name'] = group_name
        from . import controller_nodes, controllers
        groups = controller_nodes.trees(arm)
        if groups:
            content['animation_controllers'] = controllers.to_project(*controller_nodes.export_document(groups))
        if getattr(arm, 'blockblend_write_effect_paths', False):
            from .preview_assets import export_paths, write_project_files
            paths = {(a.kind, a.alias): bpy.path.abspath(a.path)
                     for a in arm.blockblend_effect_files if a.path}
            write_project_files(content, export_paths(
                paths, path, getattr(arm, 'blockblend_relative_effect_paths', False)))
    else:
        actions = {e['id']: a for e, a in animlib.action_entries(bpy.data, arm) if a is not None}
        groups = {uid: a.get('export_group', 'default') for uid, a in actions.items()}
        batch = kind == 'batch' or batch
        current = animlib.active_id(arm)
        single = kind == 'current' or (kind == 'hitbox' and not batch and not group)
        if single and not current:
            raise ValueError('请先选择一个动作')
        if kind == 'group' and not group:
            group = groups.get(current) or 'default'
        selection = dict(current=current if single else None, batch=batch,
                         group=group if kind in ('group', 'hitbox') and group else None)
        standalone = kind == 'hitbox'
        markers = [o for o in arm.children if exporter_hitbox.is_marker(o)] if standalone or with_hitbox else []

        def sidecar(target, animations):
            data = exporter_hitbox.bake(scene, arm, actions, animations, markers, fps=fps, scale=scale)
            if not data:
                return None
            if not standalone:
                directory = Path(hitbox_dir) if hitbox_dir else target.parent
                stem = target.name.removesuffix(exporter_anim.SUFFIX)
                target = directory / (stem + exporter_hitbox.SUFFIX)
            return target, data

        if standalone:
            files = []
            sets = exporter_anim.grouped(payload, path, groups, suffix=exporter_hitbox.SUFFIX, **selection)
            for target, animations in sets.items():
                extra = sidecar(target, animations)
                if extra:
                    exporter_geo.write_json(*extra)
                    files.append(target)
            return files
        from .controller_preview import entity_context
        return exporter_anim.export(payload, path, groups, **selection, numeric=numeric,
                                    context=entity_context(arm) if numeric else None,
                                    variables=molang_preview._parameters(scene, arm) if numeric else None,
                                    sidecar=sidecar if markers else None)
    exporter_geo.write_json(path, content)
    return [Path(path)]
