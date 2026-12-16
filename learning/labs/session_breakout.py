"""Offline ORB / Fibonacci entry-timing hypotheses, tested independently.

Frozen candidate definitions, chronological research/holdout and horizon purge.
Only the research winner can open the holdout. An experiment's selection and
holdout report are durable, so rerunning cannot quietly test a second winner.
"""
from __future__ import annotations

from learning.labs.lifecycle import annotate_report

import json
import math
import time
from dataclasses import asdict, dataclass, fields, replace
from datetime import datetime

import numpy as np
import pandas as pd

from config import (
    LEARNING, TRADE_LIFECYCLE, OUTCOME_FACTORY, SESSION_BREAKOUT_LAB,
    SessionBreakoutLabConfig, REGIME_EVALUATION, RegimeEvaluationConfig,
)
from learning.backtest import CostModel
from learning.storage.data_quality import timeframe_to_milliseconds
from learning.labs.entry_policy import EntryPolicyCandidate, EntryPolicyLab, _json_safe, _metrics
from learning.capture.market_observatory import valid_candle
from learning.evaluation.outcome_analyzer import FILLED_STATUSES, NO_FILL_STATUSES, enrich_plan_outcomes
from learning.evaluation.regime import regime_breakdown
from learning.tracking.trade_lifecycle import simulate_retest_plan
from learning.labs.us_sessions import CALENDAR_VERSION, NY, session_bounds

VERSION = 'session-breakout-lab-v1'
DAY = 86_400_000
TERMINAL = FILLED_STATUSES | NO_FILL_STATUSES


@dataclass(frozen=True)
class SessionPolicyCandidate(EntryPolicyCandidate):
    filter_kind: str = 'none'


def fibonacci_filter(history, *, signal_ms, interval_ms, side, entry, config=SESSION_BREAKOUT_LAB):
    """Confirmed pivots; default 38.2–61.8% band, fixed 50% midpoint."""
    config.validate()
    bars = sorted([b for b in history if int(b['event_time_ms'])+interval_ms<=signal_ms],
                  key=lambda b:b['event_time_ms'])[-120:]
    if (len(bars)<20 or bars[-1]['event_time_ms']+interval_ms!=signal_ms
            or any(not valid_candle(b) for b in bars)
            or any(b['event_time_ms']-a['event_time_ms']!=interval_ms for a,b in zip(bars,bars[1:]))):
        return {'status':'missing_history'}
    pivots = []
    for i in range(2,len(bars)-2):
        neighbors = bars[i-2:i]+bars[i+1:i+3]
        high = all(bars[i]['high']>b['high'] for b in neighbors)
        low = all(bars[i]['low']<b['low'] for b in neighbors)
        if high==low:
            continue
        pivot = ('high' if high else 'low',bars[i]['high'] if high else bars[i]['low'],bars[i]['event_time_ms'])
        if pivots and pivots[-1][0]==pivot[0]:
            if (high and pivot[1]>pivots[-1][1]) or (low and pivot[1]<pivots[-1][1]):
                pivots[-1] = pivot
        else:
            pivots.append(pivot)
    if len(pivots)<2:
        return {'status':'rejected','reason':'no_confirmed_swing'}
    first,last = pivots[-2:]
    if (side=='LONG' and (first[0],last[0])!=('low','high')
            or side=='SHORT' and (first[0],last[0])!=('high','low')):
        return {'status':'rejected','reason':'latest_swing_not_aligned'}
    span = abs(last[1]-first[1])
    if span<=0:
        return {'status':'rejected','reason':'zero_swing'}
    levels = {str(r):last[1]+(-1 if side=='LONG' else 1)*span*r for r in (config.fib_low,.5,config.fib_high)}
    inside = min(levels.values())<=entry<=max(levels.values())
    return {'status':'accepted' if inside else 'rejected','levels':levels,
            'pivot_times_ms':[first[2],last[2]],'confirmed_at_ms':last[2]+3*interval_ms,
            'eligible_at_ms':signal_ms if inside else None}


