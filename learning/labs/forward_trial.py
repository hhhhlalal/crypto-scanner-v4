"""Frozen, prospective matched forecasts on accepted paper setups only.

One fixed enrollment window per model pair. Missing forecasts/outcomes stay
in the denominator; nothing here promotes models or manages capital.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import time
import uuid
from dataclasses import asdict
from pathlib import Path
from importlib.metadata import version
from types import SimpleNamespace

import numpy as np
import pandas as pd

from config import (ECONOMIC_LEARNING, FORWARD_TRIAL, LEARNING,
                    LEARNING_EFFICACY, LearningEfficacyConfig, TRADE_LIFECYCLE)
from learning.data_quality import timeframe_to_milliseconds
from learning.economic_learning import ECONOMIC_FEATURE_ORDER, EconomicSetupPredictor
from learning.economic_payoff import PAYOFF_FEATURES, predictions
from learning.feedback_store import FeedbackStore
from learning.learning_efficacy import EFFICACY_VERSION, compare_predictions, evidence_ready, seal_report
from learning.policy_registry import encode
from learning.regime_calibration import CalibrationGuard, calibration_guard

TRIAL_VERSION = 'forward-learning-trial-v2'
FEATURE_HASH = hashlib.sha256('|'.join(ECONOMIC_FEATURE_ORDER).encode()).hexdigest()[:16]
ARMS = ('candidate', 'control')


def _namespace(value):
    if value not in ("forward", "challenger", "monitor"):
        raise ValueError("Invalid trial namespace")
    return value


def _now():
    return int(time.time()*1000)


def _sealed(value):
    try:
        return isinstance(value, dict) and value == seal_report(value)
    except (TypeError,ValueError,OverflowError):
        return False


def _report_matches(report, trial, bundle):
    return (_sealed(report) and report.get('version') == TRIAL_VERSION
        and report.get('trial_id') == trial['trial_id'] and report.get('run_id') == trial['run_id']
        and report.get('bundle_fingerprint') == bundle['report_fingerprint'])


def _engine():
    learning_dir = Path(__file__).resolve().parent.parent

    def _find(f: str) -> Path:
        name = Path(f).name
        for sub in ("", "store", "portfolio", "tracker", "governance", "labs"):
            cand = learning_dir / sub / name if sub else learning_dir / name
            if cand.is_file():
                return cand
        return learning_dir / f

    files = ('forward_trial.py','economic_payoff.py','economic_learning.py','trainer.py','feedback.py',
             'feature_schema.py','model_bundles.py','model_governance.py','regime_calibration.py',
             'risk_engine.py','_portfolio_sizing.py','_portfolio_execution.py','_live_matching.py',
             'execution_simulator.py')
    return {'code':hashlib.sha256(b''.join(_find(f).read_bytes() for f in files)).hexdigest(),
            'runtime':{name:version(name) for name in ('numpy','pandas','lightgbm','scikit-learn')}}


def _model_bytes(path):
    path = Path(path)
    if path.stat().st_size > 16*1024*1024:
        raise ValueError('Forward trial model exceeds 16 MiB work budget')
    return path.read_bytes()


def trial_status(store, strategy, policy, target, namespace="forward"):
    """Cached dashboard/CLI read: never load models, score or open a trial."""
    namespace = _namespace(namespace)
    with store._connect() as conn:
        if not conn.execute(f"SELECT 1 FROM sqlite_master WHERE name='{namespace}_trials'").fetchone():
            return {'status': 'not_started'}
        row = conn.execute(f"""SELECT t.*,s.state,s.reason FROM {namespace}_trials t
            JOIN {namespace}_trial_state s USING(trial_id)
            WHERE t.strategy=? AND t.policy=? AND t.target=? ORDER BY t.started_at_ms DESC LIMIT 1""",
            (strategy, policy, target)).fetchone()
    if row is None:
        return {'status': 'not_started'}
    try:
        bundle = json.loads(row['bundle_json'])
    except (TypeError,ValueError):
        return {'status':'invalid_bundle'}
    if not _sealed(bundle):
        return {'status': 'invalid_bundle'}
    raw = store.get_metadata(f'{namespace}_trial_report:'+row['trial_id'])
    try:
        report = json.loads(raw) if raw else None
    except (TypeError,ValueError):
        return {'status':'invalid_report'}
    if report is not None and not _report_matches(report,row,bundle):
        return {'status': 'invalid_report'}
    return {'status': row['state'], 'reason': row['reason'], 'trial_id': row['trial_id'],
        'run_id': row['run_id'], 'started_at_ms': row['started_at_ms'], 'ends_at_ms': row['ends_at_ms'],
        'report': report, 'advisory_only': True, 'auto_applied': False}


class ForwardTrial:
    def __init__(self, store, learning=LEARNING, policy=TRADE_LIFECYCLE,
                 economic=ECONOMIC_LEARNING, config=FORWARD_TRIAL, efficacy=LEARNING_EFFICACY, *, namespace="forward"):
        self.namespace = _namespace(namespace)
        self.store, self.learning, self.policy = store, learning, policy
        self.economic, self.config, self.efficacy = economic, config, efficacy
        config.validate()
        efficacy.validate()
        self.scope = (learning.strategy_version, policy.policy_version, economic.target_version)
        self._cache = None
        FeedbackStore(store)
        with store._connect() as conn:
            conn.executescript(f"""
                CREATE TABLE IF NOT EXISTS {self.namespace}_trials (
                    trial_id TEXT PRIMARY KEY,run_id TEXT NOT NULL,strategy TEXT NOT NULL,
                    policy TEXT NOT NULL,target TEXT NOT NULL,started_at_ms INTEGER NOT NULL,
                    ends_at_ms INTEGER NOT NULL,bundle_json TEXT NOT NULL,
                    UNIQUE(run_id,strategy,policy,target));
                CREATE INDEX IF NOT EXISTS ix_{self.namespace}_trials_scope ON {self.namespace}_trials(strategy,policy,target,started_at_ms);
                CREATE TABLE IF NOT EXISTS {self.namespace}_trial_state (
                    trial_id TEXT PRIMARY KEY REFERENCES {self.namespace}_trials(trial_id),
                    strategy TEXT NOT NULL,policy TEXT NOT NULL,target TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('active','stopped','complete')),
                    reason TEXT NOT NULL);
                CREATE UNIQUE INDEX IF NOT EXISTS ix_one_{self.namespace}_trial ON {self.namespace}_trial_state(strategy,policy,target)
                    WHERE state='active';
                CREATE TABLE IF NOT EXISTS {self.namespace}_trial_predictions (
                    trial_id TEXT NOT NULL REFERENCES {self.namespace}_trials(trial_id),
                    paper_trade_id TEXT NOT NULL REFERENCES paper_trades(paper_trade_id),
                    prediction_id TEXT NOT NULL REFERENCES feedback_predictions(prediction_id),
                    captured_at_ms INTEGER NOT NULL,pair_json TEXT NOT NULL,
                    PRIMARY KEY(trial_id,paper_trade_id));
                CREATE INDEX IF NOT EXISTS ix_trial_paper_window ON paper_trades(strategy_version,policy_version,signal_time_ms,paper_trade_id);
                CREATE TABLE IF NOT EXISTS {self.namespace}_trial_reports (
                    fingerprint TEXT PRIMARY KEY,trial_id TEXT NOT NULL REFERENCES {self.namespace}_trials(trial_id),
                    generated_at_ms INTEGER NOT NULL,report_json TEXT NOT NULL);
            """)
            for table in (f'{self.namespace}_trials',f'{self.namespace}_trial_predictions',f'{self.namespace}_trial_reports'):
                for action in ('UPDATE','DELETE'):
                    conn.execute(f"""CREATE TRIGGER IF NOT EXISTS {table}_no_{action.lower()}
                        BEFORE {action} ON {table} BEGIN SELECT RAISE(ABORT,'forward evidence is immutable'); END""")

    def _trial(self, *, active=False):
        with self.store._connect() as conn:
            row = conn.execute(f"""SELECT t.*,s.state FROM {self.namespace}_trials t
                JOIN {self.namespace}_trial_state s USING(trial_id) WHERE t.strategy=? AND t.policy=? AND t.target=?"""
                + (" AND s.state='active'" if active else '') + ' ORDER BY t.started_at_ms DESC LIMIT 1',self.scope).fetchone()
        return dict(row) if row else None

    def _models(self, bundle):
        """Hash every frozen model before using a cached booster; metadata is sealed."""
        if not _sealed(bundle) or bundle['version'] != TRIAL_VERSION:
            raise ValueError('Invalid frozen bundle')
        if bundle['engine'] != _engine():
            raise ValueError('Trial prediction engine/runtime changed; stop and register a new model pair')
        CalibrationGuard(**bundle['regime_guard'])
        bytes_cache = {}
        texts = {}
        for arm in ARMS:
            bytes_cache[arm] = {}
            texts[arm] = {}
            for key in bundle['arms'][arm]['models']:
                artifact = bundle['arms'][arm]['models'][key]
                raw = _model_bytes(artifact['path'])
                if hashlib.sha256(raw).hexdigest() != artifact['sha256']:
                    raise ValueError('Frozen model changed')
                bytes_cache[arm][key] = raw
                if not key.endswith('_xgb'):
                    texts[arm][key] = raw.decode('utf-8')
        fingerprint = bundle['report_fingerprint']
        if self._cache and self._cache[0] == fingerprint:
            return self._cache[1]
        from learning.trainer import AdaptiveTrainer
        lgb, *_ = AdaptiveTrainer._imports()
        import xgboost as xgb
        
        class EnsemblePredictor:
            def __init__(self, lgb_model, xgb_model):
                self.lgb = lgb_model
                self.xgb = xgb_model
            def predict(self, x, **kwargs):
                return np.column_stack((self.lgb.predict(x, **kwargs), self.xgb.predict(xgb.DMatrix(x))))

        models = {}
        for arm in ARMS:
            models[arm] = {}
            for head in ('fill','profit'):
                l_model = lgb.Booster(model_str=texts[arm][head])
                if head+'_xgb' in bytes_cache[arm]:
                    x_model = xgb.Booster()
                    x_model.load_model(bytearray(bytes_cache[arm][head+'_xgb']))
                    models[arm][head] = EnsemblePredictor(l_model, x_model)
                else:
                    models[arm][head] = l_model
                    
        for heads in models.values():
            if any(getattr(model, 'lgb', model).num_feature() != len(ECONOMIC_FEATURE_ORDER) for model in heads.values()):
                raise ValueError('Invalid frozen feature count')
        self._cache = (fingerprint, models)
        return models

    def start(self, run_id):
        if self.namespace != "forward":
            raise ValueError("Use start_pair for an incumbent challenge")
        if not self.config.enabled:
            raise ValueError('Forward trials disabled')
        now = _now()
        if self._trial(active=True):
            raise ValueError('A trial is already active; complete or stop it first')
        with self.store._connect() as conn:
            if conn.execute(f'SELECT 1 FROM {self.namespace}_trials WHERE run_id=? AND strategy=? AND policy=? AND target=?',
                            (run_id,*self.scope)).fetchone():
                raise ValueError('This model pair already has a trial; do not restart its evidence window')
            row = conn.execute("""SELECT report_json FROM learning_efficacy_runs
                WHERE run_id=? AND strategy_version=? AND policy_version=? AND target_version=?""",
                (run_id,*self.scope)).fetchone() if conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='learning_efficacy_runs'").fetchone() else None
        if not row:
            raise ValueError('No matched Alpha.17 run in the current scope')
        report = json.loads(row[0])
        if (not _sealed(report) or report.get('version') != EFFICACY_VERSION
                or report.get('status') not in ('improved','inconclusive','regressed')
                or set(report.get('artifacts',{})) != set(ARMS) or report['generated_at_ms'] > now):
            raise ValueError('Completed candidate/control artifacts required')
        trial_id = uuid.uuid4().hex
        folder = Path(self.learning.candidate_dir).resolve().parent/f'{self.namespace}_trials'/trial_id
        folder.mkdir(parents=True, exist_ok=False)
        try:
            arms = {}
            for arm in ARMS:
                artifacts = report['artifacts'][arm]
                meta = EconomicSetupPredictor.load_pair_metadata(artifacts['fill']['path'],artifacts['profit']['path'])
                role = 'economic_setup_shadow_two_stage' if arm == 'candidate' else 'economic_setup_ablation_control'
                expected_run = run_id if arm == 'candidate' else run_id+'-control'
                if (not meta or meta.get('run_id') != expected_run or meta.get('model_role') != role
                        or meta.get('strategy_version') != self.scope[0] or meta.get('plan_policy_version') != self.scope[1]
                        or meta.get('target_version') != self.scope[2] or meta.get('learning_efficacy') != report
                        or meta.get('feature_order') != list(ECONOMIC_FEATURE_ORDER) or meta.get('feature_schema_hash') != FEATURE_HASH
                        or not 0 < meta.get('trained_at_ms',0) <= now
                        or (arm == 'control' and meta.get('control_for_run_id') != run_id)):
                    raise ValueError('Incompatible candidate/control metadata')
                models = {}
                for head in artifacts:
                    if head not in ('fill', 'profit', 'fill_xgb', 'profit_xgb'):
                        continue
                    raw = _model_bytes(artifacts[head]['path'])
                    if hashlib.sha256(raw).hexdigest() != artifacts[head]['sha256']:
                        raise ValueError('Source model fingerprint mismatch')
                    ext = '.xgb' if head.endswith('_xgb') else '.txt'
                    path = folder/(arm+'_'+head+ext)
                    path.write_bytes(raw)
                    models[head] = {'path':str(path),'sha256':artifacts[head]['sha256']}
                arms[arm] = {'metadata':meta,'models':models}
            started = _now()
            bundle = seal_report({'version':TRIAL_VERSION,'trial_id':trial_id,'run_id':run_id,
                'strategy':self.scope[0],'policy':self.scope[1],'target':self.scope[2],
                'started_at_ms':started,'ends_at_ms':started+self.config.enrollment_days*86_400_000,
                'config':asdict(self.config),'efficacy':asdict(self.efficacy),
                'economic':{k:getattr(self.economic,k) for k in ('min_fill_probability','min_profit_probability',
                    'min_expected_net_r','min_paper_holdout_samples','min_paper_holdout_filled','min_paper_holdout_days')},
                'source_report_fingerprint':report['report_fingerprint'],'arms':arms})
            bundle = seal_report({**bundle,'engine':_engine(),'regime_guard':asdict(CalibrationGuard())})
            self._models(bundle)
            with self.store._connect() as conn:
                conn.execute('BEGIN IMMEDIATE')
                # Start only after validation/lock waiting; signals during setup
                # cannot become retroactive trial evidence.
                started = _now()
                bundle = seal_report({**bundle,'started_at_ms':started,
                    'ends_at_ms':started+self.config.enrollment_days*86_400_000})
                conn.execute(f'INSERT INTO {self.namespace}_trials VALUES (?,?,?,?,?,?,?,?)',
                    (trial_id,run_id,*self.scope,started,bundle['ends_at_ms'],encode(bundle)))
                conn.execute(f"INSERT INTO {self.namespace}_trial_state VALUES (?,?,?,?,'active','fixed_window_started')",(trial_id,*self.scope))
        except Exception as exc:
            shutil.rmtree(folder)
            if isinstance(exc, sqlite3.IntegrityError):
                raise ValueError('Trial already active or model pair already registered') from exc
            raise
        return trial_status(self.store,*self.scope,namespace=self.namespace)

    def start_pair(self, candidate, incumbent, *, resume_existing=False):
        """Reuse the same prospective evaluator with a frozen active incumbent.

        Separate namespaces preserve Alpha.18 ablation evidence and keep the
        post-promotion monitor on its own future enrollment window.
        """
        from learning.model_bundles import validate_bundle
        if self.namespace not in ('challenger','monitor') or not self.config.enabled:
            raise ValueError('Incumbent trial not enabled')
        existing = self._trial()
        if resume_existing and existing and existing['run_id'] == candidate['run_id'] and existing['state'] != 'stopped':
            previous = json.loads(existing['bundle_json'])
            if (previous.get('candidate_content_fingerprint') == candidate['content_fingerprint']
                    and previous.get('incumbent_content_fingerprint') == incumbent['content_fingerprint']):
                self._models(previous)
                # Recover a registry-commit interruption without resetting the
                # clock or excluding opportunities missed during the outage.
                return trial_status(self.store,*self.scope,namespace=self.namespace)
        if self._trial(active=True):
            raise ValueError('An incumbent trial is already active')
        now, arms = _now(), {}
        for arm, source in (('candidate',candidate),('control',incumbent)):
            validate_bundle(source)
            meta = source['metadata']
            if (meta.get('strategy_version') != self.scope[0] or meta.get('plan_policy_version') != self.scope[1]
                    or meta.get('target_version') != self.scope[2] or meta.get('feature_schema_hash') != FEATURE_HASH
                    or not 0 < meta.get('trained_at_ms',0) <= now):
                raise ValueError('Incumbent/candidate scope or timestamp mismatch')
            arms[arm] = {'metadata':meta, 'models':{key:source['files'][key] for key in source['files']}}
        run_id = candidate['run_id']
        if run_id == incumbent['run_id']:
            raise ValueError('Candidate must differ from the active incumbent')
        trial_id = uuid.uuid4().hex
        bundle = seal_report({'version':TRIAL_VERSION,'purpose':self.namespace,'trial_id':trial_id,'run_id':run_id,
            'strategy':self.scope[0],'policy':self.scope[1],'target':self.scope[2],
            'started_at_ms':now,'ends_at_ms':now+self.config.enrollment_days*86_400_000,
            'config':asdict(self.config),'efficacy':asdict(self.efficacy),'engine':_engine(),
            'regime_guard':asdict(CalibrationGuard()),
            'economic':{k:getattr(self.economic,k) for k in ('min_fill_probability','min_profit_probability',
                'min_expected_net_r','min_paper_holdout_samples','min_paper_holdout_filled','min_paper_holdout_days')},
            'arms':arms,'candidate_fingerprint':candidate['report_fingerprint'],
            'candidate_content_fingerprint':candidate['content_fingerprint'],
            'incumbent_content_fingerprint':incumbent['content_fingerprint'],
            'incumbent_fingerprint':incumbent['report_fingerprint']})
        self._models(bundle)
        try:
            with self.store._connect() as conn:
                conn.execute('BEGIN IMMEDIATE')
                started = _now()
                bundle = seal_report({**bundle,'started_at_ms':started,
                    'ends_at_ms':started+self.config.enrollment_days*86_400_000})
                conn.execute(f'INSERT INTO {self.namespace}_trials VALUES (?,?,?,?,?,?,?,?)',
                    (trial_id,run_id,*self.scope,started,bundle['ends_at_ms'],encode(bundle)))
                conn.execute(f"INSERT INTO {self.namespace}_trial_state VALUES (?,?,?,?,'active','incumbent_pair_started')",
                    (trial_id,*self.scope))
        except sqlite3.IntegrityError as exc:
            raise ValueError('Candidate already enrolled; do not restart its evidence window') from exc
        return trial_status(self.store,*self.scope,namespace=self.namespace)

    def stop(self, reason):
        if not str(reason).strip():
            raise ValueError('Stop reason required')
        with self.store._connect() as conn:
            conn.execute(f"""UPDATE {self.namespace}_trial_state SET state='stopped',reason=?
                WHERE strategy=? AND policy=? AND target=? AND state='active'""",(reason,*self.scope))
        return trial_status(self.store,*self.scope,namespace=self.namespace)

    def capture(self, registration):
        trial = self._trial(active=True) if self.config.enabled else None
        if trial is None or _now() >= trial['ends_at_ms']:
            return {'captured':0,'status':'inactive'}
        bundle = json.loads(trial['bundle_json'])
        ids = sorted({str(r['paper_trade_id']) for r in registration.get('new_setups',[])})
        cap = min(self.config.max_capture_per_cycle,bundle['config']['max_capture_per_cycle'])
        ids, overflow = ids[:cap], max(0,len(ids)-cap)
        if not ids:
            return {'captured':0}
        # Read immutable feedback snapshots only. Missing captures remain in the
        # all-accepted-paper denominator at evaluation; never reconstruct them.
        with self.store._connect() as conn:
            rows = conn.execute("SELECT * FROM feedback_predictions WHERE paper_trade_id IN ("
                + ','.join('?' for _ in ids) + ") AND source='paper_forward' AND strategy_version=? AND policy_version=?",
                (*ids,*self.scope[:2])).fetchall()
        valid, features = [], []
        for raw in rows:
            row = dict(raw)
            snapshot = json.loads(row['snapshot_json'])
            signal = row['signal_time_ms']
            if (not trial['started_at_ms'] <= signal < trial['ends_at_ms']
                    or snapshot.get('feature_snapshot_schema_hash') != FEATURE_HASH
                    or snapshot.get('learning_target_version') != self.scope[2]):
                continue
            try:
                vector = [float(snapshot['features'][f]) for f in ECONOMIC_FEATURE_ORDER]
                if not np.isfinite(vector).all():
                    continue
                interval = timeframe_to_milliseconds(snapshot['plan']['timeframe'])
                if not signal <= row['recorded_at_ms'] <= _now() < signal+interval:
                    continue
            except (KeyError,ValueError,TypeError):
                continue
            valid.append((row,interval))
            features.append(vector)
        if not valid:
            return {'captured':0,'overflow':overflow}
        models = self._models(bundle)
        frame = pd.DataFrame(features,columns=ECONOMIC_FEATURE_ORDER)
        forecasts = {}
        for arm in ARMS:
            meta = bundle['arms'][arm]['metadata']
            # A small batch and one thread keep this off the expensive training path.
            from learning.trainer import AdaptiveTrainer
            
            def _get_coef(head_meta):
                c = head_meta.get('coef', 1)
                return c if isinstance(c, list) else float(c)

            values = {}
            for head in ('fill', 'profit'):
                head_meta = meta['calibration'][head]
                model_pred = models[arm][head].predict(frame.to_numpy(), num_threads=1) if not hasattr(models[arm][head], "xgb") else models[arm][head].predict(frame.to_numpy())
                values[head] = AdaptiveTrainer._apply_calibration(model_pred,
                    _get_coef(head_meta), float(head_meta.get('intercept', 0)))
            values['expected_r'] = predictions(meta,frame[PAYOFF_FEATURES].to_numpy(),values['fill'],values['profit'])['expected_r']
            if any(not np.isfinite(v).all() for v in values.values()):
                raise ValueError('Invalid forward forecast')
            forecasts[arm] = values
        captured = 0
        with self.store._connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            if conn.execute(f'SELECT state FROM {self.namespace}_trial_state WHERE trial_id=?',(trial['trial_id'],)).fetchone()[0] != 'active':
                return {'captured':0,'status':'stopped'}
            count = conn.execute(f'SELECT COUNT(*) FROM {self.namespace}_trial_predictions WHERE trial_id=?',(trial['trial_id'],)).fetchone()[0]
            for i,(row,interval) in enumerate(valid):
                now = _now()
                trade = conn.execute('SELECT * FROM paper_trades WHERE paper_trade_id=?',(row['paper_trade_id'],)).fetchone()
                if (count >= bundle['config']['max_samples'] or trade is None
                        or trade['strategy_version'] != self.scope[0] or trade['policy_version'] != self.scope[1]
                        or trade['signal_time_ms'] != row['signal_time_ms'] or trade['symbol'] != row['symbol']
                        or trade['side'] != row['side'] or trade['exchange'] != row['exchange']
                        or not trial['started_at_ms'] <= trade['created_at_ms'] <= now < trial['ends_at_ms']
                        or trade['fill_time_ms'] is not None or trade['exit_time_ms'] is not None
                        or conn.execute('SELECT 1 FROM feedback_labels WHERE prediction_id=? LIMIT 1',(row['prediction_id'],)).fetchone()
                        or not row['recorded_at_ms'] <= now < min(row['signal_time_ms']+interval,trial['ends_at_ms'])):
                    continue
                pair = seal_report({'trial_id':trial['trial_id'],'paper_trade_id':row['paper_trade_id'],
                    'prediction_id':row['prediction_id'],'captured_at_ms':now,
                    'snapshot_fingerprint':hashlib.sha256(row['snapshot_json'].encode()).hexdigest(),
                    'bundle_fingerprint':bundle['report_fingerprint'],
                    'predictions':{arm:{k:float(v[i]) for k,v in values.items()} for arm,values in forecasts.items()}})
                inserted = conn.execute(f'INSERT OR IGNORE INTO {self.namespace}_trial_predictions VALUES (?,?,?,?,?)',
                    (trial['trial_id'],row['paper_trade_id'],row['prediction_id'],now,encode(pair))).rowcount
                captured += inserted
                count += inserted
        return {'captured':captured,'overflow':overflow,'advisory_only':True}

    def evaluate(self, *, min_interval_ms=0):
        trial = self._trial()
        if trial is None:
            return {'status':'not_started'}
        bundle = json.loads(trial['bundle_json'])
        if not _sealed(bundle):
            return {'status':'invalid_bundle'}
        previous = self.store.get_metadata(f'{self.namespace}_trial_report:'+trial['trial_id'])
        if previous and (trial['state'] == 'complete' or min_interval_ms > 0):
            try:
                report = json.loads(previous)
            except (TypeError,ValueError):
                return {'status':'invalid_report'}
            if not _report_matches(report,trial,bundle):
                return {'status':'invalid_report'}
            if trial['state'] == 'complete' or 0 <= _now()-report.get('generated_at_ms',0) < min_interval_ms:
                return report
        now = _now()
        # A read transaction gives one coherent snapshot of plans, predictions,
        # progress and labels while the scanner continues writing.
        with self.store._connect() as conn:
            conn.execute('BEGIN')
            rows = conn.execute(f"""SELECT t.*,p.prediction_id,p.captured_at_ms,p.pair_json,
                f.snapshot_json,f.recorded_at_ms AS forecast_recorded_ms,f.horizon_end_ms,
                f.source,f.strategy_version AS forecast_strategy,f.policy_version AS forecast_policy,
                f.paper_trade_id AS forecast_trade_id,s.status AS feedback_status
                FROM paper_trades t LEFT JOIN {self.namespace}_trial_predictions p
                    ON p.paper_trade_id=t.paper_trade_id AND p.trial_id=?
                LEFT JOIN feedback_predictions f ON f.prediction_id=p.prediction_id
                LEFT JOIN feedback_progress s ON s.prediction_id=p.prediction_id
                WHERE t.strategy_version=? AND t.policy_version=? AND t.signal_time_ms>=? AND t.signal_time_ms<?
                  AND t.created_at_ms>=? AND t.created_at_ms<? AND t.created_at_ms<=?
                ORDER BY t.signal_time_ms,t.paper_trade_id LIMIT ?""",
                (trial['trial_id'],*self.scope[:2],trial['started_at_ms'],trial['ends_at_ms'],
                 trial['started_at_ms'],trial['ends_at_ms'],now,bundle['config']['max_samples']+1)).fetchall()
            labels = {}
            for row in rows:
                if row['prediction_id']:
                    labels[row['prediction_id']] = [dict(r) for r in conn.execute(
                        'SELECT * FROM feedback_labels WHERE prediction_id=? ORDER BY target',(row['prediction_id'],))]
        cohort, paired = [], {arm:{key:[] for key in ('fill','profit','expected_r')} for arm in ARMS}
        counts = {'eligible':len(rows),'paired':0,'mature':0,'scored':0,'missing_forecasts':0,'pending_labels':0,'invalid':0}
        for row in rows:
            horizon = row['signal_time_ms']+row['tracking_horizon_bars']*timeframe_to_milliseconds(row['timeframe'])
            if horizon <= now:
                counts['mature'] += 1
            if not row['pair_json']:
                counts['missing_forecasts'] += 1
                continue
            pair = json.loads(row['pair_json'])
            snapshot = json.loads(row['snapshot_json'] or '{}')
            valid = (_sealed(pair) and pair['bundle_fingerprint'] == bundle['report_fingerprint']
                and pair['trial_id'] == trial['trial_id'] and pair['paper_trade_id'] == row['paper_trade_id']
                and pair['prediction_id'] == row['prediction_id'] and pair['captured_at_ms'] == row['captured_at_ms']
                and pair['snapshot_fingerprint'] == hashlib.sha256((row['snapshot_json'] or '').encode()).hexdigest()
                and row['source'] == 'paper_forward' and row['forecast_trade_id'] == row['paper_trade_id']
                and row['forecast_strategy'] == self.scope[0] and row['forecast_policy'] == self.scope[1]
                and snapshot.get('learning_target_version') == self.scope[2]
                and row['horizon_end_ms'] == horizon
                and row['signal_time_ms'] <= row['forecast_recorded_ms'] <= row['captured_at_ms']
                    < min(row['signal_time_ms']+timeframe_to_milliseconds(row['timeframe']),trial['ends_at_ms']))
            if not valid:
                counts['invalid'] += 1
                continue
            counts['paired'] += 1
            if horizon > now or row['feedback_status'] != 'complete':
                counts['invalid' if row['feedback_status'] == 'quarantined' else 'pending_labels'] += 1
                continue
            observed = labels[row['prediction_id']]
            values = {r['target']:r['value'] for r in observed}
            filled = values.get('fill')
            profit, utility = values.get('profit'),values.get('utility')
            valid = (filled in (0,1) and utility is not None and np.isfinite(utility)
                and set(values) == ({'fill','profit','utility'} if filled == 1 else {'fill','utility'})
                and ((filled == 1 and profit in (0,1) and profit == float(utility > 0))
                     or (filled == 0 and profit is None and utility == 0))
                and all(r['provenance'] == 'paper_tracker_observation'
                    and row['captured_at_ms'] <= r['available_at_ms'] <= min(horizon,r['recorded_at_ms'])
                    and r['recorded_at_ms'] <= now for r in observed))
            if not valid:
                counts['invalid'] += 1
                continue
            cohort.append({'event_time_ms':row['signal_time_ms'],'fill_label':filled,
                'regime':snapshot.get('regime','UNKNOWN'),
                'profit_label':profit if filled else np.nan,'realized_utility_r':utility})
            for arm in ARMS:
                for key in paired[arm]:
                    paired[arm][key].append(pair['predictions'][arm][key])
            counts['scored'] += 1
        frame = pd.DataFrame(cohort)
        info = {'status':'ok','samples':len(frame),'filled_samples':int(frame['fill_label'].sum()) if len(frame) else 0,
            'signal_times':int(frame['event_time_ms'].nunique()) if len(frame) else 0,
            'span_days':float((frame['event_time_ms'].max()-frame['event_time_ms'].min())/86_400_000) if len(frame) else 0}
        report = {'version':TRIAL_VERSION,'trial_id':trial['trial_id'],'run_id':trial['run_id'],
            'generated_at_ms':now,'bundle_fingerprint':bundle['report_fingerprint'],'counts':counts,'evidence':info,
            'status':'collecting','advisory_only':True,'auto_applied':False,'review_ready':False,
            'prospective_evidence':True,'source':'paper_tracker_observation','purpose':self.namespace,
            'enrollment_ends_at_ms':trial['ends_at_ms'],'coverage':counts['scored']/len(rows) if rows else 0,
            'cohort_truncated':len(rows) > bundle['config']['max_samples'],
            'evidence_fingerprint':hashlib.sha256(encode([
                {'trade_id':r['paper_trade_id'],'pair':r['pair_json'],
                 'labels':json.dumps(labels.get(r['prediction_id'],[]),sort_keys=True)} for r in rows]).encode()).hexdigest()}
        economic, efficacy = SimpleNamespace(**bundle['economic']),LearningEfficacyConfig(**bundle['efficacy'])
        if trial['state'] == 'stopped':
            report['status'] = 'stopped'
        elif counts['eligible'] > bundle['config']['max_samples']:
            report['status'] = 'budget_exceeded'
        elif counts['invalid']:
            report['status'] = 'invalid_evidence'
        elif now < trial['ends_at_ms']:
            pass
        elif counts['mature'] != counts['eligible']:
            report['status'] = 'awaiting_horizons'
        elif counts['missing_forecasts']:
            report['status'] = 'incomplete_capture'
        elif counts['scored'] != counts['eligible']:
            report['status'] = 'awaiting_labels'
        elif not evidence_ready(frame,info,economic,efficacy):
            report['status'] = 'insufficient_evidence'
        else:
            comparison = compare_predictions(frame,paired['candidate'],paired['control'],economic,efficacy)
            report.update({k:v for k,v in comparison.items() if k != 'gate_passed'})
            guard = calibration_guard(frame,paired,config=CalibrationGuard(**bundle['regime_guard']))
            report['regime_calibration'] = guard
            report['review_ready'] = bool(comparison['gate_passed'] and guard['passed'])
            if comparison['gate_passed'] and not guard['passed']:
                report['status'] = 'calibration_blocked'
            if self.namespace == 'monitor':
                reverse = compare_predictions(frame,paired['control'],paired['candidate'],economic,efficacy)
                report['rollback_ready'] = reverse['gate_passed']
        report = seal_report(report)
        with self.store._connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            state = conn.execute(f'SELECT state FROM {self.namespace}_trial_state WHERE trial_id=?',(trial['trial_id'],)).fetchone()[0]
            if state != trial['state']:
                return {'status':'state_changed_retry'}
            conn.execute(f'INSERT OR IGNORE INTO {self.namespace}_trial_reports VALUES (?,?,?,?)',
                (report['report_fingerprint'],trial['trial_id'],now,encode(report)))
            conn.execute('INSERT OR REPLACE INTO learning_metadata(key,value,updated_at_ms) VALUES (?,?,?)',
                (f'{self.namespace}_trial_report:'+trial['trial_id'],encode(report),now))
            if report['status'] in ('improved','regressed','inconclusive','insufficient_evidence','incomplete_capture','budget_exceeded','invalid_evidence','calibration_blocked'):
                conn.execute(f"UPDATE {self.namespace}_trial_state SET state='complete',reason=? WHERE trial_id=?",(report['status'],trial['trial_id']))
        return report
