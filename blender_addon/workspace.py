"""Bedrock workspace index and guarded, single-geometry updates."""
import hashlib
import json
import os
from pathlib import Path
import tempfile


def source(root, relative, suffix='.json'):
    root = Path(root).resolve()
    path = (root / relative).resolve()
    if root not in path.parents or path.suffix.lower() != suffix or not path.is_file():
        raise ValueError('源文件已移动或不在工作目录内，请刷新列表')
    return path


def models(data):
    entries = data.get('minecraft:geometry') if isinstance(data, dict) else None
    if isinstance(entries, dict):
        entries = [entries]
    for index, model in enumerate(entries if isinstance(entries, list) else []):
        if not isinstance(model, dict) or not isinstance(model.get('bones'), list):
            continue
        desc = model.get('description')
        if isinstance(desc, dict) and isinstance(desc.get('identifier'), str):
            yield index, desc['identifier'], model


def scan(root):
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError('请选择有效的组件或资源包目录')
    rows, errors = [], []
    visited = set()
    for folder, dirs, files in os.walk(root, onerror=errors.append):
        here = Path(folder).resolve()
        if here in visited or (here != root and root not in here.parents):
            dirs.clear()
            continue
        visited.add(here)
        dirs[:] = [d for d in dirs if d not in {'.git', 'node_modules', '.venv'}]
        for name in files:
            if not name.lower().endswith('.json'):
                continue
            relative = (Path(folder) / name).relative_to(root).as_posix()
            try:
                path = Path(folder) / name
                if path.is_symlink():
                    continue
                raw = path.read_bytes()
                if b'minecraft:geometry' in raw:
                    data = json.loads(raw.decode('utf-8-sig'))
                    rows.extend((relative, i, key) for i, key, _ in models(data))
            except (OSError, ValueError, RecursionError) as exc:
                errors.append(exc)
    return sorted(rows), len(errors)


def fingerprint(model):
    return hashlib.sha256(json.dumps(model, sort_keys=True).encode()).hexdigest()


def read(path, index, identifier):
    raw = path.read_bytes()
    doc = json.loads(raw.decode('utf-8-sig'))
    for i, key, model in models(doc):
        if (i, key) == (index, identifier):
            return raw, doc, model
    raise ValueError('模型标识或顺序已改变，请刷新列表')


def merge_fields(original, before, after):
    result = dict(original)
    for key in before.keys() | after.keys():
        if before.get(key) == after.get(key):
            continue
        if key not in after:
            result.pop(key, None)
        else:
            result[key] = after[key]
    return result


def merge_bones(original, before, after):
    def by_name(items):
        mapping = {b['name']: b for b in items}
        if len(mapping) != len(items):
            raise ValueError('骨骼重名，无法安全写回')
        return mapping

    old, base, current = map(by_name, (original, before, after))
    if old.keys() != base.keys() or not current:
        raise ValueError('导入前后的骨骼无法匹配，请另存导出')
    # Blender may reorder objects after duplication, deletion or reparenting.
    # Carry original cube extensions by object ID, never by the new list position.
    prior = {}
    for name, bone in base.items():
        originals = old[name].get('cubes', [])
        cubes = bone.get('cubes', [])
        if len(originals) != len(cubes):
            raise ValueError('方块数量与上次快照不匹配，请另存导出')
        for original_cube, cube in zip(originals, cubes):
            prior[cube['_uid']] = (original_cube, cube)
    result = []
    for name in list(old) + [n for n in current if n not in old]:
        if name not in current:
            continue
        a, b, c = old.get(name, {}), base.get(name, {}), current[name]
        bone = merge_fields(a, b, c)
        if c.get('cubes'):
            bone['cubes'] = []
            for cube in c['cubes']:
                original_cube, previous = prior.get(cube['_uid'], ({}, {}))
                merged = merge_fields(original_cube, previous, cube)
                merged.pop('_uid', None)
                bone['cubes'].append(merged)
        result.append(bone)
    return result


def atomic_write(path, content, expected=None):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        tmp = Path(handle.name)
    try:
        tmp.write_bytes(content)
        if expected is not None and path.read_bytes() != expected:
            raise ValueError('写入期间文件已变化，已停止保存')
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def save(path, index, identifier, digest, before, after, changes=None):
    raw, doc, model = read(path, index, identifier)
    if fingerprint(model) != digest:
        raise ValueError('磁盘中的模型已被修改，已停止覆盖。请另存导出或重新导入')
    updated = merge_bones(model['bones'], before, after)
    if updated == model['bones']:
        return digest
    model['bones'] = updated
    change = (path, raw, encode_json(doc, raw))
    if changes is None:
        commit([change])
    else:
        changes.append(change)
    return fingerprint(model)


def encode_json(doc, raw):
    encoding = 'utf-8-sig' if raw.startswith(b'\xef\xbb\xbf') else 'utf-8'
    content = json.dumps(doc, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
    if b'\r\n' in raw:
        content = content.replace('\n', '\r\n')
    return content.encode(encoding)


def commit(changes):
    if len({path for path, _, _ in changes}) != len(changes):
        raise ValueError('多个资源指向同一文件，无法安全写回')
    for path, raw, _ in changes:
        if path.read_bytes() != raw:
            raise ValueError(f'{path.name} 已在外部修改，停止写入')
    for path, raw, _ in changes:
        atomic_write(path.with_name(path.name + '.blockblend.bak'), raw)
    done = []
    try:
        for path, raw, content in changes:
            atomic_write(path, content, raw)
            done.append((path, raw, content))
    except Exception:
        for path, raw, content in reversed(done):
            atomic_write(path, raw, content)
        raise
