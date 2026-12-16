"""Incumbent challenges, atomic shadow promotion and prospective rollback.

Enrollment is explicit. Once enrolled, the scanner advances fixed trials and
may change only the economic shadow annotation bundle. Primary trade plans,
paper sizing and candle-confirmed outcomes are outside this module.
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict
from pathlib import Path

from config import ECONOMIC_LEARNING, LEARNING, LIVE_PRICES, TRADE_LIFECYCLE
from learning.economic_learning import EconomicSetupTrainer
from learning.forward_trial import ForwardTrial, _sealed, _report_matches
from learning.training.model_bundles import ModelRegistry, active_paths, freeze_bundle, validate_bundle
from learning.governance.policy_registry import encode
from learning.governance.kernel import restore_target
from market.live_prices import PriceStore, price_snapshot, contract_id, ACTIVE


def governance_status(store, economic=ECONOMIC_LEARNING):
    """Dashboard read only: return identities, phases and cached gate reasons."""
    try:
        state = ModelRegistry(economic).read()
    except Exception as exc:
        return {'status':'registry_error','reason':type(exc).__name__}
    if not state:
        return {'status':'not_started','shadow_only':True}
    report = store.get_metadata('model_governance:'+str(ModelRegistry(economic).path))
    return {'status':state.get('phase'), 'managed':state.get('managed',False),
        'active_run_id':state.get('active',{}).get('run_id'),
        'previous_run_id':(state.get('previous') or {}).get('run_id'),
        'candidate_run_id':(state.get('candidate') or {}).get('run_id'),
        'trial_id':state.get('trial_id'), 'monitor_id':state.get('monitor_id'),
        'last_reason':state.get('last_reason'), 'updated_at_ms':state.get('updated_at_ms'),
        'report':json.loads(report) if report else None, 'shadow_only':True}


class ModelGovernance:
    def __init__(self, store, learning=LEARNING, economic=ECONOMIC_LEARNING, policy=TRADE_LIFECYCLE):
        self.store, self.learning, self.economic, self.policy = store, learning, economic, policy
        self.registry = ModelRegistry(economic)
        self.trainer = EconomicSetupTrainer(store,learning,economic,policy)
        self.scope = (learning.strategy_version, policy.policy_version, economic.target_version)
        self.trials = {name:ForwardTrial(store,learning,policy,economic,namespace=name)
                       for name in ('challenger','monitor')}
        PriceStore(store)

    def _scope_check(self, state):
        if state.get('scope') != list(self.scope) or state.get('database') != str(Path(self.store.database_path).resolve()):
            raise ValueError('Managed scope/database changed; use the original configuration')
        if state.get('economic_config') != asdict(self.economic) or state.get('learning_mode') != self.learning.mode:
            raise ValueError('Managed model gates changed; restore the enrolled configuration')

    def health(self):
        now = int(time.time()*1000)
        quotes, feeds = price_snapshot(self.store)
        with self.store._connect() as conn:
            rows = conn.execute('''SELECT symbol,exchange,status FROM paper_trades
                WHERE strategy_version=? AND policy_version=? AND status IN (?,?,?,?,?) LIMIT 5001''',
                (*self.scope[:2],*ACTIVE)).fetchall()
            overdue = conn.execute('''SELECT COUNT(*) FROM feedback_predictions p JOIN feedback_progress s USING(prediction_id)
                WHERE p.strategy_version=? AND p.policy_version=? AND p.source='paper_forward'
                AND p.horizon_end_ms<? AND p.signal_time_ms>=? AND s.status!='complete' ''',
                (*self.scope[:2],now,now-30*86_400_000)).fetchone()[0]
        stale, gaps = 0, 0
        for row in rows:
            quote = quotes.get((row['exchange'],contract_id(row['exchange'],row['symbol'])))
            stale += int(not quote or not -2000 <= now-quote['event_ms'] <= LIVE_PRICES.stale_seconds*1000)
            gaps += int(row['status'] == 'DATA_REPAIR_PENDING')
        reasons = []
        if len(rows) > 5000:
            reasons.append('active_position_budget_exceeded')
        if stale:
            reasons.append('stale_or_missing_marks')
        if gaps:
            reasons.append('candle_repair_pending')
        if overdue:
            reasons.append('mature_feedback_pending')
        # A recent producer heartbeat is required even when there are no open trades.
        if not any(-2000 <= now-h.get('updated_at_ms',0) <= 15000
                   and h.get('mode') not in ('disabled','unsupported_market') for h in feeds):
            reasons.append('price_producer_offline')
        return {'healthy':not reasons, 'reasons':reasons, 'stale_marks':stale,
                'repair_pending':gaps, 'mature_feedback_pending':overdue, 'checked_at_ms':now}

    def start(self, run_id):
        if not self.economic.enabled or self.economic.mode != 'shadow' or self.learning.mode == 'live':
            raise ValueError('Governance requires paper/shadow configuration')
        with self.store._connect() as conn:
            row = conn.execute('SELECT metrics_json FROM model_runs WHERE run_id=? AND strategy_version=?',
                (run_id,self.trainer.registry_version)).fetchone()
        if not row:
            raise ValueError('Candidate run not found in the current economic scope')
        training = json.loads(row[0])
        efficacy = training.get('learning_efficacy') or {}
        artifacts = efficacy.get('artifacts',{}).get('candidate',{})
        if not _sealed(efficacy) or not all(h in artifacts for h in ('fill','profit')):
            raise ValueError('Candidate requires sealed source artifacts')
        candidate = freeze_bundle(self.economic,artifacts['fill']['path'],artifacts['profit']['path'])
        if (candidate['run_id'] != run_id or candidate['metadata'].get('metrics') != training.get('candidate')
                or candidate['metadata'].get('learning_efficacy') != efficacy
                or any(candidate['files'][h]['sha256'] != artifacts[h]['sha256'] for h in ('fill','profit'))):
            raise ValueError('Candidate artifacts do not match the recorded training run')
        with self.registry.transaction() as conn:
            state = self.registry.read_conn(conn)
            if state and state.get('managed'):
                self._scope_check(state)
                if state.get('phase') in ('trial','monitoring'):
                    raise ValueError('Complete or stop the current managed trial first')
            incumbent = state['active'] if state else freeze_bundle(
                self.economic,self.economic.active_fill_model_path,self.economic.active_profit_model_path)
            validate_bundle(incumbent)
            result = self.trials['challenger'].start_pair(candidate,incumbent,resume_existing=True)
            state = {**(state or {}), 'managed':True,'scope':list(self.scope),
                'economic_config':asdict(self.economic),'learning_mode':self.learning.mode,
                'database':str(Path(self.store.database_path).resolve()),'active':incumbent,
                'candidate':candidate,'phase':'trial','trial_id':result['trial_id'],'monitor_id':None,
                'training_incumbent_metrics':training.get('incumbent'),
                'last_reason':'incumbent_trial_started'}
            self.registry.write_conn(conn,state,'incumbent_trial_started')
        return governance_status(self.store,self.economic)

    def capture(self, registration):
        state = self.registry.read()
        if not state or not state.get('managed') or state.get('phase') not in ('trial','monitoring'):
            return {'captured':0,'status':'inactive'}
        self._scope_check(state)
        name = 'challenger' if state['phase'] == 'trial' else 'monitor'
        trial = self.trials[name]._trial(active=True)
        if not trial or trial['trial_id'] != state['trial_id' if name == 'challenger' else 'monitor_id']:
            raise ValueError('Managed trial identity changed')
        return self.trials[name].capture(registration)

    def _rollback(self, conn, state, reason):
        previous = state.get('previous')
        if not previous:
            raise ValueError('No previous model bundle available')
        def publish(target):
            updated = {**state,'active':target,'previous':None,'phase':'rolled_back','last_reason':reason}
            self.registry.write_conn(conn,updated,reason)
            # Preserve the original return contract (unsealed local state).
            return updated

        return restore_target(previous, validate=validate_bundle, publish=publish)

    def rollback(self, reason):
        if not str(reason).strip():
            raise ValueError('Rollback reason required')
        with self.registry.transaction() as conn:
            state = self.registry.read_conn(conn)
            if not state or not state.get('managed'):
                raise ValueError('No managed shadow model')
            self._scope_check(state)
            self._rollback(conn,state,'manual_rollback:'+reason)
        for trial in self.trials.values():
            trial.stop('manual_model_rollback')
        return governance_status(self.store,self.economic)

    def stop(self, reason):
        if not str(reason).strip():
            raise ValueError('Stop reason required')
        with self.registry.transaction() as conn:
            state = self.registry.read_conn(conn)
            if not state or not state.get('managed'):
                raise ValueError('No managed trial')
            self._scope_check(state)
            for trial in self.trials.values():
                trial.stop(reason)
            self.registry.write_conn(conn,{**state,'phase':'stopped','last_reason':reason},'stopped:'+reason)
        return governance_status(self.store,self.economic)

    def record_error(self, exc):
        self.store.set_metadata('model_governance:'+str(self.registry.path),encode({
            'status':'error','reason':type(exc).__name__,'detail':str(exc),'shadow_only':True}))

    def tick(self, *, evaluate_now=False):
        state = self.registry.read()
        if not state or not state.get('managed'):
            return {'status':'not_managed'}
        self._scope_check(state)
        with self.registry.transaction() as conn:
            # Shared with trainer and CLI: no two publishers can race.
            state = self.registry.read_conn(conn)
            self._scope_check(state)
            try:
                validate_bundle(state['active'])
            except (OSError,ValueError,KeyError):
                state = self._rollback(conn,state,'active_bundle_corrupt')
                for trial in self.trials.values():
                    trial.stop('active_bundle_corrupt')
                return {'status':'rolled_back','reason':'active_bundle_corrupt'}
            health = self.health()
            result = {'status':state['phase'],'health':health,'shadow_only':True}
            if state['phase'] in ('trial','monitoring'):
                name = 'challenger' if state['phase'] == 'trial' else 'monitor'
                trial = self.trials[name]
                raw = trial._trial()
                expected_id = state['trial_id' if name == 'challenger' else 'monitor_id']
                if not raw or raw['trial_id'] != expected_id:
                    raise ValueError('Managed evidence identity mismatch')
                bundle = json.loads(raw['bundle_json'])
                trial._models(bundle)
                expected_incumbent = state['active'] if name == 'challenger' else state['previous']
                if (bundle.get('candidate_content_fingerprint') != state['candidate']['content_fingerprint']
                        or bundle.get('incumbent_content_fingerprint') != expected_incumbent['content_fingerprint']):
                    raise ValueError('Managed model pair changed')
                report = trial.evaluate(min_interval_ms=0 if evaluate_now else 300000)
                if report.get('review_ready') or report.get('rollback_ready'):
                    with self.store._connect() as evidence_conn:
                        saved = evidence_conn.execute(f'SELECT report_json FROM {name}_trial_reports WHERE fingerprint=? AND trial_id=?',
                            (report.get('report_fingerprint'),expected_id)).fetchone()
                    if (not _report_matches(report,raw,bundle) or not saved
                            or json.loads(saved[0]) != report or report.get('purpose') != name):
                        raise ValueError('Promotion/rollback report is not backed by immutable trial evidence')
                result['trial'] = report
                if name == 'challenger' and report.get('review_ready') and report.get('status') == 'improved':
                    historical = state.get('training_incumbent_metrics') or {}
                    bound = (historical.get('model_run_id') == state['active']['run_id']
                        and historical.get('model_hashes') == {h:state['active']['files'][h]['sha256'] for h in ('fill','profit')})
                    gate, reason = (self.trainer._promotion_decision(state['candidate']['metadata']['metrics'],
                        historical,True) if bound else (False,'historical_incumbent_identity_unavailable'))
                    result['historical_gate'] = {'passed':gate,'reason':reason}
                    result['regime_gate'] = report.get('regime_calibration') or {'passed':False,'reason':'missing_regime_evidence'}
                    if gate and health['healthy'] and result['regime_gate'].get('passed') is True:
                        validate_bundle(state['candidate'])
                        monitor = self.trials['monitor'].start_pair(state['candidate'],state['active'],resume_existing=True)
                        state = {**state,'previous':state['active'],'active':state['candidate'],
                            'phase':'monitoring','monitor_id':monitor['trial_id'],'last_reason':'prospective_incumbent_gates_passed'}
                        self.registry.write_conn(conn,state,state['last_reason'])
                        result['status'] = 'promoted_shadow'
                    else:
                        result['status'] = 'promotion_blocked'
                elif name == 'monitor' and report.get('rollback_ready') and health['healthy']:
                    state = self._rollback(conn,state,'prospective_incumbent_outperformed')
                    result['status'] = 'rolled_back'
                elif report.get('status') in ('improved','regressed','inconclusive','insufficient_evidence',
                                             'incomplete_capture','budget_exceeded','invalid_evidence','calibration_blocked'):
                    # A rollback blocked by data health remains pending, never forgotten.
                    if not (name == 'monitor' and report.get('rollback_ready')):
                        phase = 'rejected' if name == 'challenger' else 'monitor_complete'
                        state = {**state,'phase':phase,'last_reason':report['status']}
                        self.registry.write_conn(conn,state,phase+':'+report['status'])
                        result['status'] = phase
            self.store.set_metadata('model_governance:'+str(self.registry.path),encode(result))
        return result
