"""Verified standalone SQLite snapshots, including committed WAL contents."""
from contextlib import closing
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import time
import uuid
from app_version import APP_VERSION

FORMAT = 'learning-archive-v1'


def _hash(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _inventory(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as conn:
        if conn.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
            raise ValueError('Archive SQLite integrity check failed')
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        counts = {name: conn.execute('SELECT COUNT(*) FROM "' + name.replace('"', '""') + '"').fetchone()[0] for name in tables}
        schema = conn.execute("SELECT type,name,tbl_name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name").fetchall()
    return counts, hashlib.sha256(json.dumps(schema, separators=(',', ':')).encode()).hexdigest()


def verify_archive(directory):
    directory = Path(directory).resolve()
    manifest = json.loads((directory / 'manifest.json').read_text(encoding='utf-8'))
    if manifest.get('format') != FORMAT or manifest.get('database') != 'snapshot.db':
        raise ValueError('Unsupported archive manifest')
    database = directory / 'snapshot.db'
    if any(Path(str(database) + suffix).exists() and Path(str(database) + suffix).stat().st_size
           for suffix in ('-wal', '-journal')):
        raise ValueError('Archive checksum cannot cover an unexpected SQLite sidecar')
    if database.is_symlink() or _hash(database) != manifest.get('sha256'):
        raise ValueError('Archive checksum mismatch')
    counts, schema = _inventory(database)
    if counts != manifest.get('row_counts') or schema != manifest.get('schema_sha256'):
        raise ValueError('Archive inventory/schema mismatch')
    return {'verified': True, 'directory': str(directory), **manifest}


def create_archive(database_path, output_root, *, purpose='manual', timeout_seconds=120):
    if isinstance(timeout_seconds, bool) or not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError('timeout_seconds must be finite and positive')
    source = Path(database_path).resolve(strict=True)
    if not source.is_file():
        raise ValueError('Source database must exist')
    root = Path(output_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    directory = root / (time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()) + '-' + uuid.uuid4().hex)
    directory.mkdir()
    database = directory / 'snapshot.db'
    started = time.monotonic()

    def progress(*_):
        if time.monotonic() - started > timeout_seconds:
            raise TimeoutError('Archive backup exceeded time budget')

    try:
        with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as src, \
                closing(sqlite3.connect(database)) as dst:
            src.backup(dst, pages=256, progress=progress, sleep=0.01)
            dst.execute('PRAGMA journal_mode=DELETE')
        counts, schema = _inventory(database)
        with database.open('rb+') as stream:
            os.fsync(stream.fileno())
        manifest = {'format': FORMAT, 'app_version': APP_VERSION, 'sqlite_version': sqlite3.sqlite_version,
                    'database': 'snapshot.db', 'sha256': _hash(database),
                    'schema_sha256': schema, 'row_counts': counts, 'purpose': purpose,
                    'created_at_ms': int(time.time()*1000), 'source_name': source.name}
        with (directory / 'manifest.json').open('x', encoding='utf-8') as stream:
            json.dump(manifest, stream, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        if os.name == 'posix':
            for folder in (directory, root, root.parent):
                descriptor = os.open(folder, os.O_RDONLY)
                try:
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
        return verify_archive(directory)
    except BaseException:
        # Preserve failed files for diagnosis, but never a success manifest.
        (directory / 'manifest.json').unlink(missing_ok=True)
        raise
