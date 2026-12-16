"""At most one daily challenger fit; all publication stays in ModelGovernance."""
import json
import os
import time
from config import LEARNING, ECONOMIC_LEARNING, TRADE_LIFECYCLE
from learning.governance.model_governance import ModelGovernance

DAY=86400000


def enabled():
    return os.getenv('ADAPTIVE_GOVERNANCE_ENABLED','false').lower()=='true'


class AdaptiveCycle:
    def __init__(self, store, learning=LEARNING, economic=ECONOMIC_LEARNING, policy=TRADE_LIFECYCLE):
        self.store,self.learning,self.economic,self.policy=store,learning,economic,policy
        self.scope=':'.join((learning.strategy_version,policy.policy_version,economic.target_version))
        self.manager=ModelGovernance(store,learning,economic,policy)
        with store._connect() as conn:
            conn.execute('''CREATE TABLE IF NOT EXISTS adaptive_cycles (
                scope TEXT, day INTEGER, started_at_ms INTEGER, status TEXT, report_json TEXT,
                PRIMARY KEY(scope,day))''')

    def latest(self):
        with self.store._connect() as conn:
            row=conn.execute('SELECT * FROM adaptive_cycles WHERE scope=? ORDER BY day DESC LIMIT 1',(self.scope,)).fetchone()
        return (json.loads(row['report_json']) if row and row['report_json'] else
                {'status':'interrupted_or_running' if row else 'not_started','shadow_only':True})

    def _data_marker(self):
        with self.store._connect() as conn:
            paper=conn.execute('''SELECT COUNT(*),MAX(signal_time_ms),MAX(updated_at_ms)
                FROM paper_trades WHERE strategy_version=? AND policy_version=? AND exit_time_ms IS NOT NULL''',
                (self.learning.strategy_version,self.policy.policy_version)).fetchone()
            samples=conn.execute('''SELECT COUNT(*),MAX(event_time_ms),MAX(outcome_time_ms)
                FROM signal_samples WHERE strategy_version=? AND plan_policy_version=? AND label_status='RESOLVED' ''',
                (self.learning.strategy_version,self.policy.policy_version)).fetchone()
        return json.dumps([list(paper),list(samples)])

    def run(self, *, now_ms=None):
        if not enabled(): return {'status':'disabled','shadow_only':True}
        if not self.economic.enabled or self.economic.mode!='shadow' or self.learning.mode=='live':
            raise ValueError('Adaptive cycle requires paper/shadow configuration')
        now=int(time.time()*1000) if now_ms is None else int(now_ms)
        # Advance an already enrolled trial/monitor even if today's fit quota is used.
        state=self.manager.registry.read()
        if state and state.get('managed') and state.get('phase') in ('trial','monitoring'):
            try:
                result=self.manager.tick(evaluate_now=True)
            except Exception as exc:
                result={'status':'blocked','reason':type(exc).__name__,'detail':str(exc)}
            return {**result,'promoted':result.get('status') in ('promoted_shadow','rolled_back'),'shadow_only':True}
        with self.store._connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            if conn.execute("SELECT 1 FROM adaptive_cycles WHERE scope=? AND day<? AND status='running'",(self.scope,now//DAY)).fetchone():
                return {'status':'interrupted_prior_cycle','shadow_only':True}
            inserted=conn.execute('INSERT OR IGNORE INTO adaptive_cycles VALUES (?,?,?, ?,NULL)',
                (self.scope,now//DAY,now,'running')).rowcount
        if not inserted:
            return {**self.latest(),'daily_quota_used':True}
        try:
            health=self.manager.health()
            marker=self._data_marker()
            marker_key='adaptive_training_marker:'+self.scope
            if not health['healthy']:
                result={'status':'blocked_data_health','health':health}
            elif state and state.get('phase')=='stopped':
                result={'status':'blocked_manual_stop'}
            elif not self.economic.auto_train:
                result={'status':'blocked_auto_train_disabled'}
            elif marker == self.store.get_metadata(marker_key):
                result={'status':'no_new_resolved_data'}
            else:
                # Candidate creation never overwrites the active pair. Existing
                # historical, prospective, regime and health gates own promotion.
                trained=self.manager.trainer.train(promote=False)
                run_id=trained.get('run_id')
                if not run_id:
                    result={'status':'no_candidate','training':trained}
                else:
                    # Persist the consumed training watermark before enrollment;
                    # a rejected candidate cannot be repeatedly fit on the same data.
                    self.store.set_metadata(marker_key,marker)
                    enrolled=self.manager.start(run_id)
                    result={'status':'challenger_started','candidate_run_id':run_id,'governance':enrolled}
        except Exception as exc:
            result={'status':'blocked','reason':type(exc).__name__,'detail':str(exc)}
        result={**result,'generated_at_ms':now,'shadow_only':True,'promoted':False}
        with self.store._connect() as conn:
            conn.execute('UPDATE adaptive_cycles SET status=?,report_json=? WHERE scope=? AND day=?',
                (result['status'],json.dumps(result,allow_nan=False),self.scope,now//DAY))
        return result
