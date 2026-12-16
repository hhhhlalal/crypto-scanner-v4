"""Frozen scalp filter research on observed single-entry paper outcomes.

Filters select existing plans, never invent fills or alter execution/capital.
Historical research and prospective paper observation have separate evidence.
"""
from __future__ import annotations

import hashlib
import json
import math
import time
from pathlib import Path
from dataclasses import asdict, dataclass

import numpy as np

from learning.data_quality import timeframe_to_milliseconds, timestamp_to_milliseconds
from learning.dataset_identity import setup_identity
from learning.market_observatory import valid_candle
from learning._tracker_helpers import RESOLVED_EXIT_STATUSES, NO_FILL_STATUSES

VERSION = 'scalp-regime-research-v1'
# forward-capture-keeps-stale-v1: plans whose trigger candle is 300 s or more
# older than the decision are captured like fresh ones and counted by clock
# status in the forward report. Before this, capture skipped them, so any stale
# plan in the window made the whole forward run ``incomplete_capture`` and the
# forward cohort differed from the historical one, which never filtered age.
CAPTURE_POLICY = 'forward-capture-keeps-stale-v1'
HYPOTHESES = ('breakout_retest', 'sweep_reclaim', 'order_flow')
DAY = 86400000


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def engine_fingerprint():
    root = Path(__file__).resolve().parent
    files = ('scalp_research.py', 'risk_engine.py', '_portfolio_sizing.py',
             '_portfolio_execution.py', '_setup_registration.py', '_live_matching.py',
             'execution_simulator.py', '../scanner/scalp_engine.py', '../config/base.py')
    from config import SCALP
    return hashlib.sha256(b''.join((root/f).read_bytes() for f in files)
        + encode(asdict(SCALP)).encode()).hexdigest()


def finite(value):
    if isinstance(value, bool):
        return None
    try:
        x = float(value)
        return x if math.isfinite(x) else None
    except (ValueError, TypeError):
        return None


@dataclass(frozen=True)
class ResearchConfig:
    max_plans: int = 2000
    min_research: int = 200
    min_holdout: int = 100
    min_fills: int = 30
    min_days: int = 28
    min_blocks: int = 4
    block_days: int = 7
    bootstrap_draws: int = 1000
    forward_days: int = 30
    extra_roundtrip_bps: float = 6.0

    def __post_init__(self):
        for key, value in asdict(self).items():
            if finite(value) is None or value <= 0:
                raise ValueError('Invalid research configuration: '+key)
            if key != 'extra_roundtrip_bps' and (type(value) is not int):
                raise ValueError('Integer research configuration required: '+key)
        if self.max_plans > 10000 or self.bootstrap_draws > 5000 or self.forward_days > 180:
            raise ValueError('Research budget exceeded')


