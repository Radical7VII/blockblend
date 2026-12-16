"""Per-action file identity. A row save never flushes the whole rig."""
from array import array
from functools import lru_cache
from hashlib import blake2b
import json
from pathlib import Path

import bpy

from . import animlib, coord, exporter_anim, exporter_geo, motion_time, serialize_mc, workspace, workspace_assets
from .workspace_ui import ASSETS, LINK, root

# Explicit imports and Save As outside a component are never included in
# "Save workspace model". They require a click on their own row/file.
EXTERNAL = 'blockblend_animation_files'


@lru_cache(maxsize=4)
def _index(local, other):
    links, stamps = {}, {}
    for blob in (local, other):
        for b in json.loads(blob):
            links[b['id']] = (b['path'], b['name'])
            stamps[b['id']] = b.get('stamp')
    return links, stamps


def sources(arm):
    return _index(arm.get(ASSETS, '[]'), arm.get(EXTERNAL, '[]'))[0]


def _stamp(scene, arm, entry, action):
    """Fingerprint editable data only. Never evaluate a pose or read a file in draw()."""
    h = blake2b(digest_size=16)

    def add(*values):
        h.update(repr(values).encode())

    first, last = motion_time.frame_range(scene, arm, entry, action)
    add(coord.effective_fps(scene), float(first), float(last), entry['loop'],
        *(entry.get(k) for k in animlib.ANIM_FIELDS),
        *(action.get(k) for k in ('blockblend_kf', 'blockblend_unbound', 'blockblend_metadata')))
    for fc in serialize_mc._anim_fcurves(action, arm):
        points = fc.keyframe_points
        add(fc.data_path, fc.array_index, fc.extrapolation, fc.mute,
            bool(fc.group and fc.group.mute), len(points))
        if points:
            coordinates = array('f', [0.0]) * (len(points)*2)
            for attr in ('co', 'handle_left', 'handle_right'):
                points.foreach_get(attr, coordinates)
                h.update(coordinates)
            modes = array('i', [0]) * len(points)
            for attr in ('interpolation', 'easing'):
                points.foreach_get(attr, modes)
                h.update(modes)
        if fc.sampled_points:
            samples = array('f', [0.0]) * (len(fc.sampled_points)*2)
            fc.sampled_points.foreach_get('co', samples)
            h.update(samples)
        for mod in fc.modifiers:
            for prop in mod.bl_rna.properties:
                if prop.type in {'BOOLEAN', 'ENUM', 'FLOAT', 'INT'} and prop.identifier not in {
                        'show_expanded', 'active', 'is_valid'}:
                    value = getattr(mod, prop.identifier)
                    add(prop.identifier, tuple(value) if getattr(prop, 'is_array', False) else value)
    return h.hexdigest()


def mark_saved(scene, arm, bindings):
    """Called after successful load or commit, only for the rows involved."""
    by_uid = {b['id']: b for b in bindings}
    for entry, action in animlib.action_entries(bpy.data, arm):
        if entry['id'] in by_uid and action:
            by_uid[entry['id']]['stamp'] = _stamp(scene, arm, entry, action)


def status(scene, arm, entry, action):
    stamps = _index(arm.get(ASSETS, '[]'), arm.get(EXTERNAL, '[]'))[1]
    uid = entry['id']
    if uid not in stamps:
        return '未选文件', 'FILE_NEW'
    if not stamps[uid]:  # Linked by an older plugin, no known local baseline.
        return '已关联', 'LINKED'
    if _stamp(scene, arm, entry, action) != stamps[uid]:
        return '有改动', 'FILE_TICK'
    return '已保存', 'CHECKMARK'


def _store(arm, key, bindings):
    arm[key] = json.dumps(bindings, ensure_ascii=False)
    if key == ASSETS and LINK in arm:
        link = json.loads(arm[LINK])
        link['count'] = len(bindings)
        arm[LINK] = json.dumps(link)
    if hasattr(arm, 'blockblend_motion_rows'):
        from . import motion_ui
        motion_ui.sync_motion_rows(arm, sync_index=False)


def forget(arm, uid):
    for key in (ASSETS, EXTERNAL):
        if key in arm:
            _store(arm, key, [b for b in json.loads(arm[key]) if b['id'] != uid])


def _directory(scene, arm):
    directory = Path(json.loads(arm[LINK])['key'][0])
    if root(scene) != directory:
        raise ValueError('此动作属于另一个工作目录，请先切回原目录')
    return directory


def available(scene, arm):
    """Other clips in this resource pack, including unreferenced siblings."""
    directory = _directory(scene, arm)
    model = directory / json.loads(arm[LINK])['key'][1]
    pack = workspace_assets.pack_root(directory, model)
    for path, doc in workspace_assets.documents(pack, 'animations'):
        for name in workspace_assets.mapping(doc.get('animations')):
            yield path.relative_to(directory).as_posix(), name


def load(context, arm, relative, name):
    """Load just the selected action, or switch to the already edited copy."""
    for uid, source in sources(arm).items():
        if source == (relative, name):
            return uid
    directory = _directory(context.scene, arm)
    path = workspace.source(directory, relative)
    raw = {name: json.loads(path.read_bytes())['animations'][name]}
    clips = exporter_anim.parse_entries(path, raw)
    job = exporter_anim.AnimationImport(context.scene, arm, clips)
    try:
        while not job.done:
            job.step(128)
        bind_import(context, arm, path, job.created, raw)
        return job.created[0]['blockblend_id']
    except Exception:
        job.cancel()
        raise


