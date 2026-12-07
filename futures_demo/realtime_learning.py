"""Conditional realtime-only candidate job. Called by Dot; creates no scheduler.

Historical OHLCV never enters this ledger. A quote is not a training row.
Incomplete price/funding paths and nonterminal setups remain in the denominator.
"""
from __future__ import annotations
from collections import Counter
from dataclasses import replace
from hashlib import sha256
import json
import importlib.util
from pathlib import Path
import time

from futures_demo import binance_preview as bp, execution_study as es
from futures_demo.forward_session import STREAM, covered_path, atomic_json, session_lease
from futures_demo.scanner_recorder import CONTRACT_HASH, STRATEGY
from learning.feature_schema import MODEL_FEATURE_ORDER, finite_feature, schema_metadata

FORMAT='demo-realtime-candidate-v1'
KEY='demo_realtime_candidate'


def digest(value):
    return sha256(json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()


def read_session(directory):
    """Only a finalized, hash-verified forward tape, never a historical import."""
    root=Path(directory)
    cp=json.loads((root/'forward_checkpoint.json').read_text())
    if cp.get('format')!='bounded-forward-checkpoint-v1' or cp.get('final') is not True or cp.get('contract_hash')!=CONTRACT_HASH:
        raise bp.Reject('Stop/checkpoint the foreground session before the daily learning job')
    segment=cp['segment']
    if Path(segment).name!=segment or (root/segment).is_symlink():raise bp.Reject('Invalid segment')
    registration=json.loads((root/segment).read_text())
    if (registration.get('format')!='bounded-forward-demo-v1' or registration.get('source')!=STREAM
            or registration.get('contract_hash')!=CONTRACT_HASH or registration.get('ended_ms') is None
            or registration.get('threshold_registered_before_observation')!='1.0'
            or registration.get('unused_for_threshold_selection') is not True
            or registration.get('partition')!='new_forward_observation'):
        raise bp.Reject('Only registered realtime Demo sessions are eligible')
    if (root/'arrival.jsonl').is_symlink():raise bp.Reject('No tape symlinks')
    raw=(root/'arrival.jsonl').read_bytes()
    receipt=json.loads((root/'receipt.json').read_text())
    if len(raw)>64*1024*1024 or len(raw)!=cp['arrival_bytes'] or sha256(raw).hexdigest()!=cp['arrival_sha256'] or receipt['input_sha256']!=cp['arrival_sha256']:
        raise bp.Reject('Tape/checkpoint/receipt mismatch')
    events=[json.loads(line) for line in raw.splitlines()]
    if events[0].get('contract_hash')!=CONTRACT_HASH:raise bp.Reject('Dataset contract mismatch')
    # The legacy replay/importer cannot preserve a new mixed-origin feature
    # cohort or full quote-lifecycle funding provenance. Never silently merge
    # this profile into the older Demo ledger, even when a tape is finalized.
    if (events[0].get('statistics_origin',bp.HOST)!=bp.HOST
            or registration.get('statistics_origin',bp.HOST)!=bp.HOST):
        raise bp.Reject('Public-statistics cohort requires a provenance-aware quote-lifecycle importer; do not mix sources')
    replay=es.replay(events)
    quotes=[e for e in events if e['type']=='quote']
    gaps=[dict(symbol=e.get('symbol','ALL'),start_ms=e.get('start_ms',e.get('expected_ms',e['received_ms'])),
               end_ms=e.get('end_ms',e.get('actual_ms',e['received_ms']))) for e in events if e['type']=='capture_gap']
    records=[]
    for row in replay['setups']:
        setup=row['setup'];status=row['status'];stamp=setup['received_ms']
        frozen={k:setup.get(k) for k in ['id','symbol','created_ms','received_ms','plan','features','feature_contract','features_available_ms','features_as_of_ms','sample_source','research_only']}
        reason=[]
        features=setup.get('features') or {}
        if setup.get('feature_contract')!=schema_metadata():reason.append('feature_schema')
        if (setup.get('sample_source')!='forward_demo_scanner' or setup.get('research_only') is not False
                or setup.get('features_available_ms')!=stamp or not 0<setup.get('features_as_of_ms',0)<=stamp
                or not any(finite_feature(features.get(k)) is not None for k in MODEL_FEATURE_ORDER)):
            reason.append('missing_point_in_time_features')
        if status in {'busy','execution_rejected','no_visible_liquidity'} and cp['last_received_ms']>setup.get('expires_ms',cp['last_received_ms']):
            status=status+'_expired'
        terminal=status in {'closed','no_quote_expired','no_confirmation_expired','busy_expired','execution_rejected_expired','no_visible_liquidity_expired'}
        end=(row['exits'][-1]['received_ms'] if status=='closed' else setup.get('expires_ms')) if terminal else None
        if not terminal:reason.append('not_eligible_terminal')
        if terminal and not covered_path(setup['symbol'],stamp,end,quotes,gaps):reason.append('incomplete_quote_path')
        if status=='closed' and events[0].get('funding_complete') is not True:reason.append('funding_not_reconciled')
        if end is not None and end>cp['last_received_ms']:reason.append('terminal_not_observed')
        records.append(dict(id=row['id'],snapshot=frozen,snapshot_hash=digest(frozen),source='forward_demo_scanner',
            event_time_ms=stamp,outcome_time_ms=end,status=status,filled=bool(row.get('qty',0)>0),
            net_usdt=str(row['net']) if terminal else None,eligible=terminal and not reason,reasons=reason,
            tape_sha256=cp['arrival_sha256'],directory=str(root.resolve())))
    return records,dict(directory=str(root),quotes=len(quotes),setups=len(records),input_sha256=cp['arrival_sha256'])


def ingest(store,records):
    with store._connect() as conn:
        conn.execute('CREATE TABLE IF NOT EXISTS demo_realtime_samples (id TEXT PRIMARY KEY, snapshot_hash TEXT NOT NULL, payload TEXT NOT NULL)')
        for row in records:
            old=conn.execute('SELECT snapshot_hash,payload FROM demo_realtime_samples WHERE id=?',(row['id'],)).fetchone()
            if old and old['snapshot_hash']!=row['snapshot_hash']:raise bp.Reject('Conflicting setup fingerprint')
            if old and json.loads(old['payload'])['eligible']:
                prior=json.loads(old['payload'])
                if any(prior[k]!=row[k] for k in ['status','net_usdt','outcome_time_ms','eligible']):
                    raise bp.Reject('Conflicting terminal label')
                continue
            conn.execute('INSERT OR REPLACE INTO demo_realtime_samples VALUES (?,?,?)',
                         (row['id'],row['snapshot_hash'],json.dumps(row,allow_nan=False)))


def load_records(store):
    with store._connect() as conn:
        return [json.loads(r[0]) for r in conn.execute('SELECT payload FROM demo_realtime_samples')]


def frame_for(rows):
    import pandas as pd
    return pd.DataFrame([dict(sample_id=r['id'],event_time_ms=r['event_time_ms'],outcome_time_ms=r['outcome_time_ms'],
        label_available_at_ms=r.get('label_available_at_ms',r['outcome_time_ms']),label=int(float(r['net_usdt'])>0),sample_weight=1.,
        net_usdt=float(r['net_usdt']),filled=r['filled'],
        **{k:float('nan') if finite_feature(r['snapshot']['features'].get(k)) is None else float(r['snapshot']['features'][k]) for k in MODEL_FEATURE_ORDER}) for r in rows])


def readiness(rows,previous,config,now_ms):
    from learning.trainer import AdaptiveTrainer
    eligible=sorted([r for r in rows if r['eligible'] and r['outcome_time_ms']<=now_ms and r.get('label_available_at_ms',r['outcome_time_ms'])<=now_ms],key=lambda r:(r['event_time_ms'],r['id']))
    fingerprints={r['id']:digest(dict(**{k:r[k] for k in ['snapshot_hash','status','net_usdt','outcome_time_ms']},label_available_at_ms=r.get('label_available_at_ms',r['outcome_time_ms']))) for r in eligible}
    new=[k for k,v in fingerprints.items() if previous.get('trained_labels',{}).get(k)!=v]
    fingerprint=digest(dict(format=FORMAT,rows=fingerprints,gates=dict(minimum=config.min_training_samples,
        new=config.min_new_labels,days=config.min_training_days,purge_bars=config.label_horizon_bars,
        label_timeframe=config.label_timeframe,cooldown=config.retrain_interval_hours),contract=CONTRACT_HASH))
    span=(eligible[-1]['event_time_ms']-eligible[0]['event_time_ms'])/86400000 if len(eligible)>1 else 0
    reasons=[]
    if len(eligible)<config.min_training_samples:reasons.append('minimum_samples')
    if len(new)<config.min_new_labels:reasons.append('minimum_new_labels')
    if span<config.min_training_days:reasons.append('minimum_days')
    if now_ms-previous.get('attempted_at_ms',0)<config.retrain_interval_hours*3600000:reasons.append('cooldown')
    if previous.get('attempted_fingerprint')==fingerprint:reasons.append('duplicate_fingerprint')
    parts=None;split_error=None
    if not reasons:
        frame=frame_for(eligible)
        if frame['label'].nunique()<2:reasons.append('single_class')
        try:
            parts=AdaptiveTrainer(None,config)._chronological_split(frame)
            train,validation,test=parts
            if train['label'].nunique()<2:reasons.append('single_class_train')
            test_start=int(test.event_time_ms.min());test_end=int(test.event_time_ms.max())
            if test_start<=previous.get('test_end_ms',0):reasons.append('test_window_already_used')
            # Preserve every setup in this frozen window, including unfilled/pending.
            cohort=[r for r in rows if test_start<=r['event_time_ms']<=test_end]
            if len(cohort)!=len(test) or any(not r['eligible'] for r in cohort):reasons.append('test_cohort_incomplete')
        except ValueError as error:
            reasons.append('purged_split');split_error=str(error)
    return dict(format=FORMAT,ready=not reasons,blockers=reasons,split_error=split_error,
        sample_counts=dict(total_setups=len(rows),eligible_terminal=len(eligible),new_eligible=len(new),
            filled_terminal=sum(r['filled'] for r in eligible),unfilled_terminal=sum(not r['filled'] for r in eligible),
            pending_or_ineligible=len(rows)-len(eligible),statuses=dict(Counter(r['status'] for r in rows)),
            ineligible_reasons=dict(Counter(reason for r in rows for reason in r['reasons'])),by_source=dict(Counter(r['source'] for r in rows))),
        minimum_samples=config.min_training_samples,missing_samples=max(0,config.min_training_samples-len(eligible)),
        minimum_new_labels=config.min_new_labels,minimum_days=config.min_training_days,span_days=span,
        fingerprint=fingerprint,label_fingerprints=fingerprints,
        split=None if parts is None else dict(zip(['train','validation','test'],map(len,parts))),
        promoted=False,accepted_for_paper=False),parts


def train_candidate(store,parts,config,directory,fingerprint):
    """Reuse native ensemble/calibration; immutable, candidate-only artifacts."""
    import numpy as np
    from learning.trainer import AdaptiveTrainer
    train,validation,test=parts
    lgb,xgb,LogisticRegression,*_=AdaptiveTrainer._imports()
    def matrix(frame):return frame[MODEL_FEATURE_ORDER].to_numpy(dtype=float)
    booster=AdaptiveTrainer._fit_ensemble(lgb,xgb,matrix(train),train.label.to_numpy(dtype=int),train.sample_weight.to_numpy(dtype=float))
    coef,intercept=AdaptiveTrainer._fit_calibration(LogisticRegression,booster.predict(matrix(validation),as_2d=True),validation.label.to_numpy(dtype=int),validation.sample_weight.to_numpy(dtype=float))
    probability=AdaptiveTrainer._apply_calibration(booster.predict(matrix(test),as_2d=True),coef,intercept)
    # Threshold fixed by the current meta policy, never chosen on this test window.
    from config import TRADE_LIFECYCLE
    threshold=TRADE_LIFECYCLE.meta_probability_threshold
    selected=np.asarray(probability)>=threshold
    def metrics(values):
        equity=peak=100.;dd=0.
        for value in values:
            equity+=float(value);peak=max(peak,equity);dd=max(dd,(peak-equity)/peak*100)
        return dict(net_usdt=equity-100,net_per_setup=(equity-100)/len(test),realized_drawdown_pct=dd)
    baseline=metrics(test.net_usdt);candidate=metrics(np.where(selected,test.net_usdt,0.))
    run_id='demo_rt_'+fingerprint[:24]
    path=Path(directory)/f'{run_id}.txt';path.parent.mkdir(parents=True,exist_ok=True)
    booster.save_model(str(path))
    result=dict(status='trained_candidate_only',run_id=run_id,promoted=False,accepted_for_paper=False,
        baseline=baseline,candidate=candidate,threshold=threshold,denominator=len(test),
        filled_baseline=int(test.filled.sum()),filled_candidate=int((test.filled & selected).sum()),
        # Independent quote-path replay for the candidate can free occupied slots.
        # Fixed-baseline outcomes cannot prove that path; never auto-accept.
        paired_outcome_screen_passed=candidate['net_per_setup']>baseline['net_per_setup'] and candidate['realized_drawdown_pct']<=baseline['realized_drawdown_pct'],
        acceptance_blocker='candidate_quote_lifecycle_replay_and_mtm_drawdown_required',
        fingerprint=fingerprint,feature_order=MODEL_FEATURE_ORDER,calibration=dict(coef=coef,intercept=intercept),
        test_start_ms=int(test.event_time_ms.min()),test_end_ms=int(test.event_time_ms.max()))
    atomic_json(Path(str(path)+'.meta.json'),result)
    store.save_model_run(run_id=run_id,strategy_version='demo_realtime:'+STRATEGY,sample_count=sum(map(len,parts)),
        feature_order=MODEL_FEATURE_ORDER,metrics=result,model_path=str(path),promoted=False,
        decision_reason='candidate_only_requires_independent_quote_replay',train_end_ms=int(train.event_time_ms.max()),
        test_start_ms=result['test_start_ms'],test_end_ms=result['test_end_ms'])
    return result


def missing_dependencies():
    return [name for name in ['lightgbm','xgboost','sklearn'] if importlib.util.find_spec(name) is None]


def daily_check(state_directory,sessions,*,allow_train=False,now_ms=None,config=None):
    from config import LEARNING
    from learning.store import LearningStore
    config=config or LEARNING
    # The realtime job cannot use CLI/env overrides to lower this study's gates.
    config=replace(config,min_training_samples=max(500,config.min_training_samples),
                   min_training_days=max(30,config.min_training_days),
                   min_new_labels=max(100,config.min_new_labels),
                   retrain_interval_hours=max(24,config.retrain_interval_hours))
    state=Path(state_directory).resolve()
    # Only an explicit isolated state dir. Never open the application's DB.
    database=state/'realtime.db'
    if database.is_symlink() or (state/'candidates').is_symlink():raise bp.Reject('Demo state/model paths cannot be symlinks')
    if database.resolve()==Path(config.database_path).resolve() or state==Path(config.database_path).resolve().parent or state==Path(config.database_path).resolve():
        raise bp.Reject('Use a dedicated Demo realtime state directory')
    now_ms=now_ms or time.time_ns()//1000000
    with session_lease(scope='learning:'+str(state)):
        state.mkdir(parents=True,exist_ok=True)
        store=LearningStore(str(state/'realtime.db'))
        cohort=json.loads(store.get_metadata('demo_quote_label_cohort') or 'null')
        if cohort and sessions:raise bp.Reject('Bound quote-paper cohort cannot ingest legacy sessions')
        sources=[]
        for directory in sessions:
            records,source=read_session(directory);ingest(store,records);sources.append(source)
        ingest(store,[])
        rows=load_records(store)
        previous=json.loads(store.get_metadata(KEY) or '{}')
        report,parts=readiness(rows,previous,config,now_ms)
        if cohort:
            report['cohort']=cohort['profile']
            if cohort['profile']['fixture']:
                report['ready']=False;report['blockers'].append('fixture_cohort_not_training')
        report['sources']=sources
        report['runtime_dependencies_missing']=missing_dependencies()
        if report['runtime_dependencies_missing']:
            report['ready']=False;report['blockers'].append('runtime_dependencies')
        report['status']='ready_not_requested' if report['ready'] else 'not_ready'
        if allow_train and report['ready']:
            # Persist the attempt BEFORE expensive work; crashes cannot retrain the same snapshot.
            previous.update(attempted_fingerprint=report['fingerprint'],attempted_at_ms=now_ms,
                            test_end_ms=int(parts[2].event_time_ms.max()))
            store.set_metadata(KEY,json.dumps(previous))
            atomic_json(state/f"frozen-{report['fingerprint']}.json",dict(readiness=report,rows=rows))
            try:
                result=train_candidate(store,parts,replace(config,candidate_dir=str(state/'candidates'),auto_promote=False),state/'candidates',report['fingerprint'])
            except (RuntimeError,ImportError) as error:
                result=dict(status='training_failed',reason=str(error),promoted=False)
            if result['status']=='trained_candidate_only':
                previous.update(trained_labels=report['label_fingerprints'],test_end_ms=result['test_end_ms'])
            store.set_metadata(KEY,json.dumps(previous));report['training']=result;report['status']=result['status']
        report.pop('label_fingerprints',None)
        atomic_json(state/'readiness.json',report)
        return report
