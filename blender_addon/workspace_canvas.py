"""File Browser theme and drawing for BlockBlend's own editor window."""
from collections import OrderedDict
from math import cos, pi, sin
from pathlib import Path
import weakref

import blf
import gpu
import numpy as np
from gpu_extras.batch import batch_for_shader

from . import workspace_browser as browser, workspace_thumbs, workspace_ui as ui


_textures = OrderedDict()
_checker = None


def clear():
    global _checker
    _textures.clear()
    _checker = None


def _texture(pixels):
    # Upload each preview once, including across hover and scroll redraws.
    key = id(pixels)
    pair = _textures.get(key)
    if pair is not None and pair[0]() is pixels:
        _textures.move_to_end(key)
        return pair[1]
    h, w = pixels.shape[:2]
    data = gpu.types.Buffer('FLOAT', pixels.size, pixels.ravel())
    texture = gpu.types.GPUTexture((w, h), format='RGBA8', data=data)
    _textures[key] = weakref.ref(pixels), texture
    while len(_textures) > max(384, workspace_thumbs.capacity()):
        _textures.popitem(last=False)
    return texture


def checker(theme, side):
    global _checker
    colors = (theme.transparent_checker_primary[:], theme.transparent_checker_secondary[:])
    size = max(1, theme.transparent_checker_size)
    key = (side, size, colors)
    if not _checker or _checker[0] != key:
        idx = np.indices((side, side)) // size
        pixels = np.ones((side, side, 4), dtype=np.float32)
        pixels[:, :, :3] = np.where(((idx[0]+idx[1]) % 2)[:, :, None], *colors)
        _checker = key, pixels
    return _checker[1]


def mix(a, b, weight):
    return tuple(x*(1-weight)+y*weight for x, y in zip(a[:3], b[:3]))


def _rgba(color):
    return (*color, 1.) if len(color) == 3 else tuple(color)