def orb_filter(bars, *, signal_ms, expiry_ms, side, bar_interval_ms):
    """The 09:30–09:45 ET opening-range candle must close before a breakout close.

Bar closes confirm the breakout; replay starts on the next available plan bar.
An intrabar high alone never establishes the order of breakout and fill.
"""
    day = datetime.fromtimestamp(signal_ms/1000,NY).date()
    try:
        bounds = session_bounds(day)
    except ValueError:
        return {'status':'unknown_calendar'}
    if bounds is None:
        return {'status':'rejected','reason':'us_market_closed'}
    opening,range_close,closing = bounds
    if signal_ms>=closing or expiry_ms<=range_close:
        return {'status':'rejected','reason':'outside_session_or_expired'}
    if bar_interval_ms not in (60_000,300_000,900_000):
        return {'status':'missing_session_bars'}
    indexed = {int(b['event_time_ms']):b for b in bars if valid_candle(b)
               and int(b['event_time_ms'])+bar_interval_ms<=min(expiry_ms,closing)}
    opening_bars = [indexed.get(t) for t in range(opening,range_close,bar_interval_ms)]
    if any(b is None for b in opening_bars):
        return {'status':'missing_session_bars'}
    high,low = max(b['high'] for b in opening_bars),min(b['low'] for b in opening_bars)
    for t in range(range_close,min(expiry_ms,closing)-bar_interval_ms+1,bar_interval_ms):
        bar = indexed.get(t)
        if bar is None:
            return {'status':'missing_session_bars'}
        if (side=='LONG' and bar['close']>high) or (side=='SHORT' and bar['close']<low):
            eligible = max(signal_ms,t+bar_interval_ms)
            if eligible>=expiry_ms or eligible>=closing:
                break
            return {'status':'accepted','eligible_at_ms':eligible,
                    'range_high':high,'range_low':low,'range_close_ms':range_close,
                    'breakout_close_ms':t+bar_interval_ms,'session_close_ms':closing}
    return {'status':'rejected','reason':'no_closed_bar_breakout'}


