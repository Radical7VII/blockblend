"""Optional Blockbench 5.2.4 default texture light in native Blender nodes.

Reference: JannisX11/blockbench js/shaders/texture.{vert,frag}.glsl and
js/util/three_custom.js at a9603c8f. Three.js setShape changes positions,
but keeps the original box face normals, even for inside-out shells.
"""
from . import cube_render

GROUP = 'BlockBlend • Blockbench'
ATTRIBUTE = 'blockblend_box_normal'
PREVIOUS = 'blockblend_previous_view_transform'


def prepare_normals(obj):
    meta = obj.get('blockblend_bb')
    if not meta or meta.get('type') == 'mesh':
        return
    mesh = obj.data
    if len(mesh.vertices) != 8:
        return
    attrs = mesh.attributes
    attr = attrs.get(ATTRIBUTE) or attrs.new(ATTRIBUTE, 'FLOAT_VECTOR', 'FACE')
    x, y, z = cube_render.signs(meta.get('size', [0, 0, 0]), meta.get('inflate', 0))
    winding = -1 if obj.get(cube_render.INWARD) else 1
    for poly in mesh.polygons:
        attr.data[poly.index].vector = tuple(v*s*winding for v, s in zip(poly.normal, (x, z, y)))


def _shader_group():
    import bpy
    groups = bpy.data.node_groups
    group = next((g for g in groups if g.get('blockblend_box_shader') == 1), None)
    if group:
        return group
    group = groups.new(GROUP, 'ShaderNodeTree')
    for name, kind, direction in [('Color', 'Color', 'INPUT'), ('Alpha', 'Float', 'INPUT'),
                                  ('Surface', 'Shader', 'OUTPUT')]:
        if hasattr(group, 'interface'):
            group.interface.new_socket(name=name, in_out=direction, socket_type='NodeSocket'+kind)
        else:
            sockets = group.inputs if direction == 'INPUT' else group.outputs
            sockets.new('NodeSocket'+kind, name)
    link = group.links.new

    def node(kind, col, row):
        item = group.nodes.new(kind)
        item.location = (col*220, row*260)
        return item

    def connect(value, socket):
        if hasattr(value, 'is_output'):
            link(value, socket)
        else:
            socket.default_value = value

    def vector(op, a, b, col, row, extra=None):
        item = node('ShaderNodeVectorMath', col, row)
        item.operation = op
        connect(a, item.inputs[0])
        if b is not None:
            connect(b, item.inputs['Scale'] if op == 'SCALE' else item.inputs[1])
        if extra is not None:
            connect(extra, item.inputs[2])
        return item.outputs['Value' if op in ('DOT_PRODUCT', 'LENGTH') else 'Vector']

    def transfer(value, col, encode):
        # Blockbench multiplies the encoded texel by the per-face factor.
        # Blender reads sRGB PNGs into linear space. Apply both pieces of
        # the sRGB transfer curve, including the dark linear segment.
        def rgb(k):
            return (k,)*3
        gamma = node('ShaderNodeGamma', col+int(not encode), 2)
        gamma.inputs[1].default_value = 1/2.4 if encode else 2.4
        if encode:
            link(value, gamma.inputs[0])
            hi = vector('MULTIPLY_ADD', gamma.outputs[0], rgb(1.055), col+1, 2, rgb(-0.055))
        else:
            adjusted = vector('MULTIPLY_ADD', value, rgb(1/1.055), col, 2, rgb(.055/1.055))
            link(adjusted, gamma.inputs[0])
            hi = gamma.outputs[0]
        lo = vector('SCALE', value, 12.92 if encode else 1/12.92, col+1, 1)
        offset = 1 - (0.0031308 if encode else 0.04045)
        shifted = vector('ADD', value, rgb(offset), col, 0)
        nonlinear = vector('FLOOR', shifted, None, col+1, 0)
        delta = vector('SUBTRACT', hi, lo, col+2, 2)
        return vector('MULTIPLY_ADD', delta, nonlinear, col+3, 1, lo)

    inputs = node('NodeGroupInput', 0, 1)
    output = node('NodeGroupOutput', 15, 1)
    attr = node('ShaderNodeAttribute', 0, -1)
    attr.attribute_name = ATTRIBUTE
    transform = node('ShaderNodeVectorTransform', 1, -1)
    transform.vector_type = 'VECTOR'
    transform.convert_from = 'OBJECT'
    transform.convert_to = 'WORLD'
    link(attr.outputs['Vector'], transform.inputs[0])
    # Untagged or free-form meshes still use their world-space normal.
    geo = node('ShaderNodeNewGeometry', 0, -3)
    length = vector('LENGTH', attr.outputs['Vector'], None, 1, -2)
    choose = node('ShaderNodeMixRGB', 2, -1)
    link(length, choose.inputs[0])
    link(geo.outputs['True Normal'], choose.inputs[1])
    link(transform.outputs[0], choose.inputs[2])
    normal = vector('NORMALIZE', choose.outputs[0], None, 3, -1)
    squared = vector('MULTIPLY', normal, normal, 4, -1)
    horizontal = vector('DOT_PRODUCT', squared, (-.15, .05, 0), 5, -1)
    vertical = vector('DOT_PRODUCT', normal, (0, 0, .25), 4, -2)
    ambient = node('ShaderNodeMath', 5, -2)
    ambient.operation = 'ADD'
    ambient.inputs[1].default_value = .75
    link(vertical, ambient.inputs[0])
    light = node('ShaderNodeMath', 6, -1)
    light.operation = 'ADD'
    link(horizontal, light.inputs[0])
    link(ambient.outputs[0], light.inputs[1])
    texel = transfer(inputs.outputs['Color'], 2, True)
    shaded = vector('SCALE', texel, light.outputs[0], 7, 1)
    color = transfer(shaded, 8, False)
    emit = node('ShaderNodeEmission', 12, 1)
    link(color, emit.inputs['Color'])
    clear = node('ShaderNodeBsdfTransparent', 12, 0)
    mix = node('ShaderNodeMixShader', 14, 1)
    clip = node('ShaderNodeMath', 11, -1)
    clip.operation = 'LESS_THAN'
    clip.inputs[1].default_value = .01
    link(inputs.outputs['Alpha'], clip.inputs[0])
    alpha = node('ShaderNodeMath', 12, -1)
    alpha.operation = 'SUBTRACT'
    alpha.use_clamp = True
    link(inputs.outputs['Alpha'], alpha.inputs[0])
    link(clip.outputs[0], alpha.inputs[1])
    link(alpha.outputs[0], mix.inputs[0])
    link(clear.outputs[0], mix.inputs[1])
    link(emit.outputs[0], mix.inputs[2])
    link(mix.outputs[0], output.inputs['Surface'])
    group['blockblend_box_shader'] = 1
    return group


