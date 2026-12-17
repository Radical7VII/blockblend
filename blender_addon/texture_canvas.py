"""Pixel templates use ordinary packed Blender images and materials."""
import hashlib

import numpy as np

from . import box_uv, cube_render

RESOLUTION = 'blockblend_uv_size'
TEMPLATE = 'blockblend_template'


def _digest(rgba):
    return hashlib.blake2b(np.ascontiguousarray(rgba), digest_size=16).hexdigest()


def settings(image):
    props = image.get(TEMPLATE, {})
    sizing = props.get('sizing')
    return dict(style=props.get('style', 'GUIDE'), color=tuple(props.get('color', (255,)*4)),
                sizing=sizing if sizing in box_uv.SIZING_MODES else 'TIGHT', padding=bool(props.get('padding')))


def pixel_density(image, size=None):
    """Return a supported, uniform PNG-to-UV scale or None for unmatched images."""
    if size is None:
        size = image.get(RESOLUTION, ())
    if len(size) != 2 or min(size) <= 0:
        return None
    density = int(image.size[0] // size[0])
    if density in box_uv.DENSITIES and tuple(n*density for n in size) == tuple(image.size):
        return density
    return None


def mark_template(image, pixels, clean, *, style='GUIDE', color=(255, 255, 255, 255),
                  sizing=None, power=None, padding=False, **_):
    # A packed PNG becomes a normal editable Blender image. is_dirty alone
    # cannot distinguish the original guide from a saved Texture Paint edit.
    sizing = box_uv.sizing_mode(sizing, power)
    image[TEMPLATE] = dict(style=style, color=list(color), sizing=sizing, padding=padding,
                           digest=_digest(pixels) if clean else '')


def is_template(image, pixels):
    """Only generated atlases can have their placeholders regenerated."""
    if RESOLUTION not in image:
        return False
    settings = image.get(TEMPLATE)
    if settings:
        digest = settings.get('digest')
        return bool(digest and _digest(pixels) == digest)
    if image.is_dirty or image.filepath:
        return False
    # Earlier versions could bake a single direction (often north) across
    # every face. Recognize their unedited two-tone palette on regeneration.
    colors = np.ascontiguousarray(pixels).view('V4').reshape(-1)
    palette = {bytes.fromhex(c+'ff') for pair in box_uv.PALETTE.values() for c in pair}
    palette.add(bytes(4))
    used = set()
    for start in range(0, len(colors), 65536):
        used.update(np.unique(colors[start:start+65536]).tolist())
        if not used <= palette:
            return False
    return any(all(bytes.fromhex(c+'ff') in used for c in pair) for pair in box_uv.PALETTE.values())


def template_face(image, pixels, side, rect):
    """An exact match lets still-pristine faces redraw around painted ones."""
    if TEMPLATE not in image:
        return False
    x, y, u, v = (round(t) for t in box_uv.bounds(rect))
    if not (0 <= x < u <= pixels.shape[1] and 0 <= y < v <= pixels.shape[0]):
        return False
    settings = image[TEMPLATE]
    original = np.empty((v-y, u-x, 4), dtype=np.uint8)
    box_uv.paint_guide(original, side, (0, 0, u-x, v-y), style=settings['style'],
                       solid=settings['color'])
    return np.array_equal(original, pixels[y:v, x:u])


def show_replacement(previous, image):
    """Follow an atlas in open UV/image editors without replacing unrelated images."""
    import bpy
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == 'IMAGE_EDITOR' and area.spaces.active.image in previous:
                area.spaces.active.image = image
                area.tag_redraw()


def texture_node(material):
    if material and material.node_tree:
        return next((n for n in material.node_tree.nodes
                     if n.type == 'TEX_IMAGE' and n.image), None)


def face_image(obj, poly=None):
    slot = poly.material_index if poly is not None else 0
    if slot < len(obj.data.materials):
        node = texture_node(obj.data.materials[slot])
        if node:
            return node.image


def validate(image):
    width, height = image.size
    if image.source not in ('FILE', 'GENERATED') or not width or not height:
        raise ValueError('请选择已加载的单张图片')
    if max(width, height) > box_uv.MAX_PIXELS:
        raise ValueError('像素画布支持最大 4096 × 4096 的贴图')
    if image.is_float or image.colorspace_settings.name != 'sRGB':
        raise ValueError('请使用 sRGB 颜色模式的 8 位贴图，避免改写线性或数据纹理')
    if image.channels != 4:
        raise ValueError('请使用 RGBA 贴图')


def read(image):
    validate(image)
    width, height = image.size
    raw = np.empty((height, width, 4), dtype=np.float32)
    image.pixels.foreach_get(raw.ravel())
    raw *= 255
    np.rint(raw, out=raw)
    return raw[::-1].astype(np.uint8)


def write(image, rgba):
    if tuple(image.size) != (rgba.shape[1], rgba.shape[0]):
        raise ValueError('绘制中画布尺寸已变化')
    buf = np.ascontiguousarray(rgba[::-1], dtype=np.float32)
    buf *= 1/255
    image.pixels.foreach_set(buf.ravel())
    image.update()


def new_image(name, rgba, resolution, mode='auto'):
    import bpy
    h, w = rgba.shape[:2]
    image = bpy.data.images.new(name or 'atlas.png', width=w, height=h, alpha=True)
    try:
        image.colorspace_settings.name = 'sRGB'
        image.alpha_mode = 'STRAIGHT'
        image.file_format = 'PNG'
        image[RESOLUTION] = list(resolution)
        image[cube_render.SIDES] = mode
        write(image, rgba)
        image.pack()
    except Exception:
        bpy.data.images.remove(image)
        raise
    return image


def new_material(image):
    import bpy
    from .importer import _ensure_material_nodes
    mat = bpy.data.materials.new(image.name)
    _ensure_material_nodes(mat, image.name)
    tex = texture_node(mat)
    if tex is None:
        raise ValueError('无法设置贴图材质')
    mat.node_tree.nodes.active = tex
    return mat


def bind(obj, mat, resolution):
    if obj.data.users > 1:
        obj.data = obj.data.copy()
    obj.data.materials.clear()
    obj.data.materials.append(mat)
    for polygon in obj.data.polygons:
        polygon.material_index = 0
    meta = obj['blockblend_bb']
    meta['texture_size'] = list(resolution)
    meta['texture'] = mat.name
    cube_render.update_winding(obj)
