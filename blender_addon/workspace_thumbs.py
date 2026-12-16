"""On-demand preview jobs. Blender image datablocks cannot be loaded during UI draw."""
from functools import lru_cache
import json
import bpy

from . import workspace, workspace_browser, workspace_preview

_jobs = workspace_browser.PreviewQueue()


@lru_cache(maxsize=512)
def _texture(resources):
    images = json.loads(resources or '{}').get('images', [])
    return images[0] if images else ''


def _key(directory, item):
    return directory, item.relative, item.slot, item.identifier, _texture(item.resources)


def clear():
    global _jobs
    _jobs = workspace_browser.PreviewQueue()
    _texture.cache_clear()
    if bpy.app.timers.is_registered(_step):
        bpy.app.timers.unregister(_step)


def _render(key):
    directory, relative, slot, identifier, texture = key
    pixels = None
    try:
        model_path = workspace.source(directory, relative)
        _, _, model = workspace.read(model_path, slot, identifier)
        skin = None
        if texture:
            try:
                skin = workspace_preview.read_texture(workspace.source(directory, texture, '.png'))
            except (ValueError, OSError, RuntimeError):
                pass
        pixels = workspace_preview.render(model, skin)
        if pixels is None and skin is not None:
            pixels = skin.copy()
    except (OSError, ValueError, TypeError, IndexError, KeyError, RuntimeError, OverflowError):
        pass
    _jobs.store(key, pixels)


def _step():
    from .workspace_editor import TYPE
    areas = {area.spaces.active.as_pointer(): area
             for window in bpy.context.window_manager.windows for area in window.screen.areas
             if area.ui_type == TYPE}
    _jobs.retain(areas)
    if not _jobs.pending:
        return None
    key = _jobs.pending.popleft()
    _render(key)
    for owner, page in _jobs.pages.items():
        if key in page:
            areas[owner].tag_redraw()
    return .01 if _jobs.pending else None


def visible(owner, directory, items):
    keys = tuple(_key(directory, item) for item in items)
    _jobs.show(owner, keys)
    if _jobs.pending and not bpy.app.timers.is_registered(_step):
        bpy.app.timers.register(_step)
    return [_jobs.ready.get(key) for key in keys]


def capacity():
    return _jobs.capacity


def request(directory, item):
    """Reuse the visible tile for a drag. Background callers have no draw loop."""
    key = _key(directory, item)
    if bpy.app.background and key not in _jobs.ready:
        _render(key)
    return _jobs.ready.get(key)