class Canvas:
    def __init__(self, context):
        prefs = context.preferences
        self.scale = prefs.system.ui_scale
        self.font = prefs.ui_styles[0].widget.points
        theme = prefs.themes[0]
        self.theme = theme.file_browser
        self.widgets = theme.user_interface
        self.bg = self.theme.space.back[:3]
        self.fg = self.theme.space.text[:3]
        self.hi = self.theme.space.text_hi[:3]
        self.solid = gpu.shader.from_builtin('UNIFORM_COLOR')
        self.image = gpu.shader.from_builtin('IMAGE')
        self.stroke = gpu.shader.from_builtin('POLYLINE_UNIFORM_COLOR')

    def quad(self, shader, x, y, w, h, uv=False):
        s = self.scale
        vertices = [(x*s, y*s), ((x+w)*s, y*s), (x*s, (y+h)*s), ((x+w)*s, (y+h)*s)]
        attrs = {'pos': vertices}
        if uv:
            attrs['texCoord'] = [(0, 0), (1, 0), (0, 1), (1, 1)]
        batch_for_shader(shader, 'TRI_STRIP', attrs).draw(shader)

    def rect(self, x, y, w, h, color, radius=0):
        if w <= 0 or h <= 0:
            return
        gpu.state.blend_set('ALPHA')
        self.solid.bind()
        self.solid.uniform_float('color', _rgba(color))
        r = min(radius, w/2, h/2)
        if r <= 0:
            self.quad(self.solid, x, y, w, h)
            return
        points = []
        for corner, (cx, cy) in enumerate(((x+w-r, y+h-r), (x+r, y+h-r), (x+r, y+r), (x+w-r, y+r))):
            for j in range(6):
                a = (corner+j/5)*pi/2
                points.append(((cx+r*cos(a))*self.scale, (cy+r*sin(a))*self.scale))
        faces = [(0, i, i+1) for i in range(1, len(points)-1)]
        batch_for_shader(self.solid, 'TRIS', {'pos': points}, indices=faces).draw(self.solid)

    def line(self, path, color, width=1):
        gpu.state.blend_set('ALPHA')
        self.stroke.bind()
        self.stroke.uniform_float('viewportSize', gpu.state.viewport_get()[2:])
        self.stroke.uniform_float('lineWidth', max(1., self.scale*width))
        self.stroke.uniform_float('color', _rgba(color))
        vertices = [(x*self.scale, y*self.scale, 0.) for x, y in path]
        batch_for_shader(self.stroke, 'LINE_STRIP', {'pos': vertices}).draw(self.stroke)

    def text(self, x, y, value, width, selected=False, *, left=False, color=None):
        if width < 5:
            return
        blf.size(0, round(self.font*self.scale))
        label = value
        if blf.dimensions(0, label)[0] > self.scale*width:
            low, high, label = 0, len(value), ''
            while low < high:
                keep = (low+high)//2
                end = keep-keep//2
                trial = value[:keep//2] + '…' + (value[-end:] if end else '')
                if blf.dimensions(0, trial)[0] <= self.scale*width:
                    label, low = trial, keep+1
                else:
                    high = keep
        if not left:
            x += (width - blf.dimensions(0, label)[0]/self.scale)/2
        blf.position(0, round(x*self.scale), round(y*self.scale), 0)
        blf.color(0, *_rgba(color or (self.hi if selected else self.fg)))
        blf.draw(0, label)

    def thumbnail(self, x, y, side, pixels):
        h, w = pixels.shape[:2]
        texture = _texture(pixels)
        self.image.bind()
        self.image.uniform_sampler('image', texture)
        gpu.state.blend_set('ALPHA')
        ratio = side / max(h, w)
        self.quad(self.image, x+(side-w*ratio)/2, y+(side-h*ratio)/2, w*ratio, h*ratio, True)

    def chevron(self, x, y, color, opened=True):
        offsets = ((-4, 2), (0, -2), (4, 2)) if opened else ((-2, 4), (2, 0), (-2, -4))
        self.line([(x+dx, y+dy) for dx, dy in offsets], color, 1.15)

    def cube(self, x, y, span=6):
        # A small object type glyph, in the same corner as a file-browser ID icon.
        edges = (((0, 1), (-.9, .54), (-.9, -.51), (0, -1), (.9, -.51),
                  (.9, .54), (0, 1)), ((-.9, .54), (0, .08), (.9, .54)), ((0, .08), (0, -1)))
        for col, w in (((*self.bg, .75), 2.6), ((*self.fg, .94), 1.)):
            for path in edges:
                self.line([(x+i*span, y+j*span) for i, j in path], col, w)

    def refresh(self, x, y, color):
        self.line([(x+5*cos(.32+i*5.62/20), y+5*sin(.32+i*5.62/20)) for i in range(21)], color, 1.2)
        self.line([(x+5, y+5.7), (x+5, y+1.5), (x+1, y+1.5)], color, 1.2)

    def scrollbar(self, view, tree=False):
        if not (view.tree_limit if tree else view.limit):
            return
        x = (view.left-5) if tree else view.width-1
        over = view.hover == ('tree_scroll' if tree else 'scroll', None)
        w = 6 if over else 4
        y, h, _ = view.bar(tree)
        color = mix(self.bg, self.fg, .42 if over else .15)
        self.rect(x-w, y+2, w, h-4, color, w/2)

    def catalogs(self, scene, v):
        if not v.left:
            return
        list_theme = self.widgets.wcol_list_item
        edge = self.widgets.wcol_box.outline
        outer = self.theme.space.header[:3]
        self.rect(0, 0, v.left, v.height, outer)
        box_h = min(v.height-42, 12+20*len(v.tree))
        self.rect(8, v.height-38-box_h, v.left-16, box_h, edge, 4)
        self.rect(9, v.height-37-box_h, v.left-18, box_h-2, self.bg, 3)
        for path, depth, branch, y in v.catalog_rows():
            selected = scene.blockblend_asset_catalog == path
            hovered = v.hover in (('catalog', path), ('expand', path))
            if hovered or selected:
                color = list_theme.inner_sel if selected else mix(self.bg, self.fg, .12)
                self.rect(14, y, v.left-28, 20, color, 3)
            color = list_theme.text_sel if selected else list_theme.text
            px = 26+depth*14
            if depth and not selected:
                self.rect(px-14, y, 1, 20, mix(self.bg, self.fg, .12))
            if branch:
                self.chevron(px, y+10, color, path not in v.closed)
            elif path == browser.UNASSIGNED:
                self.line([(px-5, y+4), (px-5, y+12), (px, y+16), (px+5, y+16),
                           (px+5, y+4), (px-5, y+4)], color)
            name = '全部' if path == browser.ALL else '未分类' if path == browser.UNASSIGNED else path.rsplit('/', 1)[-1]
            self.text(px+9, y+6, name, v.left-px-33, left=True, color=color)
        self.rect(0, v.height-38, v.left, 38, outer)
        # The directory picker and refresh button share a baseline, like the
        # library selector in the Asset Browser's tool region.
        y = v.height-28
        button = self.widgets.wcol_menu
        self.rect(8, y-1, v.left-16, 22, edge, 4)
        bg = mix(button.inner, button.text, .12) if v.hover == ('library', None) else button.inner
        self.rect(9, y, v.left-37, 20, bg, 3)
        path = Path(scene.blockblend_directory)
        directory = path.name or scene.blockblend_directory or '选择组件目录'
        if path.name.lower() in {'rp', 'resource_pack', 'resource_packs'} and path.parent.name:
            directory = path.parent.name
        self.text(15, y+6, directory, v.left-65, left=True, color=button.text)
        self.chevron(v.left-37, y+10, button.text)
        tool = self.widgets.wcol_tool
        fill = mix(tool.inner, tool.text, .15) if v.hover == ('refresh', None) else tool.inner
        self.rect(v.left-28, y, 19, 20, fill, 3)
        self.refresh(v.left-18.5, y+10, tool.text)
        self.scrollbar(v, True)
        if v.hover == ('resize', None):
            self.rect(v.left-1, 0, 2, v.height, list_theme.inner_sel)

    def hint(self, scene, view):
        if not view.hint or not view.pointer or not view.hover:
            return
        kind, key = view.hover
        index = view.catalog
        if kind == 'item':
            if not 0 <= key < len(scene.blockblend_models):
                return
            if key == view.selection and view.details:
                return
            item = scene.blockblend_models[key]
            lines = [item.identifier, item.relative]
            if item.has_image or item.has_clip:
                import json
                links = json.loads(item.resources)
                lines.append(f"{len(links['images'])} 张贴图   ·   {len(links['clips'])} 条动画")
        elif kind == 'library':
            lines = [scene.blockblend_directory or '选择工作目录', '切换组件或资源包']
        elif kind == 'refresh':
            lines = ['重新扫描工作目录', scene.blockblend_scan_status]
        elif kind == 'catalog':
            lines = ([key] if key and key != browser.UNASSIGNED else []) + [f'{index.counts[key]} 个模型']
        else:
            return
        blf.size(0, round(self.font*self.scale))
        w = min(328, view.width-12, max(blf.dimensions(0, l)[0]/self.scale for l in lines)+24)
        h = 16 + 18*len(lines)
        x, y = view.pointer
        x = min(view.width-w-4, max(4, x+10))
        y = max(4, min(view.height-h-4, y-h-14))
        theme = self.widgets.wcol_tooltip
        self.rect(x-1, y-1, w+2, h+2, theme.outline, 6)
        self.rect(x, y, w, h, theme.inner, 5)
        for i, label in enumerate(lines):
            self.text(x+12, y+h-21-i*18, label, w-24, left=True,
                      color=theme.text_sel if not i else theme.text)

    def draw(self, context, view):
        scene = context.scene
        self.rect(0, 0, context.region.width/self.scale, view.height, self.bg)
        self.catalogs(scene, view)
        owner = context.space_data.as_pointer()
        if not view.indices:
            workspace_thumbs.visible(owner, None, ())
            if scene.blockblend_models:
                prompt = '没有匹配的模型'
            elif scene.blockblend_directory:
                prompt = scene.blockblend_scan_status or '刷新工作目录'
            else:
                prompt = '选择组件目录'
            self.text(view.left, view.height*.5, prompt, view.width-view.left)
        else:
            directory = ui.root(scene)
            tiles = list(view.tiles())
            previews = workspace_thumbs.visible(owner, directory, (scene.blockblend_models[i] for i, _, _ in tiles))
            for (idx, x, y), pixels in zip(tiles, previews):
                item = scene.blockblend_models[idx]
                selected = idx in view.selected
                hover = view.hover == ('item', idx)
                if view.compact and int((view.height+view.scroll-y)/view.step) % 2:
                    self.rect(x, y, view.pitch, view.step, self.theme.row_alternate)
                if selected or hover:
                    color = mix(self.bg, self.theme.selected_file, .80 if hover else .72) if selected else mix(self.bg, self.fg, .11)
                    self.rect(x+3, y+3, view.pitch-6, view.step-6, color, 5)
                label = view.catalog.labels[idx]
                if view.compact:
                    size = view.step-6
                    if pixels is not None:
                        self.thumbnail(x+7, y+3, size, pixels)
                    else:
                        self.cube(x+7+size/2, y+view.step/2)
                    room = view.pitch-size-27
                    full = room > 380
                    self.text(x+size+15, y+view.step/2-4, label,
                              room*.46 if full else room, selected, left=True)
                    if full:
                        self.text(x+size+19+room*.46, y+view.step/2-4, item.relative, room*.54-6,
                                  left=True, color=mix(self.fg, self.bg, .25))
                    continue
                side = int(view.side)
                left, bottom = x+6, y+32
                if pixels is not None:
                    if scene.blockblend_asset_checker:
                        self.thumbnail(left, bottom, side, checker(self.widgets, side))
                    self.thumbnail(left, bottom, side, pixels)
                else:
                    self.cube(left+side/2, bottom+side/2, min(18., side/4))
                if side >= 46:
                    self.cube(left+7, bottom+7)
                blf.size(0, round(self.font*self.scale))
                if blf.dimensions(0, label)[0] > self.scale*(view.pitch-10):
                    label = view.catalog.short_labels[idx]
                self.text(x+5, y+15, label, view.pitch-10, selected)
        self.scrollbar(view)
        if view.box:
            x1, y1, x2, y2 = view.box
            x, y, w, h = min(x1, x2), min(y1, y2), abs(x2-x1), abs(y2-y1)
            self.rect(x, y, w, h, (*self.theme.selected_file[:3], .2))
            self.line([(x,y), (x+w,y), (x+w,y+h), (x,y+h), (x,y)], self.hi)
        self.hint(scene, view)