def paired_evidence(baseline, candidate, cost, *, horizon_ms, draws=None, config=SESSION_BREAKOUT_LAB):
    """Paired moving-block bootstrap, 7+ day blocks; all coins in a day stay together.

    Nguong mau (block toi thieu/so block toi thieu/so cap toi thieu) va so
    lan bootstrap lay tu `config` (xem SessionBreakoutLabConfig) - CO CHU Y
    KHONG dua random seed va muc alpha .025 vao config, xem ghi chu tai dinh
    nghia SessionBreakoutLabConfig trong config.py.
    """
    config.validate()
    draws = config.bootstrap_draws if draws is None else draws
    if type(draws) is not int or draws <= 0:
        raise ValueError("draws must be a positive integer")
    if not math.isfinite(horizon_ms) or horizon_ms < 0:
        raise ValueError("horizon_ms must be finite and nonnegative")
    if baseline.empty or candidate.empty:
        return {'status':'insufficient_data','significant':False}
    a,b = enrich_plan_outcomes(baseline,cost),enrich_plan_outcomes(candidate,cost)
    def utilities(frame):
        return pd.Series(np.where(frame['filled'],frame['net_r'],0),index=frame['paper_trade_id'])
    delta = utilities(b)-utilities(a)
    if len(delta)!=len(a) or delta.isna().any() or not np.isfinite(delta).all():
        return {'status':'invalid_pairs','significant':False}
    days = (pd.to_numeric(a['event_time_ms']).to_numpy()//DAY).astype(int)
    day_frame = pd.DataFrame({'day':days,'delta':delta.reindex(a['paper_trade_id']).to_numpy()})
    grouped = day_frame.groupby('day')['delta'].agg(['sum','count'])
    grouped = grouped.reindex(range(int(days.min()),int(days.max())+1),fill_value=0)
    block = max(config.min_block_days,math.ceil(horizon_ms/DAY)+1)
    # Empty calendar spans do not create independent evidence.
    blocks = len(set((days-days.min())//block))
    common = {'paired_setups':len(delta),'delta_net_r_per_setup':float(delta.mean()),
              'block_days':block,'effective_time_blocks':blocks,'significant':False}
    if blocks<config.min_time_blocks or len(delta)<config.min_paired_setups:
        return {**common,'status':'insufficient_time_blocks'}
    rng = np.random.default_rng(20260912)
    values = grouped[['sum','count']].to_numpy()
    samples = []
    for _ in range(draws):
        starts = rng.integers(0,len(values)-block+1,size=math.ceil(len(values)/block))
        sampled = np.concatenate([values[s:s+block] for s in starts])[:len(values)]
        count = sampled[:,1].sum()
        if count>0:
            samples.append(sampled[:,0].sum()/count)
    lower,upper = np.quantile(samples,[.025,.975])
    return {**common,'status':'evaluated','ci95_low':float(lower),'ci95_high':float(upper),
            'bootstrap_draws':len(samples),'significant':bool(lower>0),
            'research_multiple_comparisons':'one-sided alpha .025 per candidate; two fixed hypotheses'}


class SessionBreakoutLab:
    def __init__(self, store, learning_config=LEARNING, lifecycle=TRADE_LIFECYCLE, source='historical_proxy',
                 config=SESSION_BREAKOUT_LAB, regime_config=REGIME_EVALUATION):
        config.validate()
        regime_config.validate()
        self.regime_config = regime_config
        if source not in ('historical_proxy','paper_plans'):
            raise ValueError('Choose one provenance: historical_proxy or paper_plans')
        self.source = source
        self.store,self.learning_config,self.lifecycle,self.config = store,learning_config,lifecycle,config
        self.entry = EntryPolicyLab(store,learning_config,lifecycle)
        self.cost = self.entry.cost
        self._history = {}
        with store._connect() as conn:
            conn.execute('''CREATE TABLE IF NOT EXISTS session_lab_experiments (
                experiment_key TEXT PRIMARY KEY, selected_at_ms INTEGER,
                state_json TEXT NOT NULL, report_json TEXT)''')

    @property
    def key(self):
        return f'{VERSION}:{self.source}:{self.learning_config.strategy_version}:{self.lifecycle.policy_version}'

    def _load_plans(self):
        if self.source=='paper_plans':
            return self.store.load_paper_trade_plans(strategy_version=self.learning_config.strategy_version,
                policy_version=self.lifecycle.policy_version,terminal_only=False)
        # Outcome Factory already built causal plan snapshots. Do not generate new signals here,
        # or select rows using observed labels/outcomes (including pending plans avoids survivorship).
        with self.store._connect() as conn:
            rows = conn.execute('''WITH snapshots AS (SELECT sample_id,exchange,symbol,timeframe,event_time_ms,
                strategy_version,plan_policy_version AS source_policy_version,
                feature_json,regime_version,market_regime,trend_regime,volatility_regime,regime_quality,
                current_price,atr,side,entry_low,entry_high,entry_price,stop_loss,take_profit_1,
                setup_score,funding_rate,funding_rate_mean,funding_interval_hours,next_funding_time_ms,
                funding_cost_pct,funding_adjusted_rr1,mark_index_basis_pct,
                ROW_NUMBER() OVER (PARTITION BY event_time_ms/86400000
                    ORDER BY event_time_ms,symbol,sample_id) AS day_row,
                COUNT(*) OVER (PARTITION BY event_time_ms/86400000) AS day_count
                FROM signal_samples WHERE strategy_version=? AND plan_policy_version=?
                AND sample_source=? AND research_only=1 AND actionable=1 AND side IN ('LONG','SHORT')
                AND event_time_ms>=?) SELECT * FROM snapshots
                WHERE (day_row-1)%MAX(1,(day_count+7)/8)=0
                ORDER BY event_time_ms DESC,sample_id DESC LIMIT ?''',
                (self.learning_config.strategy_version,self.lifecycle.policy_version,OUTCOME_FACTORY.sample_source,
                 int(time.time()*1000)-self.config.history_lookback_days*DAY,
                 self.config.historical_snapshot_query_limit)).fetchall()
        frame = pd.DataFrame.from_records([dict(r) for r in reversed(rows)])
        if not frame.empty:
            frame = frame.drop(columns=['day_row','day_count'])
            frame['paper_trade_id'] = 'historical:'+frame.pop('sample_id').astype(str)
            frame['tracking_horizon_bars'] = int(self.learning_config.label_horizon_bars)
        return frame

    def candidates(self):
        values = asdict(self.entry.baseline_policy())
        return [SessionPolicyCandidate(**{**values,'name':name,'selection_eligible':True,
                 'policy_version':f'{self.lifecycle.policy_version}__{VERSION}__{name}'},filter_kind=name)
                for name in ('orb_15m','fib_retracement')]

    def _bars(self, exchange, symbol, tf, start, end):
        key = exchange,symbol,tf,start,end
        if key not in self._history:
            with self.store._connect() as conn:
                rows = conn.execute('''SELECT event_time_ms,open,high,low,close,volume FROM bars
                    WHERE exchange=? AND symbol IN (?,?) AND timeframe=? AND event_time_ms>=?
                    AND event_time_ms<=? ORDER BY symbol,event_time_ms''',
                    (exchange,symbol.removesuffix(':USDT'),symbol.removesuffix(':USDT')+':USDT',tf,start,end)).fetchall()
            self._history[key] = list({int(r['event_time_ms']):dict(r) for r in rows}.values())
        return self._history[key]

    def _condition(self, source, policy):
        t = int(source['event_time_ms'])
        interval = timeframe_to_milliseconds(source['timeframe'])
        if policy.filter_kind=='fib_retracement':
            bars = self._bars(source['exchange'],source['symbol'],source['timeframe'],t-120*interval,t-interval)
            return fibonacci_filter(bars,signal_ms=t,interval_ms=interval,side=source['side'],entry=source['entry_price'],config=self.config)
        expiry = t+min(policy.entry_expiry_bars,int(source['tracking_horizon_bars']))*interval
        day = datetime.fromtimestamp(t/1000,NY).date()
        try:
            bounds = session_bounds(day)
        except ValueError:
            return {'status':'unknown_calendar'}
        if not bounds:
            return {'status':'rejected','reason':'us_market_closed'}
        result = {'status':'missing_session_bars'}
        for tf in ('15m','5m','1m'):
            bar_interval = timeframe_to_milliseconds(tf)
            bars = self._bars(source['exchange'],source['symbol'],tf,bounds[0],min(bounds[2],expiry)-bar_interval)
            result = orb_filter(bars,signal_ms=t,expiry_ms=expiry,side=source['side'],bar_interval_ms=bar_interval)
            if result['status']!='missing_session_bars':
                return result
        return result

    def _replay(self, plans, policy, cache):
        records = []
        for source in plans.to_dict('records'):
            output = {**source,'sample_source':'historical_proxy','plan_policy_version':policy.policy_version}
            condition = self._condition(source,policy)
            output['filter_evidence'] = condition
            output['filter_status'] = condition['status']
            if condition['status'] not in ('accepted','rejected'):
                output['plan_status'] = 'DATA_GAP'
                records.append(output)
                continue
            interval = timeframe_to_milliseconds(source['timeframe'])
            t = int(source['event_time_ms'])
            delay = max(0,math.ceil((condition.get('eligible_at_ms',t)-t)/interval))
            remaining = int(source['tracking_horizon_bars'])-delay
            expiry = policy.entry_expiry_bars-delay
            if condition.get('session_close_ms'):
                expiry = min(expiry,(condition['session_close_ms']-t-delay*interval)//interval)
            if condition['status']=='rejected' or expiry<=0 or remaining<=0:
                output.update(plan_status='NO_FILL_EXPIRED',plan_r_multiple=0,filter_status='rejected')
            else:
                series = cache.get((source['exchange'],source['symbol'],source['timeframe']),{})
                future = [series.get(t+i*interval) for i in range(delay,int(source['tracking_horizon_bars']))]
                if any(b is None or not valid_candle(b) for b in future):
                    output['plan_status'] = 'DATA_GAP'
                else:
                    # No extension of original expiry/horizon when the ORB confirmation arrives late.
                    result = simulate_retest_plan(source,future,interval_ms=interval,
                        policy=replace(policy,entry_expiry_bars=expiry),observation_complete=True)
                    output.update(result)
                    if output.get('wait_bars') is not None:
                        output['wait_bars'] += delay
                    output['funding_exit_time_ms'] = int(result['outcome_time_ms'])+interval if result.get('outcome_time_ms') is not None else None
            records.append(output)
        if records:
            self.store._attach_realized_funding(records,'fill_time_ms','funding_exit_time_ms')
        return pd.DataFrame.from_records(records)

    def _comparison(self, baseline, candidate, total, horizon):
        valid_ids = set(baseline.loc[baseline['plan_status'].isin(TERMINAL),'paper_trade_id']) & set(
            candidate.loc[candidate['plan_status'].isin(TERMINAL),'paper_trade_id']) if len(candidate) else set()
        a = baseline.loc[baseline['paper_trade_id'].isin(valid_ids)].copy()
        b = candidate.loc[candidate['paper_trade_id'].isin(valid_ids)].copy()
        return {'baseline':_metrics(a,self.cost),'filtered':_metrics(b,self.cost),
                'paired_coverage':len(valid_ids)/total if total else 0,
                'excluded_missing_data':total-len(valid_ids),
                'filter_status_counts':candidate['filter_status'].value_counts().to_dict() if len(candidate) else {},
                'evidence':paired_evidence(a,b,self.cost,horizon_ms=horizon,config=self.config),
                'baseline_regimes':regime_breakdown(a,self.cost,self.regime_config),
                'filtered_regimes':regime_breakdown(b,self.cost,self.regime_config)}

    def latest(self):
        raw = self.store.get_metadata('session_breakout_latest:'+self.key)
        return annotate_report(self.store, 'session_breakout', self.key,
            json.loads(raw) if raw else {'status':'no_report','advisory_only':True})

    def _persist(self, report):
        result = _json_safe(annotate_report(self.store, 'session_breakout', self.key, report))
        self.store.set_metadata('session_breakout_latest:'+self.key,json.dumps(result,ensure_ascii=False,allow_nan=False))
        return result

    def run(self):
        # Cache is useful across the two candidates, never across research runs.
        self._history.clear()
        original = self.config, self.regime_config, self.cost
        try:
            return self._run()
        finally:
            self._history.clear()
            self.config, self.regime_config, self.cost = original

    def _run(self):
        with self.store._connect() as conn:
            existing = conn.execute('SELECT * FROM session_lab_experiments WHERE experiment_key=?',(self.key,)).fetchone()
        if existing:
            if existing['report_json']:
                return self._persist(json.loads(existing['report_json']))
            return self._finish(json.loads(existing['state_json']))
        cfg = self.config
        now = int(time.time()*1000)
        report = {'version':VERSION,'generated_at_ms':now,'advisory_only':True,'auto_applied':False,
            'status':'insufficient_data','source':'historical_proxy_from_'+self.source,
            'calendar_version':CALENDAR_VERSION,'holdout_opened':False,'cost_model':asdict(self.cost),
            'config':asdict(cfg),'regime_config':asdict(self.regime_config),
            'hypotheses':['orb_15m','fib_retracement'], 'selection_target':'paired net R per original setup',
            'max_mature_plans':cfg.max_mature_plans,'historical_snapshot_query_limit':cfg.historical_snapshot_query_limit,
            'sampling':f'historical: <=8 time-spaced snapshots per UTC day over {cfg.history_lookback_days} days; mature cap evenly spans time',
            'gates':{'research_terminal':cfg.min_research_terminal,'research_filled':cfg.min_research_filled,
                     'holdout_terminal':cfg.min_holdout_terminal,'holdout_filled':cfg.min_holdout_filled,
                     'paired_coverage':cfg.min_paired_coverage,'minimum_time_blocks':cfg.min_time_blocks,
                     'minimum_known_regimes':cfg.min_known_regimes}}
        plans = self._load_plans()
        if plans.empty:
            return self._persist({**report,'reason':'no_plan_snapshots'})
        # Maturity, not observed terminal status, determines inclusion; no survivorship filter.
        horizons = plans.apply(lambda r:timeframe_to_milliseconds(r['timeframe'])*int(r['tracking_horizon_bars']),axis=1)
        plans = plans.loc[plans['event_time_ms']+horizons<=now].copy()
        if len(plans)>cfg.max_mature_plans:
            plans = plans.iloc[np.linspace(0,len(plans)-1,cfg.max_mature_plans,dtype=int)].copy()
        if len(plans)<cfg.min_mature_plans_for_research:
            return self._persist({**report,'reason':f'need_{cfg.min_mature_plans_for_research}_mature_plan_snapshots','plans':len(plans)})
        split = self.entry._split(plans)
        research = self.entry._slice(plans,split,'research')
        # Strict inequality keeps research labels from reaching the first holdout timestamp.
        research = research.loc[research['event_time_ms']<split['research_end_ms']]
        holdout = self.entry._slice(plans,split,'holdout')
        report['split'] = {**split,'research_plans':len(research),'holdout_plans':len(holdout),
                           'purged_plans':len(plans)-len(research)-len(holdout)}
        if len(research)<cfg.min_research_terminal or len(holdout)<cfg.min_holdout_terminal:
            return self._persist({**report,'reason':'insufficient_split_after_horizon_purge'})
        cache = self.entry._bar_cache(research)
        baseline,_ = self.entry._replay(research,self.entry.baseline_policy(),cache)
        baseline['sample_source'] = 'historical_proxy'
        comparisons = []
        for candidate in self.candidates():
            frame = self._replay(research,candidate,cache)
            comparison = self._comparison(baseline,frame,len(research),split['purge_ms'])
            comparisons.append({'name':candidate.name,'parameters':asdict(candidate),'research':comparison})
        report['candidates'] = comparisons
        eligible = [c for c in comparisons if c['research']['paired_coverage']>=cfg.min_paired_coverage
                    and c['research']['filtered']['filled']>=cfg.min_research_filled
                    and c['research']['filtered']['terminal_plans']>=cfg.min_research_terminal
                    and c['research']['evidence'].get('significant')]
        if not eligible:
            return self._persist({**report,'reason':'no_significant_research_candidate; holdout remains sealed'})
        winner = max(eligible,key=lambda c:(c['research']['evidence']['delta_net_r_per_setup'],c['name']))
        state = {'snapshot_version':1,'config':asdict(cfg),
                 'regime_config':asdict(self.regime_config),
                 'report':report,'selected':winner['parameters'],
                 'baseline_policy':asdict(self.entry.baseline_policy()),
                 'holdout_plans':_json_safe(holdout.to_dict('records'))}
        # Claim the selection BEFORE any holdout replay, even across concurrent CLI runs.
        with self.store._connect() as conn:
            conn.execute('INSERT OR IGNORE INTO session_lab_experiments VALUES (?,?,?,NULL)',
                         (self.key,now,json.dumps(_json_safe(state),allow_nan=False)))
            frozen = conn.execute('SELECT state_json,report_json FROM session_lab_experiments WHERE experiment_key=?',(self.key,)).fetchone()
        return self._persist(json.loads(frozen['report_json'])) if frozen['report_json'] else self._finish(json.loads(frozen['state_json']))

    def _finish(self, state):
        # Never adopt today's environment for an already selected holdout.
        # Legacy unfinished selections lack a recoverable regime/config snapshot.
        if state.get('snapshot_version') != 1:
            return self._persist({**state['report'], 'status':'blocked_missing_config_snapshot',
                'reason':'legacy selection retained; cannot safely reconstruct evaluation config',
                'holdout_opened':None, 'holdout_replayed_this_run':False, 'resume_blocked':True})
        for name, cls in (('config', SessionBreakoutLabConfig), ('regime_config', RegimeEvaluationConfig)):
            snapshot = state.get(name)
            if not isinstance(snapshot, dict) or set(snapshot) != {f.name for f in fields(cls)}:
                raise ValueError('Incomplete frozen '+name+'; holdout remains sealed')
        self.config = SessionBreakoutLabConfig(**state['config'])
        self.regime_config = RegimeEvaluationConfig(**state['regime_config'])
        self.config.validate()
        self.regime_config.validate()
        if state['report'].get('calendar_version') != CALENDAR_VERSION:
            raise ValueError('Calendar changed since selection; holdout remains sealed')
        plans = pd.DataFrame.from_records(state['holdout_plans'])
        selected = SessionPolicyCandidate(**state['selected'])
        report = state['report']
        self.cost = CostModel(**report['cost_model'])
        cache = self.entry._bar_cache(plans)
        baseline,_ = self.entry._replay(plans,EntryPolicyCandidate(**state['baseline_policy']),cache)
        baseline['sample_source'] = 'historical_proxy'
        candidate = self._replay(plans,selected,cache)
        comparison = self._comparison(baseline,candidate,len(plans),report['split']['purge_ms'])
        regimes = comparison['filtered_regimes']
        qualified = {k:v for k,v in regimes.get('by_market_regime',{}).items()
                     if k!='UNKNOWN' and v.get('sample_gate_passed')}
        base_regimes = comparison['baseline_regimes'].get('by_market_regime',{})
        regime_deltas = {k:v['average_utility_r_per_setup']-base_regimes[k]['average_utility_r_per_setup']
                         for k,v in qualified.items() if base_regimes.get(k,{}).get('sample_gate_passed')}
        regime_ok = (len(regime_deltas)>=self.config.min_known_regimes and min(regime_deltas.values())>=0
                     and regimes.get('classification_coverage',{}).get('complete_rate',0)>=.8)
        metric = comparison['filtered']
        pf = metric.get('profit_factor_r')
        passed = (comparison['paired_coverage']>=self.config.min_paired_coverage
                  and metric['terminal_plans']>=self.config.min_holdout_terminal
                  and metric['filled']>=self.config.min_holdout_filled
                  and comparison['evidence'].get('significant') and (metric.get('average_net_r') or 0)>0
                  and (pf=='inf' or isinstance(pf,(int,float)) and pf>1) and regime_ok)
        report.update(status='review_candidate' if passed else 'not_validated',holdout_opened=True,
                      selected_candidate=asdict(selected),holdout=comparison,
                      regime_gate={'passed':regime_ok,'qualified_regime_deltas':regime_deltas},
                      recommendation='propose_entry_policy_lab_review' if passed else 'collect_new_untouched_data; keep production unchanged',
                      holdout_policy='frozen result; reruns do not open another candidate')
        safe = _json_safe(report)
        with self.store._connect() as conn:
            conn.execute('UPDATE session_lab_experiments SET report_json=? WHERE experiment_key=? AND report_json IS NULL',
                         (json.dumps(safe,ensure_ascii=False,allow_nan=False),self.key))
            saved = conn.execute('SELECT report_json FROM session_lab_experiments WHERE experiment_key=?',(self.key,)).fetchone()
        return self._persist(json.loads(saved[0]))
