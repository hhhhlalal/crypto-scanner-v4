"""Immutable shadow bundles and one transactional pointer for both heads.

The registry lives beside the configured fill model so predictors, CLI and
scanner resolve the same pointer without relying on a process-local cache.
SQLite commits the pointer and its audit event together; files are fully
written and validated before that transaction. Legacy files are read only
until the first atomic publication or explicit governance enrollment.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from pathlib import Path

from learning.learning_efficacy import seal_report
from learning.governance.policy_registry import encode
from learning.governance.kernel import publish_with_audit


def sealed(value):
    return isinstance(value, dict) and value == seal_report(value)


def registry_path(config):
    return Path(str(config.active_fill_model_path)+'.registry.sqlite3').resolve()


def content_fingerprint(bundle):
    return hashlib.sha256(encode({'metadata':bundle['metadata'],
        'files':{k:v['sha256'] for k,v in bundle['files'].items()}}).encode()).hexdigest()


def validate_bundle(bundle):
    if not sealed(bundle) or bundle.get('version') != 'shadow-bundle-v1':
        raise ValueError('Invalid shadow bundle manifest')
    if bundle.get('content_fingerprint') != content_fingerprint(bundle):
        raise ValueError('Invalid shadow content identity')
    for artifact in bundle['files'].values():
        path = Path(artifact['path'])
        if path.stat().st_size > 16*1024*1024 or hashlib.sha256(path.read_bytes()).hexdigest() != artifact['sha256']:
            raise ValueError('Shadow bundle file changed')
    return bundle


def freeze_bundle(config, fill_path, profit_path):
    from learning.economic_learning import ECONOMIC_FEATURE_ORDER, EconomicSetupPredictor
    from learning.trainer import AdaptiveTrainer

    for source in (str(fill_path),str(profit_path)):
        for suffix in ('','.meta.json'):
            if Path(source+suffix).stat().st_size > 16*1024*1024:
                raise ValueError('Shadow bundle file exceeds 16 MiB')
    meta = EconomicSetupPredictor.load_pair_metadata(str(fill_path), str(profit_path))
    if (not meta or meta.get('model_role') != 'economic_setup_shadow_two_stage'
            or meta.get('feature_order') != list(ECONOMIC_FEATURE_ORDER)
            or not meta.get('run_id')):
        raise ValueError('A complete compatible economic shadow pair is required')
    folder = registry_path(config).parent/'shadow_bundles'/uuid.uuid4().hex
    folder.mkdir(parents=True, exist_ok=False)
    try:
        files = {}
        for head, source in (('fill',fill_path),('profit',profit_path)):
            keys_paths = [
                (head, Path(source)),
                (head+'_meta', Path(str(source)+'.meta.json'))
            ]
            if Path(str(source)+'.xgb').exists():
                keys_paths.append((head+'_xgb', Path(str(source)+'.xgb')))
                
            for key, raw_path in keys_paths:
                if raw_path.stat().st_size > 16*1024*1024:
                    raise ValueError('Shadow bundle file exceeds 16 MiB')
                raw = raw_path.read_bytes()
                
                if key.endswith('_meta'):
                    suffix = '.txt.meta.json'
                elif key.endswith('_xgb'):
                    suffix = '.txt.xgb'
                else:
                    suffix = '.txt'
                    
                path = folder/(head+suffix)
                with path.open('wb') as output:
                    output.write(raw)
                    output.flush()
                    os.fsync(output.fileno())
                files[key] = {'path':str(path), 'sha256':hashlib.sha256(raw).hexdigest()}
        frozen = EconomicSetupPredictor.load_pair_metadata(files['fill']['path'],files['profit']['path'])
        if frozen != meta or EconomicSetupPredictor.load_metadata(files['profit']['path']) != meta:
            raise ValueError('Metadata changed during bundle capture')
        lgb, *_ = AdaptiveTrainer._imports()
        for head in ('fill','profit'):
            if lgb.Booster(model_file=files[head]['path']).num_feature() != len(ECONOMIC_FEATURE_ORDER):
                raise ValueError('Bundle feature count mismatch')
        bundle = {'version':'shadow-bundle-v1', 'run_id':meta['run_id'], 'metadata':meta, 'files':files}
        return seal_report({**bundle,'content_fingerprint':content_fingerprint(bundle)})
    except Exception:
        shutil.rmtree(folder)
        raise


class ModelRegistry:
    def __init__(self, config):
        self.path = registry_path(config)

    @staticmethod
    def read_conn(conn):
        row = conn.execute('SELECT state_json FROM shadow_registry WHERE id=1').fetchone()
        if row is None:
            return None
        value = json.loads(row[0])
        if not sealed(value) or value.get('version') != 'shadow-registry-v1':
            raise ValueError('Invalid shadow registry')
        return value

    def read(self):
        if not self.path.exists():
            return None
        with closing(sqlite3.connect(self.path.as_uri()+'?mode=ro', uri=True, timeout=10)) as conn:
            return self.read_conn(conn)

    @contextmanager
    def transaction(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=30)
        try:
            conn.executescript('''
                CREATE TABLE IF NOT EXISTS shadow_registry(id INTEGER PRIMARY KEY CHECK(id=1),state_json TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS shadow_registry_events(id INTEGER PRIMARY KEY AUTOINCREMENT,
                    at_ms INTEGER NOT NULL,reason TEXT NOT NULL,state_json TEXT NOT NULL);
                CREATE TRIGGER IF NOT EXISTS shadow_events_no_update BEFORE UPDATE ON shadow_registry_events
                    BEGIN SELECT RAISE(ABORT,'model audit is immutable'); END;
                CREATE TRIGGER IF NOT EXISTS shadow_events_no_delete BEFORE DELETE ON shadow_registry_events
                    BEGIN SELECT RAISE(ABORT,'model audit is immutable'); END;
            ''')
            conn.execute('BEGIN IMMEDIATE')
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def write_conn(conn, state, reason):
        state = seal_report({**state, 'version':'shadow-registry-v1', 'updated_at_ms':int(time.time()*1000)})

        def write_state():
            conn.execute('INSERT OR REPLACE INTO shadow_registry VALUES (1,?)', (encode(state),))
            return state

        return publish_with_audit(write_state=write_state,
            append_event=lambda updated: conn.execute(
                'INSERT INTO shadow_registry_events(at_ms,reason,state_json) VALUES (?,?,?)',
                (updated['updated_at_ms'],reason,encode(updated))))


def active_paths(config):
    """Fail closed on registry/file corruption; never quietly revive legacy files."""
    registry = ModelRegistry(config)
    try:
        state = registry.read()
        if state is None:
            return str(config.active_fill_model_path), str(config.active_profit_model_path)
        active = validate_bundle(state['active'])
        return active['files']['fill']['path'], active['files']['profit']['path']
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        missing = str(registry.path)+'.invalid'
        return missing, missing


def publish_training_pair(config, fill_path, profit_path):
    """Existing training gates still apply; managed registries require a trial."""
    registry = ModelRegistry(config)
    with registry.transaction() as conn:
        state = registry.read_conn(conn)
        if state and state.get('managed'):
            return False
        bundle = freeze_bundle(config,fill_path,profit_path)
        registry.write_conn(conn, {'managed':False, 'phase':'unmanaged', 'active':bundle,
            'previous':state.get('active') if state else None}, 'historical_shadow_gates_passed')
    return True
