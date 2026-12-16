"""Blockbench signed cube extents and texture-sidedness in Blender.

Bedrock's default preview is two-sided. An explicitly front-only texture uses
the winding of Three.js BoxGeometry after setShape(from, to), including the
inside-out shell when an odd number of inflated extents are negative.
"""

SIDES = 'blockblend_render_sides'
INWARD = 'blockblend_inward'
ALPHA = 'BlockBlend Face Alpha'
GEOMETRY = 'BlockBlend Face Orientation'
PATH = 'BlockBlend Ray Direction'
VISIBLE = 'BlockBlend Visible Face'


def signs(size, inflate):
    return tuple(-1 if float(v) + 2 * float(inflate) < 0 else 1 for v in size)


def configure_material(mat, tex, mode):
    """Keep existing custom shaders intact. Cycles needs an explicit backface mask."""
    tree = mat.node_tree
    shader = next((n for n in tree.nodes if n.type == 'BSDF_PRINCIPLED'), None)
    if not shader or not tex or not tex.image:
        return False
    if not any(link.to_socket == shader.inputs['Base Color'] for link in tex.outputs['Color'].links):
        return False
    alpha = shader.inputs['Alpha']
    mask = tree.nodes.get(ALPHA)
    if any(link.from_node not in (tex, mask) for link in alpha.links):
        return False
    if mode not in ('auto', 'double', 'front'):
        return False
    front = mode == 'front'
    mat.use_backface_culling = front
    mat[SIDES] = mode
    tex.image[SIDES] = mode
    if front:
        if not mask:
            # Shadow rays travel from the shaded point towards the light.
            # Reverse the test for these rays, otherwise all the light is
            # blocked by the inside of an inverted shell in Cycles.
            geometry = tree.nodes.new('ShaderNodeNewGeometry')
            geometry.name = GEOMETRY
            geometry.location = (shader.location.x - 850, shader.location.y - 440)
            path = tree.nodes.new('ShaderNodeLightPath')
            path.name = PATH
            path.location = (shader.location.x - 850, shader.location.y - 840)
            visible = tree.nodes.new('ShaderNodeMath')
            visible.name = VISIBLE
            visible.location = (shader.location.x - 560, shader.location.y - 500)
            visible.operation = 'COMPARE'
            visible.inputs[2].default_value = 0.1
            tree.links.new(geometry.outputs['Backfacing'], visible.inputs[0])
            tree.links.new(path.outputs['Is Shadow Ray'], visible.inputs[1])
            mask = tree.nodes.new('ShaderNodeMath')
            mask.name = ALPHA
            mask.location = (shader.location.x - 270, shader.location.y - 440)
            mask.operation = 'MULTIPLY'
            tree.links.new(tex.outputs['Alpha'], mask.inputs[0])
            tree.links.new(visible.outputs[0], mask.inputs[1])
        output = mask.outputs[0]
    else:
        if mask:
            for name in (ALPHA, VISIBLE, GEOMETRY, PATH):
                node = tree.nodes.get(name)
                if node:
                    tree.nodes.remove(node)
        output = tex.outputs['Alpha']
    if not alpha.is_linked or alpha.links[0].from_socket != output:
        tree.links.new(output, alpha)
    for node in tree.nodes:
        if node.type == 'GROUP' and node.get('blockblend_preview'):
            tree.links.new(output, node.inputs['Alpha'])
    return True


def update_winding(obj, *, actual_inward=None):
    """Preserve editable, outward normals on two-sided meshes. Never reorder UVs by hand."""
    mesh = obj.data
    meta = obj.get('blockblend_bb')
    if not meta or meta.get('type') == 'mesh' or len(mesh.vertices) != 8:
        return
    if actual_inward is None:
        actual_inward = bool(obj.get(INWARD))
    inverted = signs(meta.get('size', ()), meta.get('inflate', 0)).count(-1) % 2
    desired = bool(inverted and any(m and m.get(SIDES) == 'front' for m in mesh.materials))
    if actual_inward != desired:
        mesh.flip_normals()
        mesh.update()
    if desired:
        obj[INWARD] = True
    elif INWARD in obj:
        del obj[INWARD]
    if 'blockblend_box_normal' in mesh.attributes:
        from .preview_material import prepare_normals
        prepare_normals(obj)


def change_sides(objects, mat, mode):
    from .serialize_mc import clear_size_cache
    tex = next((n for n in mat.node_tree.nodes if n.type == 'TEX_IMAGE' and n.image), None)
    cubes = [obj for obj in objects if obj.type == 'MESH' and obj.get('blockblend_bb')
             and obj.data.materials.get(mat.name) == mat]
    if any(obj.mode != 'OBJECT' or not getattr(obj, 'is_editable', True) for obj in cubes):
        raise ValueError('请先退出编辑模式，并确保使用此材质的方块可以编辑')
    if not configure_material(mat, tex, mode):
        return False
    for obj in cubes:
        if obj.data.users > 1:
            obj.data = obj.data.copy()
        update_winding(obj)
    clear_size_cache()
    return True