def snapshot(history, signal_ms, side, *, interval_ms=300000, flow=None):
    """Only contiguous closed candles; optional true taker flow needs source time."""
    result = {'version': VERSION, 'signal_ms': int(signal_ms), 'regime': 'UNKNOWN',
              'decisions': {key: {'status': 'missing_history'} for key in HYPOTHESES}}
    bars = sorted([dict(b) for b in history if int(b['event_time_ms'])+interval_ms <= signal_ms],
                  key=lambda b: b['event_time_ms'])[-32:]
    if (side not in ('LONG', 'SHORT') or len(bars) < 24 or any(not valid_candle(b) for b in bars)
            or len({b['event_time_ms'] for b in bars}) != len(bars)
            or signal_ms-(bars[-1]['event_time_ms']+interval_ms) >= interval_ms
            or any(b['event_time_ms']-a['event_time_ms'] != interval_ms for a,b in zip(bars,bars[1:]))):
        return result
    close = np.array([b['close'] for b in bars], dtype=float)
    atr = float(np.mean([max(b['high']-b['low'], abs(b['high']-a['close']), abs(b['low']-a['close']))
                         for a,b in zip(bars[-15:-1],bars[-14:])]))
    if atr <= 0:
        return result
    # Fixed, causal regime rule; never fit these thresholds on holdout outcomes.
    slope = (float(close[-1])-float(close[-20]))/atr
    regime = 'TREND_UP' if slope > 2 else 'TREND_DOWN' if slope < -2 else 'RANGE'
    sign = 1 if side == 'LONG' else -1
    aligned = regime == ('TREND_UP' if sign == 1 else 'TREND_DOWN')
    previous, last = bars[-2:]
    reference = bars[-22:-2]
    level = max(b['high'] for b in reference) if sign == 1 else min(b['low'] for b in reference)
    mean_volume = float(np.mean([b['volume'] for b in reference]))
    volume_ok = mean_volume > 0 and previous['volume'] >= 1.2*mean_volume
    breakout = (sign*(previous['close']-level) > 0 and last['low'] <= level+0.25*atr
                and last['high'] >= level-0.25*atr and sign*(last['close']-level) > 0)
    sweep_level = min(b['low'] for b in bars[-21:-1]) if sign == 1 else max(b['high'] for b in bars[-21:-1])
    swept = (last['low'] < sweep_level and last['close'] > sweep_level if sign == 1
             else last['high'] > sweep_level and last['close'] < sweep_level)
    reclaimed = sign*(last['close']-last['open']) > 0
    decisions = {
        'breakout_retest': {'status': 'accepted' if aligned and breakout and volume_ok else 'rejected'},
        'sweep_reclaim': {'status': 'accepted' if regime == 'RANGE' and swept and reclaimed else 'rejected'},
        'order_flow': {'status': 'missing_flow'},
    }
    if isinstance(flow, dict):
        end, observed, imbalance = (finite(flow.get(k)) for k in ('window_end_ms','observed_at_ms','imbalance'))
        if (flow.get('source') == 'exchange_taker' and end is not None and observed is not None
                and imbalance is not None and -1 <= imbalance <= 1
                and end <= observed <= signal_ms and 0 <= signal_ms-end <= interval_ms):
            decisions['order_flow'] = {'status': 'accepted' if aligned and sign*imbalance >= .15 and reclaimed else 'rejected'}
    return {**result, 'regime': regime, 'atr': atr, 'history_last_close_ms': bars[-1]['event_time_ms']+interval_ms,
            'history_fingerprint': digest(bars), 'decisions': decisions}


def bundle_snapshot(bundle, signal_ms, side):
    frame = getattr(bundle, 'ohlcv', {}).get('5m') if bundle is not None else None
    bars = [] if frame is None else [dict(event_time_ms=timestamp_to_milliseconds(t),
        **{key: float(row[key]) for key in ('open','high','low','close','volume')}) for t,row in frame.tail(34).iterrows()]
    return snapshot(bars, signal_ms, side)


def init_schema(conn):
    conn.executescript('''
        CREATE TABLE IF NOT EXISTS scalp_research_experiments (
            scope TEXT NOT NULL, epoch INTEGER NOT NULL, created_at_ms INTEGER NOT NULL,
            state_json TEXT NOT NULL, report_json TEXT, forward_json TEXT,
            PRIMARY KEY(scope,epoch));
        CREATE TABLE IF NOT EXISTS scalp_research_captures (
            scope TEXT NOT NULL, epoch INTEGER NOT NULL, trade_id TEXT NOT NULL,
            captured_at_ms INTEGER NOT NULL, snapshot_json TEXT NOT NULL,
            PRIMARY KEY(scope,epoch,trade_id));
        CREATE TRIGGER IF NOT EXISTS scalp_capture_no_update BEFORE UPDATE ON scalp_research_captures
            BEGIN SELECT RAISE(ABORT,'scalp research captures are immutable'); END;
        CREATE TRIGGER IF NOT EXISTS scalp_capture_no_delete BEFORE DELETE ON scalp_research_captures
            BEGIN SELECT RAISE(ABORT,'scalp research captures are immutable'); END;
    ''')


