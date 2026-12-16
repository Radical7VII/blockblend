"""Local preview files, independent from Bedrock's exported effect names."""
from __future__ import annotations

import json
from pathlib import Path
import re

AUDIO_EXT = ('.ogg', '.wav', '.mp3', '.flac', '.m4a', '.opus')
KINDS = {'sound_effects': 'sound', 'particle_effects': 'particle'}


def read_json(path):
    """Read Bedrock JSON with comments and trailing commas. Leave strings intact."""
    text = Path(path).read_text(encoding='utf-8-sig')
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        string = r'"(?:\\.|[^"\\])*"'
        clean = re.sub(string + r'|//[^\r\n]*|/\*.*?\*/',
                       lambda m: m[0] if m[0].startswith('"') else '', text, flags=re.S)
        clean = re.sub(string + r'|,(?=\s*[\]}])',
                       lambda m: m[0] if m[0].startswith('"') else '', clean)
        return json.loads(clean)


def _local(root, relative, suffixes):
    if not relative:
        return
    root = root.resolve()
    path = (root / str(relative).replace('\\', '/')).resolve()
    for ext in suffixes:
        test = path if path.suffix.lower() == ext else Path(str(path)+ext)
        test = test.resolve()
        if test.is_relative_to(root) and test.is_file():
            return test


def particle_texture(path, data):
    texture = data['particle_effect'].get('description', {}).get('basic_render_parameters', {}).get('texture')
    folder = next((f.parent for f in path.parents if f.name == 'particles'), path.parent)
    return _local(folder, texture, ('.png', '.tga'))


def _effect_points(project):
    for clip in project.get('animations', []):
        frames = clip.get('animators', {}).get('effects', {}).get('keyframes', [])
        for frame in frames:
            kind = frame.get('channel')
            if kind in KINDS.values():
                for point in frame.get('data_points', []):
                    yield kind, point
    for controller in project.get('animation_controllers', []):
        for state in controller.get('states', []):
            for kind in KINDS.values():
                for item in state.get(kind + 's', []):
                    yield kind, item


def project_files(data, folder):
    """Allow file-only Blockbench events, resolving project-relative filenames."""
    assets = {}
    for kind, item in _effect_points(data):
        path = item.get('file')
        if not path:
            continue
        path = Path(path.replace('\\', '/'))
        if not item.get('effect'):
            item['effect'] = path.stem.removesuffix('.particle')
        key = item['effect']
        assets[kind, key] = dict(kind=kind, alias=key, path=str(folder / path))
    return list(assets.values())


def write_project_files(project, assets):
    for kind, point in _effect_points(project):
        key = kind, point.get('effect')
        if key in assets:
            point['file'] = assets[key]


def export_paths(assets, destination, relative):
    """Use portable paths only when the referenced file ships beside the project."""
    folder = Path(destination).resolve().parent
    paths = {}
    for key, value in assets.items():
        path = Path(value).resolve()
        if not relative:
            paths[key] = str(path)
        elif path.is_relative_to(folder):
            paths[key] = path.relative_to(folder).as_posix()
    return paths


def _scalar(value):
    # Sound definitions may specify a range. Use its centre for a stable preview.
    if isinstance(value, list):
        return sum(map(float, value))/len(value) if value else 1
    return float(value)


def _sound(root, definition):
    for item in definition.get('sounds', []):
        item = {'name': item} if isinstance(item, str) else item
        if not isinstance(item, dict):
            continue
        path = _local(root, item.get('name'), AUDIO_EXT)
        if path:
            return dict(path=str(path), volume=_scalar(item.get('volume', 1)),
                        pitch=_scalar(item.get('pitch', 1)))
    return {}


def from_entity(path):
    """Index one chosen resource pack. Never follow paths outside that pack."""
    path = Path(path).resolve()
    data = read_json(path)
    desc = data.get('minecraft:client_entity', {}).get('description', {})
    if not isinstance(desc, dict) or not desc:
        raise ValueError("请选择含 minecraft:client_entity.description 的客户端实体文件")
    root = next((f.parent for f in path.parents if f.name == 'entity'), path.parent)
    scripts = desc.get('scripts', {})
    scripts = {k: scripts[k] for k in ('initialize', 'pre_animation') if scripts.get(k)}
    result = []
    particles = {}
    if desc.get('particle_effects') and (root/'particles').is_dir():
        for source in sorted((root/'particles').rglob('*.json')):
            if not source.resolve().is_relative_to(root):
                continue
            try:
                doc = read_json(source)
                effect = doc['particle_effect']['description']['identifier']
            except (OSError, ValueError, KeyError, TypeError):
                continue
            particles[effect] = str(source)
    definitions = {}
    sound_path = _local(root, 'sounds/sound_definitions.json', ('.json',))
    if desc.get('sound_effects') and sound_path:
        raw = read_json(sound_path)
        definitions = raw.get('sound_definitions', raw)
    for field, kind in KINDS.items():
        for key, identifier in desc.get(field, {}).items():
            if not isinstance(identifier, str):
                continue
            item = dict(alias=key, kind=kind, identifier=identifier)
            if kind == 'sound':
                item.update(_sound(root, definitions.get(identifier, {})))
            else:
                item['path'] = particles.get(identifier, '')
            result.append(item)
    aliases = {k: v for k, v in desc.get('animations', {}).items() if isinstance(v, str)}
    return result, aliases, scripts


def install(arm, assets):
    for data in assets:
        current = next((a for a in arm.blockblend_effect_files
                        if a.kind == data['kind'] and a.alias == data['alias']), None)
        item = current or arm.blockblend_effect_files.add()
        for key, value in data.items():
            if value != '' or not current:
                setattr(item, key, value)