def suggested_path(scene, arm, action):
    group = bpy.path.clean_name(action.blockblend_export_group or 'default')
    path = action.get('blockblend_suggest_file')
    if path and Path(path).is_absolute():
        return Path(path)
    if LINK in arm:
        directory = _directory(scene, arm)
        if path:
            return workspace.source(directory, path)
        for relative, _ in sources(arm).values():
            if Path(relative).name == group + exporter_anim.SUFFIX:
                return directory / relative
        model = directory / json.loads(arm[LINK])['key'][1]
        pack = workspace_assets.pack_root(directory, model)
        folder = pack / 'animations'
        return (folder if folder.is_dir() else pack) / (group + exporter_anim.SUFFIX)
    return Path(bpy.path.abspath('//' + group + exporter_anim.SUFFIX))


def _snapshot(context, arm, bindings):
    context.view_layer.update()
    payload = exporter_geo.snapshot(context.scene, arm, animations=True)
    animations = {a['id']: a for a in payload['animations']}
    result = {}
    for b in bindings:
        name, uid = b['name'], b['id']
        if uid not in animations:
            raise ValueError(f'找不到动作 {name}，请重新选择')
        clip = dict(animations[uid], name=name)
        result[uid] = exporter_anim.animation_file(payload, [clip], numeric=False)['animations'][name]
    return result


def _bind(context, arm, path, additions):
    mark_saved(context.scene, arm, additions)
    key, relative = EXTERNAL, str(path)
    if LINK in arm:
        directory = Path(json.loads(arm[LINK])['key'][0])
        if directory in path.parents and root(context.scene) == directory:
            key, relative = ASSETS, path.relative_to(directory).as_posix()
    existing = json.loads(arm.get(key, '[]'))
    occupied = {(b['path'], b['name']) for b in existing}
    for binding in additions:
        # Re-importing the same file creates editable copies, never a second writer.
        if (relative, binding['name']) not in occupied:
            existing.append(dict(binding, path=relative))
    _store(arm, key, existing)


def bind_import(context, arm, path, created, originals):
    bindings = [dict(id=action['blockblend_id'], name=name, digest=workspace.fingerprint(raw))
                for action, (name, raw) in zip(created, originals.items())]
    snapshots = _snapshot(context, arm, bindings)
    for b in bindings:
        b['base'] = snapshots[b['id']]
    _bind(context, arm, path, bindings)


def save_all(context, arm):
    """Stage every linked clip together. No mesh, material or PNG export."""
    if context.scene.blockblend_enabled:
        raise ValueError('请先停止在线同步再写入本地动画文件')
    groups = {key: json.loads(arm[key]) for key in (ASSETS, EXTERNAL) if key in arm}
    clips = [b for group in groups.values() for b in group]
    if not clips:
        raise ValueError('请先为新动作选择保存位置')
    snapshots = _snapshot(context, arm, clips)
    changes = []
    for key, bindings in groups.items():
        if key == ASSETS and bindings:
            workspace_assets.stage_clips(_directory(context.scene, arm), bindings, snapshots, changes)
        elif key == EXTERNAL:
            for parent in {Path(b['path']).parent for b in bindings}:
                subset = [b for b in bindings if Path(b['path']).parent == parent]
                workspace_assets.stage_clips(parent, subset, snapshots, changes)
    workspace.commit(changes)
    mark_saved(context.scene, arm, clips)
    for key, bindings in groups.items():
        _store(arm, key, bindings)
    return len(changes)


def save(context, arm, action, *, filepath='', whole_file=False):
    if context.scene.blockblend_enabled:
        raise ValueError('请先停止在线同步再写入本地动画文件')
    uid = action['blockblend_id']
    for key in (ASSETS, EXTERNAL):
        bindings = json.loads(arm.get(key, '[]'))
        target = next((b for b in bindings if b['id'] == uid), None)
        if not target:
            continue
        relative = target['path']
        directory = _directory(context.scene, arm) if key == ASSETS else Path(relative).parent
        selected = [b for b in bindings if b['path'] == relative] if whole_file else [target]
        changes = []
        workspace_assets.stage_clips(directory, selected, _snapshot(context, arm, selected), changes)
        workspace.commit(changes)
        mark_saved(context.scene, arm, selected)
        _store(arm, key, bindings)
        return Path(relative).name, len(selected), bool(changes)
    if not filepath or whole_file:
        raise ValueError('请为新动作选择动画 JSON 文件')
    path = Path(bpy.path.abspath(filepath)).resolve()
    if path.suffix.lower() != '.json':
        path = path.with_name(path.name + exporter_anim.SUFFIX)
    name = action.name
    binding = dict(id=uid, name=name)
    data = _snapshot(context, arm, [binding])[uid]
    if path.exists():
        raw = path.read_bytes()
        doc = json.loads(raw)
        if not isinstance(doc, dict) or not isinstance(doc.get('animations'), dict):
            raise ValueError('目标文件不是基岩版动画文件，请选择其他文件')
        if name in doc['animations']:
            raise ValueError(f'文件中已有 {name}，请先重命名新动作或另选文件')
        doc['animations'][name] = data
        workspace.commit([(path, raw, workspace.encode_json(doc, raw))])
    else:
        doc = {'format_version': '1.8.0', 'animations': {name: data}}
        content = workspace.encode_json(doc, b'')
        with path.open('xb') as out:
            out.write(content)
    binding.update(base=data, digest=workspace.fingerprint(data))
    _bind(context, arm, path, [binding])
    return path.name, 1, True