def capture_plan(conn, plan, features):
    """Called inside setup registration transaction, before any fill is possible.

    Returns why the plan was or was not captured, so the decision log can say
    so instead of dropping it silently (P0.7). ``None`` when no forward
    experiment is running for this scope.
    """
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='scalp_research_experiments'").fetchone():
        return None
    scope = VERSION+':'+plan['strategy_version']+':'+plan['policy_version']
    row = conn.execute('SELECT epoch,state_json FROM scalp_research_experiments WHERE scope=? ORDER BY epoch DESC LIMIT 1', (scope,)).fetchone()
    if not row:
        return None
    state = json.loads(row['state_json'])
    if state.get('engine') != engine_fingerprint():
        return 'research_skip_engine_changed'
    forward = state.get('forward')
    if not forward or not forward['start_ms'] <= plan['signal_time_ms'] <= plan['created_at_ms'] < forward['end_ms']:
        return 'research_skip_outside_forward_window'
    if conn.execute('SELECT COUNT(*) FROM scalp_research_captures WHERE scope=? AND epoch=?', (scope,row['epoch'])).fetchone()[0] >= state['config']['max_plans']:
        return 'research_skip_max_plans'
    conn.execute('INSERT OR IGNORE INTO scalp_research_captures VALUES (?,?,?,?,?)',
        (scope,row['epoch'],plan['paper_trade_id'],plan['created_at_ms'],encode(features)))
    return 'research_captured'


def observation(plan, *, now_ms, extra_bps):
    """Actual paper net R, plus a separately labelled adverse-cost stress."""
    if plan['signal_time_ms']+plan['tracking_horizon_bars']*timeframe_to_milliseconds(plan['timeframe']) > now_ms:
        return None
    if plan['status'] in NO_FILL_STATUSES and plan.get('fill_time_ms') is None:
        return {'utility': 0.0, 'stress': 0.0, 'filled': False}
    net, cost = finite(plan.get('net_r')), finite(plan.get('cost_r'))
    entry, stop = finite(plan.get('actual_entry_price')), finite(plan.get('stop_loss'))
    if (plan['status'] not in RESOLVED_EXIT_STATUSES or plan.get('exit_time_ms') is None
            or plan['exit_time_ms'] > now_ms or net is None or cost is None or entry is None or stop is None
            or entry <= 0 or abs(entry-stop) <= 0 or plan.get('fill_time_ms') is None):
        return None
    return {'utility': net, 'stress': net-extra_bps/10000*entry/abs(entry-stop), 'filled': True}


