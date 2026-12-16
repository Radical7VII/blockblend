"""Resolve and update existing Bedrock resource-pack assets by original identity."""
from collections import defaultdict
import hashlib
import json
from pathlib import Path

from . import preview_assets, workspace


def pack_root(root, model):
    for folder in model.parents:
        if folder == root or (folder / 'manifest.json').is_file():
            return folder
        if folder.name.lower() == 'models':
            return folder.parent
    return root


def documents(pack, folder):
    for path in sorted((pack / folder).rglob('*.json')):
        if pack not in path.resolve().parents:
            continue
        try:
            data = preview_assets.read_json(path)
        except (OSError, ValueError, RecursionError):
            continue
        if isinstance(data, dict):
            yield path, data


def mapping(value):
    return value if isinstance(value, dict) else {}


class Catalog:
    def __init__(self, root, pack):
        self.root, self.pack = root, pack
        self.entities = defaultdict(list)
        self.animations = defaultdict(list)
        self.filenames = defaultdict(list)
        self.skins = defaultdict(list)
        for path in (pack / 'textures').rglob('*.png'):
            if pack in path.resolve().parents:
                self.skins[path.stem].append(path)
        for folder, kind in [('entity', 'minecraft:client_entity'), ('attachables', 'minecraft:attachable')]:
            for path, doc in documents(pack, folder):
                desc = mapping(mapping(doc.get(kind)).get('description'))
                for alias, key in mapping(desc.get('geometry')).items():
                    if isinstance(key, str):
                        self.entities[key].append((alias, desc))
        for path, doc in documents(pack, 'animations'):
            for key in mapping(doc.get('animations')):
                self.animations[key].append(path)
                self.filenames[path.stem.removesuffix('.animation')].append(key)

    def resolve(self, model, identifier):
        images, names, notes = [], [], []
        stem = model.name.removesuffix('.json').removesuffix('.geo')
        refs = self.entities[identifier]
        for alias, desc in refs:
            textures = mapping(desc.get('textures'))
            primary = textures.get(alias) or textures.get('default')
            candidates = [primary]
            if len(set(v for v in mapping(desc.get('geometry')).values() if isinstance(v, str))) == 1:
                candidates.extend(textures.values())
            for ref in candidates:
                if not isinstance(ref, str):
                    continue
                path = preview_assets._local(self.pack, ref, ('.png',))
                if path:
                    images.append(path.relative_to(self.root).as_posix())
                else:
                    notes.append(f'缺少 PNG：{ref}')
            names.extend(v for v in mapping(desc.get('animations')).values()
                         if isinstance(v, str) and not v.startswith('controller.'))
        if not refs:
            matches = self.skins.get(stem, [])
            if len(matches) == 1:
                images.append(matches[0].relative_to(self.root).as_posix())
            if len(matches) > 1:
                notes.append('存在多张同名贴图，已跳过')
            names.extend(self.filenames.get(stem, []))
        clips = {}
        for name in dict.fromkeys(names):
            paths = self.animations.get(name, [])
            if len(paths) == 1:
                clips[name] = paths[0].relative_to(self.root).as_posix()
            else:
                notes.append(f'动画缺失或重名：{name}')
        return dict(images=list(dict.fromkeys(images)), clips=clips, notes=list(dict.fromkeys(notes)))


def load_clips(directory, assets):
    from . import exporter_anim
    clips, bindings, files = [], [], {}
    for name, relative in assets['clips'].items():
        try:
            path = workspace.source(directory, relative)
            if relative not in files:
                files[relative] = json.loads(path.read_bytes())['animations']
            raw = files[relative][name]
            clip, = exporter_anim.parse_entries(path, {name: raw})
        except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError):
            assets['notes'].append(f'无法编辑动画：{name}')
            continue
        clips.append(clip)
        bindings.append(dict(name=name, path=relative, digest=workspace.fingerprint(raw)))
    return clips, bindings


def _rest_track(channel, values):
    """Blender can key every transform of every selected bone at once."""
    if channel not in ('position', 'rotation', 'scale') or not isinstance(values, dict):
        return False
    rest = 1 if channel == 'scale' else 0
    tolerance = 1.e-5 if channel == 'rotation' else 1.e-7
    return bool(values) and all(
        isinstance(v, (list, tuple)) and len(v) == 3
        and all(type(x) in (int, float) and abs(x - rest) <= tolerance for x in v)
        for v in values.values())