def _configure(mat, enable):
    tree = mat.node_tree
    if not tree:
        return False
    output = next((n for n in tree.nodes if n.type == 'OUTPUT_MATERIAL' and n.is_active_output), None)
    if not output or not output.inputs['Surface'].is_linked:
        return False
    current = output.inputs['Surface'].links[0].from_node
    if current.type == 'GROUP' and current.get('blockblend_preview'):
        if not enable:
            previous = tree.nodes.get(current['blockblend_preview'])
            if not previous:
                return False
            tree.links.new(previous.outputs[0], output.inputs['Surface'])
            tree.nodes.remove(current)
        return True
    if not enable or current.type != 'BSDF_PRINCIPLED':
        return False
    color = current.inputs['Base Color']
    if not color.is_linked:
        return False
    tex = color.links[0].from_node
    if tex.type != 'TEX_IMAGE' or not tex.image:
        return False
    if not cube_render.configure_material(mat, tex, mat.get(cube_render.SIDES, 'auto')):
        return False
    group = tree.nodes.new('ShaderNodeGroup')
    group.node_tree = _shader_group()
    group.name = GROUP
    group['blockblend_preview'] = current.name
    group.location = (current.location.x, current.location.y + 270)
    tree.links.new(tex.outputs['Color'], group.inputs['Color'])
    tree.links.new(current.inputs['Alpha'].links[0].from_socket, group.inputs['Alpha'])
    tree.links.new(group.outputs['Surface'], output.inputs['Surface'])
    return True


def set_lighting(scene, arm, enable):
    objects = [obj for obj in arm.children if obj.type == 'MESH' and obj.get('blockblend_bb')]
    materials = {m for o in objects for m in o.data.materials if m}
    changed = {mat for mat in materials if _configure(mat, enable)}
    if changed and enable:
        for obj in objects:
            if any(m in changed for m in obj.data.materials):
                prepare_normals(obj)
        if PREVIOUS not in scene:
            scene[PREVIOUS] = scene.view_settings.view_transform
        scene.view_settings.view_transform = 'Standard'
    elif not enable and PREVIOUS in scene:
        if scene.view_settings.view_transform == 'Standard':
            scene.view_settings.view_transform = scene[PREVIOUS]
        del scene[PREVIOUS]
    return len(changed)
