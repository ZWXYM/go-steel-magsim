"""Append-only record folders for the co-design platform.

Every record is a folder <prefix>_<12 hex> holding a frozen manifest.json written
once at creation. Jobs append state.json and their own output files; nothing in a
finished record is rewritten. Files listed in manifest['files'] are checked by
SHA-256 when a record is read.
"""
import hashlib
import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def write_text_lf(path, text):
    """Write UTF-8 text with LF line ends on every OS, so record hashes and downloads match across platforms."""
    with open(path, 'w', encoding='utf-8', newline='\n') as stream:
        stream.write(text)


def write_json_atomic(path, value):
    path = Path(path)
    tmp = path.with_name(path.name + '.tmp')
    write_text_lf(tmp, json.dumps(value, ensure_ascii=False, indent=2))
    os.replace(tmp, path)


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


class RecordStore:
    def __init__(self, root, prefix):
        self.root = Path(root).resolve()
        self.prefix = prefix
        self.root.mkdir(parents=True, exist_ok=True)
        self.pattern = re.compile(re.escape(prefix) + r'_[0-9a-f]{12}')

    def path(self, record_id):
        if not isinstance(record_id, str) or not self.pattern.fullmatch(record_id):
            raise ValueError('无效记录编号：' + str(record_id))
        path = (self.root / record_id).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError('记录超出存储目录')
        return path

    def new(self):
        record_id = self.prefix + '_' + uuid.uuid4().hex[:12]
        folder = self.path(record_id)
        folder.mkdir()
        return record_id, folder

    def freeze(self, folder, manifest, files=()):
        manifest = dict(manifest)
        manifest['files'] = {name: sha256_file(folder / name) for name in files}
        path = folder / 'manifest.json'
        with open(path, 'x', encoding='utf-8', newline='\n') as stream:
            stream.write(json.dumps(manifest, ensure_ascii=False, indent=2))
        return manifest

    def manifest(self, record_id, verify=True):
        folder = self.path(record_id)
        manifest = read_json(folder / 'manifest.json')
        if manifest.get('id') != record_id:
            raise ValueError('记录身份不符：' + record_id)
        if verify:
            for name, digest in manifest.get('files', {}).items():
                p = (folder / name).resolve()
                if not p.is_relative_to(folder) or not p.is_file() or sha256_file(p) != digest:
                    raise ValueError(f'{record_id} 的冻结文件缺失或已变化：{name}')
        return manifest

    def state(self, record_id):
        p = self.path(record_id) / 'state.json'
        return read_json(p) if p.is_file() else None

    def set_state(self, record_id, **fields):
        folder = self.path(record_id)
        state = self.state(record_id) or {}
        state.update(fields, updated_utc=utc_now())
        write_json_atomic(folder / 'state.json', state)
        return state

    def ids(self):
        return sorted((p.name for p in self.root.iterdir() if p.is_dir() and self.pattern.fullmatch(p.name)
                       and (p / 'manifest.json').is_file()), key=lambda n: (self.root / n / 'manifest.json').stat().st_mtime,
                      reverse=True)

    def file(self, record_id, name):
        folder = self.path(record_id)
        if not isinstance(name, str) or Path(name).is_absolute() or '..' in Path(name).parts:
            raise ValueError('无效文件名')
        p = (folder / name).resolve()
        if not p.is_relative_to(folder) or not p.is_file():
            raise ValueError('文件不存在：' + name)
        return p