def merge_clip(raw, before, after):
    # Only replace changed channels. Preserve authored expressions, short forms,
    # extension fields and tracks for other variants when untouched.
    result = workspace.merge_fields(raw, before, after)
    # An imported length may fall between frames and therefore differ from
    # both snapshots. Only a real save (never browsing) commits the range.
    if 'animation_length' in after and ('animation_length' in raw or after['animation_length']):
        result['animation_length'] = after['animation_length']
    old = raw.get('bones', {})
    base, current = before.get('bones', {}), after.get('bones', {})
    if base != current:
        bones = dict(old)
        for bone in base.keys() | current.keys():
            if bone not in current:
                bones.pop(bone, None)
            elif base.get(bone) != current[bone]:
                original = old.get(bone, {})
                channels = workspace.merge_fields(original, base.get(bone, {}), current[bone])
                # Skip only newly added identity channels. Existing explicit
                # rest tracks, expressions and pre/post values are intentional.
                channels = {ch: track for ch, track in channels.items()
                            if ch in original or not _rest_track(ch, track)}
                if channels:
                    bones[bone] = channels
                else:
                    bones.pop(bone, None)
        result['bones'] = bones
    return result


def stage_clips(directory, bindings, snapshots, changes):
    files = {}
    for binding in bindings:
        name, uid = binding['name'], binding['id']
        if uid not in snapshots:
            raise ValueError(f'原动作 {name} 已移除，无法确定写回对象')
        after = snapshots[uid]
        if after == binding['base']:
            continue
        path = workspace.source(directory, binding['path'])
        if path not in files:
            raw = path.read_bytes()
            files[path] = raw, json.loads(raw)
        doc = files[path][1]
        clip = doc['animations'].get(name)
        if workspace.fingerprint(clip) != binding['digest']:
            raise ValueError(f'动画 {name} 已在外部修改，停止覆盖')
        updated = merge_clip(clip, binding['base'], after)
        doc['animations'][name] = updated
        binding.update(digest=workspace.fingerprint(updated), base=after)
    for path, (raw, doc) in files.items():
        changes.append((path, raw, workspace.encode_json(doc, raw)))


IMAGE_KEY = 'blockblend_workspace_png'


def pixels(image):
    import numpy as np
    values = np.empty(len(image.pixels), dtype=np.float32)
    image.pixels.foreach_get(values)
    return hashlib.sha256(str(tuple(image.size)).encode() + values.tobytes()).hexdigest()


def load_images(directory, assets):
    import bpy
    images = []
    for relative in assets['images']:
        try:
            path = workspace.source(directory, relative, '.png')
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            image = next((i for i in bpy.data.images if i.get(IMAGE_KEY) == str(path)
                          and i.get('bb_png_digest') == digest), None)
            if image is None:
                image = bpy.data.images.load(str(path), check_existing=False)
                if not image.size[0]:
                    raise ValueError('无效 PNG')
                image.pack()
                image.use_fake_user = True
                image[IMAGE_KEY] = str(path)
                image['bb_png_digest'] = digest
                image['bb_png_pixels'] = pixels(image)
            images.append(image)
        except (OSError, ValueError, RuntimeError):
            assets['notes'].append(f'贴图加载失败：{relative}')
    return images


def stage_images(directory, links, changes):
    import bpy
    from .exporter_bbmodel import _png
    updates = []
    for link in links:
        path = workspace.source(directory, link['path'], '.png')
        image = bpy.data.images.get(link['name'])
        if not image or image.get(IMAGE_KEY) != str(path):
            raise ValueError(f'原贴图已移除或改名：{link["name"]}')
        current = pixels(image)
        if current == image['bb_png_pixels']:
            continue
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != image['bb_png_digest']:
            raise ValueError(f'贴图 {path.name} 已在外部修改，停止覆盖')
        content = _png(image)
        changes.append((path, raw, content))
        updates.append((image, current, content))
    return updates
