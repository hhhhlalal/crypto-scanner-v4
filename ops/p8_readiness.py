"""Read-only P8 operational evidence; missing observations remain unknown."""
from contextlib import closing
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import time

from app_version import APP_VERSION
from config import LEARNING, PAPER_PORTFOLIO, SCALP
from config.execution import EXECUTION
from learning.research.cohort import audit_database, digest, engine_fingerprint


def file_hash(path):
    value = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            value.update(chunk)
    return value.hexdigest()


def operational_audit(database, *, checkpoint=None, runtime=None):
    """Inspect a snapshot and current config without migrating or starting it."""
    path = Path(database).resolve(strict=True)
    audit = audit_database(path)
    config = {'scalp': asdict(SCALP), 'portfolio': asdict(PAPER_PORTFOLIO),
              'execution': asdict(EXECUTION)}
    result = {'format': 'p8-operational-audit-v1', 'generated_at_ms': int(time.time()*1000),
              'read_only': True, 'version': APP_VERSION, 'engine_hash': engine_fingerprint(),
              'database': str(path), 'configured_database': str(Path(LEARNING.database_path).resolve()),
              'dotenv_loading_enabled': os.getenv('SCANNER_SKIP_DOTENV') != '1',
              'configs': config, 'config_hash': digest(config), 'cohort_audit': audit,
              'backup': {'verified': False}, 'runtime': runtime or {'running': None},
              'timings': {}, 'active_trials': [], 'blocking_reasons': []}
    result['git_commit'] = subprocess.run(['git', 'rev-parse', 'HEAD'], capture_output=True,
                                        text=True, check=True).stdout.strip()
    for namespace, rows in audit['trials'].items():
        result['active_trials'].extend({'namespace': namespace, **row} for row in rows
                                     if row.get('state') not in ('COMPLETED', 'CANCELLED', 'STOPPED', 'FAILED'))
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as conn:
        conn.execute('PRAGMA query_only=ON')
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='learning_metadata'").fetchone():
            row = conn.execute("SELECT value,updated_at_ms FROM learning_metadata WHERE key='scalp_execution_metrics'").fetchone()
            if row:
                result['execution_metrics'] = json.loads(row[0])
                result['execution_metrics_recorded_at_ms'] = row[1]
    metrics = result.get('execution_metrics', {})
    for name in ('event_to_commit_ms', 'queue_ms', 'matching_ms', 'db_wait_ms', 'receive_age_ms'):
        item = metrics.get('timings', {}).get(name, {})
        result['timings'][name] = {key: item.get(key) for key in ('p50', 'p95', 'p99', 'count')}
    if checkpoint:
        from learning.sources.archive import verify_archive
        receipt = json.loads(Path(checkpoint).read_text(encoding='utf-8-sig'))
        verified = verify_archive(receipt['archive']['directory'])
        restored = Path(receipt['restored_database'])
        backups = Path(receipt['runtime_backup'])
        hashes = receipt['runtime_file_hashes']
        result['backup'] = {'verified': bool(verified['verified']) and
                            file_hash(restored) == verified['sha256'] and
                            all(file_hash(backups / name) == expected for name, expected in hashes.items()),
                            'archive_hash': verified['sha256'], 'runtime_files': len(hashes),
                            'tables': len(verified['row_counts']),
                            'source_matches_snapshot': file_hash(path) == verified['sha256']}
    blockers = result['blocking_reasons']
    if not result['backup']['verified']:
        blockers.append('backup_restore_not_verified')
    if result['active_trials']:
        blockers.append('active_trial_requires_version_audit')
    if not result['runtime'].get('running'):
        blockers.append('runtime_not_observed_running')
    if not all(item.get('count') for item in result['timings'].values()):
        blockers.append('insufficient_execution_latency_observations')
    result['operational_evidence_complete'] = not blockers
    return result