def compare(rows, candidate, cfg, *, hypotheses=3):
    paired = [r for r in rows if r['outcome'] is not None and r['snapshot']['decisions'][candidate]['status'] in ('accepted','rejected')]
    accepted = [r for r in paired if r['snapshot']['decisions'][candidate]['status'] == 'accepted']
    coverage = len(paired)/len(rows) if rows else 0
    report = {'setups':len(rows), 'paired':len(paired), 'coverage':coverage, 'accepted':len(accepted),
              'filled':sum(r['outcome']['filled'] for r in accepted), 'passed':False,
              'status':'insufficient_evidence', 'delta_net_r':None, 'lower_bound':None}
    if not paired:
        return report
    base = np.array([r['outcome']['utility'] for r in paired])
    mask = np.array([r['snapshot']['decisions'][candidate]['status'] == 'accepted' for r in paired])
    chosen = np.where(mask,base,0)
    stress = np.where(mask,[r['outcome']['stress'] for r in paired],0)
    days = np.array([r['signal_ms']//DAY for r in paired])
    # Disjoint calendar blocks retain simultaneous and correlated coin samples together.
    blocks = (days-days.min())//cfg.block_days
    unique = np.unique(blocks)
    sums = np.array([(chosen[blocks==b]-base[blocks==b]).sum() for b in unique])
    counts = np.array([(blocks==b).sum() for b in unique])
    report.update(delta_net_r=float(np.mean(chosen-base)), baseline_net_r=float(base.mean()),
        candidate_net_r=float(chosen.mean()), stress_net_r=float(stress.mean()),
        time_blocks=len(unique), span_days=int(days.max()-days.min()+1))
    if coverage < .95 or report['filled'] < cfg.min_fills or len(unique) < cfg.min_blocks or report['span_days'] < cfg.min_days:
        return report
    rng = np.random.default_rng(20261010)
    draws = rng.integers(0,len(unique),size=(cfg.bootstrap_draws,len(unique)))
    values = sums[draws].sum(axis=1)/counts[draws].sum(axis=1)
    lower = float(np.quantile(values,.05/hypotheses))
    report.update(lower_bound=lower, familywise_alpha=.05, hypotheses=hypotheses,
        passed=lower>0 and float(chosen.mean())>0 and float(stress.mean())>0,
        status='evaluated')
    return report


class ScalpResearch:
    def __init__(self, store, *, strategy='scalp-single-entry-v1', policy=None, config=None):
        from config import TRADE_LIFECYCLE
        self.store, self.strategy = store, strategy
        self.policy = policy or TRADE_LIFECYCLE.policy_version
        self.config = config or ResearchConfig()
        self.scope = VERSION+':'+strategy+':'+self.policy
        with store._connect() as conn:
            init_schema(conn)

    def _state(self):
        with self.store._connect() as conn:
            row = conn.execute('SELECT * FROM scalp_research_experiments WHERE scope=? ORDER BY epoch DESC LIMIT 1', (self.scope,)).fetchone()
        return dict(row) if row else None

    def latest(self):
        row = self._state()
        if not row:
            return {'status':'not_started','advisory_only':True}
        state = json.loads(row['state_json'])
        return {'status':'complete' if row['report_json'] else 'selected', 'epoch':row['epoch'],
            'report':json.loads(row['report_json']) if row['report_json'] else None,
            'forward':json.loads(row['forward_json']) if row['forward_json'] else state.get('forward'),
            'advisory_only':True}

    def _rows(self, now, after):
        with self.store._connect() as conn:
            plans = [dict(r) for r in conn.execute('''SELECT * FROM paper_trades WHERE strategy_version=? AND policy_version=?
                AND strategy_type='SCALP' AND execution_model='bid-ask-single-entry-v1' AND dca_count=0
                AND signal_time_ms>? AND signal_time_ms<=? AND created_at_ms<=?
                ORDER BY signal_time_ms,paper_trade_id LIMIT ?''',
                (self.strategy,self.policy,after,now,now,self.config.max_plans+1))]
            if len(plans)>self.config.max_plans:
                raise ValueError('Research budget exceeded; use a separate bounded database archive')
            output, identities = [], set()
            for p in plans:
                interval = timeframe_to_milliseconds(p['timeframe'])
                if p['signal_time_ms']+p['tracking_horizon_bars']*interval > now:
                    continue
                identity = setup_identity({**p,'event_time_ms':p['signal_time_ms']})
                if identity in identities:
                    raise ValueError('Duplicate contract setup in research cohort')
                identities.add(identity)
                stored = json.loads(p['feature_json'] or '{}').get('scalp_research')
                provenance = 'signal_capture'
                if not stored or stored.get('version') != VERSION:
                    bars = [dict(r) for r in conn.execute('''SELECT event_time_ms,open,high,low,close,volume FROM bars
                        WHERE exchange=? AND symbol=? AND timeframe=? AND event_time_ms>=? AND event_time_ms<=?
                        ORDER BY event_time_ms''',(p['exchange'],p['symbol'],p['timeframe'],p['signal_time_ms']-34*interval,p['signal_time_ms']-interval))]
                    stored = snapshot(bars,p['signal_time_ms'],p['side'],interval_ms=interval)
                    provenance = 'historical_closed_bars_no_flow'
                output.append({'trade_id':p['paper_trade_id'],'signal_ms':p['signal_time_ms'],
                    'horizon_ms':p['tracking_horizon_bars']*interval,'snapshot':stored,'provenance':provenance,
                    'outcome':observation(p,now_ms=now,extra_bps=self.config.extra_roundtrip_bps)})
        return output

    def run(self, *, new_window=False, now_ms=None):
        now = int(time.time()*1000) if now_ms is None else int(now_ms)
        existing = self._state()
        if existing and not new_window:
            return self._finish(existing)
        if existing and not existing['report_json']:
            raise ValueError('Finish the existing locked experiment first')
        previous = json.loads(existing['state_json']) if existing else {}
        if previous.get('forward') and now < previous['forward']['end_ms']:
            raise ValueError('Current forward observation is still collecting')
        after = max(previous.get('end_ms',0),(previous.get('forward') or {}).get('end_ms',0))
        rows = self._rows(now,after)
        cfg = self.config
        if len(rows) < cfg.min_research+cfg.min_holdout:
            return {'status':'insufficient_data','plans':len(rows),'required':cfg.min_research+cfg.min_holdout,'advisory_only':True}
        times = sorted({r['signal_ms'] for r in rows})
        cut = times[min(len(times)-1,int(.7*len(times)))]
        purge = max(r['horizon_ms'] for r in rows)
        research = [r for r in rows if r['signal_ms']+r['horizon_ms'] < cut]
        holdout = [r for r in rows if r['signal_ms'] >= cut]
        if len(research)<cfg.min_research or len(holdout)<cfg.min_holdout:
            return {'status':'insufficient_split_after_purge','advisory_only':True}
        comparisons = {}
        rt = sorted({r['signal_ms'] for r in research})
        edges = [rt[0],rt[len(rt)//3],rt[2*len(rt)//3],cut]
        for name in HYPOTHESES:
            report = compare(research,name,cfg)
            folds = []
            for left,right in zip(edges,edges[1:]):
                fold = [r for r in research if left <= r['signal_ms'] and r['signal_ms']+r['horizon_ms'] < right]
                metric = compare(fold,name,cfg)
                folds.append({'setups':len(fold),'delta_net_r':metric['delta_net_r'],
                              'coverage':metric['coverage']})
            report['walk_forward_folds'] = folds
            report['passed'] &= all(f['setups']>=5 and f['coverage']>=.95 and f['delta_net_r'] is not None and f['delta_net_r']>=0 for f in folds)
            comparisons[name] = report
        eligible = [n for n in HYPOTHESES if comparisons[n]['passed']]
        selected = max(eligible,key=lambda n:(comparisons[n]['delta_net_r'],n)) if eligible else None
        state = {'version':VERSION,'engine':engine_fingerprint(),'config':asdict(cfg),'scope':self.scope,'selected':selected,
                 'end_ms':now,'split_ms':cut,'purge_ms':purge,'research':comparisons,
                 'holdout':holdout,'dataset_fingerprint':digest(rows),'forward':None}
        epoch = existing['epoch']+1 if existing else 1
        with self.store._connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            conn.execute('INSERT INTO scalp_research_experiments VALUES (?,?,?,?,NULL,NULL)',
                         (self.scope,epoch,now,encode(state)))
        return self._finish(self._state())

    def _finish(self, row):
        if row['report_json']:
            return json.loads(row['report_json'])
        state = json.loads(row['state_json'])
        if state['version'] != VERSION or state.get('engine') != engine_fingerprint():
            raise ValueError('Research engine changed; preserve old experiment')
        cfg = ResearchConfig(**state['config'])
        selected = state['selected']
        holdout = compare(state['holdout'],selected,cfg,hypotheses=1) if selected else None
        passed = bool(holdout and holdout['passed'] and holdout['paired']>=cfg.min_holdout)
        report = {'version':VERSION,'epoch':row['epoch'],'generated_at_ms':int(time.time()*1000),
            'status':'review_candidate' if passed else 'not_validated','selected':selected,
            'research':state['research'],'holdout':holdout,'holdout_opened':bool(selected),
            'dataset_fingerprint':state['dataset_fingerprint'],'source':'observed_paper_filter_replay',
            'advisory_only':True,'auto_applied':False,
            'limitation':'Selection among existing setups; no claim about unseen opportunities or alternative fills'}
        with self.store._connect() as conn:
            conn.execute('UPDATE scalp_research_experiments SET report_json=? WHERE scope=? AND epoch=? AND report_json IS NULL',
                (encode(report),self.scope,row['epoch']))
            saved = conn.execute('SELECT report_json FROM scalp_research_experiments WHERE scope=? AND epoch=?', (self.scope,row['epoch'])).fetchone()[0]
        return json.loads(saved)

    def start_forward(self, *, now_ms=None):
        now = int(time.time()*1000) if now_ms is None else int(now_ms)
        with self.store._connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            row = conn.execute('SELECT * FROM scalp_research_experiments WHERE scope=? ORDER BY epoch DESC LIMIT 1',(self.scope,)).fetchone()
            if not row or not row['report_json'] or json.loads(row['report_json'])['status']!='review_candidate':
                raise ValueError('A locked historical holdout must pass before forward enrollment')
            state = json.loads(row['state_json'])
            if state.get('engine') != engine_fingerprint():
                raise ValueError('Research engine changed since selection')
            if state.get('forward'):
                return state['forward']
            if now <= state['end_ms']:
                raise ValueError('Forward enrollment must begin after the research window')
            cfg = ResearchConfig(**state['config'])
            state['forward'] = {'start_ms':now,'end_ms':now+cfg.forward_days*DAY,'status':'collecting'}
            conn.execute('UPDATE scalp_research_experiments SET state_json=? WHERE scope=? AND epoch=?', (encode(state),self.scope,row['epoch']))
        return state['forward']

    def forward_report(self, *, now_ms=None):
        now = int(time.time()*1000) if now_ms is None else int(now_ms)
        row = self._state()
        if not row:
            return {'status':'not_started','advisory_only':True}
        if row['forward_json']:
            return json.loads(row['forward_json'])
        state = json.loads(row['state_json'])
        if state.get('engine') != engine_fingerprint():
            return {'status':'engine_changed','advisory_only':True}
        window = state.get('forward')
        if not window:
            return {'status':'not_started','advisory_only':True}
        cfg = ResearchConfig(**state['config'])
        with self.store._connect() as conn:
            plans = [dict(r) for r in conn.execute('''SELECT t.*,c.snapshot_json AS capture_json,c.captured_at_ms
                FROM paper_trades t LEFT JOIN scalp_research_captures c ON c.trade_id=t.paper_trade_id AND c.scope=? AND c.epoch=?
                WHERE t.strategy_version=? AND t.policy_version=? AND t.signal_time_ms>=? AND t.signal_time_ms<?
                ORDER BY t.signal_time_ms,t.paper_trade_id LIMIT ?''',
                (self.scope,row['epoch'],self.strategy,self.policy,window['start_ms'],window['end_ms'],cfg.max_plans+1))]
        records, missing, pending = [], 0, 0
        clocks = {}
        for p in plans:
            if (not p['capture_json'] or not window['start_ms']<=p['signal_time_ms']<=p['captured_at_ms']<window['end_ms']
                    or (p.get('fill_time_ms') is not None and p['captured_at_ms'] > p['fill_time_ms'])):
                missing += 1
                continue
            snap = json.loads(p['capture_json'])
            if snap.get('version') != VERSION or snap.get('signal_ms') != p['signal_time_ms']:
                missing += 1
                continue
            outcome = observation(p,now_ms=now,extra_bps=cfg.extra_roundtrip_bps)
            pending += outcome is None
            clock = p.get('signal_clock_status') or 'unknown'
            clocks[clock] = clocks.get(clock,0)+1
            records.append({'signal_ms':p['signal_time_ms'],'snapshot':snap,'outcome':outcome,'clock':clock})
        report = {'status':'collecting','plans':len(plans),'missing_capture':missing,'pending_outcomes':pending,
                  'clock_status_counts':clocks,'capture_policy':CAPTURE_POLICY,
                  'selected':state['selected'],'advisory_only':True,'auto_applied':False,'prospective':True}
        if len(plans)>cfg.max_plans:
            report['status']='budget_exceeded'
        elif now>=window['end_ms']:
            if missing:
                report['status']='incomplete_capture'
            elif pending:
                report['status']='awaiting_outcomes'
            elif len(records)<cfg.min_holdout:
                report['status']='insufficient_evidence'
            else:
                report['comparison']=compare(records,state['selected'],cfg,hypotheses=1)
                report['status']='forward_validated' if report['comparison']['passed'] else 'not_validated'
                # Diagnostic only, never the verdict: the same comparison without
                # stale plans, to see whether late signals drive the result.
                fresh = [r for r in records if r['clock']=='fresh']
                report['comparison_fresh_only']=compare(fresh,state['selected'],cfg,hypotheses=1)
            if report['status']!='awaiting_outcomes':
                with self.store._connect() as conn:
                    conn.execute('UPDATE scalp_research_experiments SET forward_json=? WHERE scope=? AND epoch=? AND forward_json IS NULL',
                                 (encode(report),self.scope,row['epoch']))
        return report
