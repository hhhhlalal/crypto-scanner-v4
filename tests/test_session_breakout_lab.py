import json
import math
import tempfile
import unittest
from dataclasses import replace
from datetime import date, datetime
from unittest import mock
from types import SimpleNamespace

import pandas as pd

from config import LEARNING, TRADE_LIFECYCLE, OUTCOME_FACTORY, SESSION_BREAKOUT_LAB
from learning.backtest import CostModel
from learning.labs.session_breakout import SessionBreakoutLab, fibonacci_filter, orb_filter, paired_evidence, DAY
from learning.store import LearningStore
from learning.us_sessions import NY, session_bounds
from test_entry_policy_lab import _plan, _future

HOUR = 3600000


def ms(text):
    return int(datetime.fromisoformat(text).replace(tzinfo=NY).timestamp()*1000)


def bar(t, price=100, high=None, low=None):
    return {'event_time_ms':t,'open':price,'high':high if high is not None else price+1,
            'low':low if low is not None else price-1,'close':price,'volume':100}


class SessionFilterTests(unittest.TestCase):
    def test_dst_holidays_early_close_and_unreviewed_year(self):
        winter = session_bounds(date(2026,3,6))
        summer = session_bounds(date(2026,3,9))
        self.assertEqual(datetime.fromtimestamp(winter[0]/1000,NY).hour,9)
        self.assertEqual((winter[0]//HOUR)%24,14)
        self.assertEqual((summer[0]//HOUR)%24,13)
        self.assertIsNone(session_bounds(date(2026,7,3)))
        self.assertIsNone(session_bounds(date(2025,1,9)))
        self.assertIsNone(session_bounds(date(2026,4,3)))  # Good Friday
        self.assertIsNone(session_bounds(date(2026,9,12)))
        self.assertIsNotNone(session_bounds(date(2021,12,31)))
        self.assertEqual(datetime.fromtimestamp(session_bounds(date(2026,11,27))[2]/1000,NY).hour,13)
        with self.assertRaises(ValueError): session_bounds(date(2029,1,2))

    def test_orb_waits_for_range_and_breakout_close_not_intrabar_high(self):
        start = ms('2026-03-09T09:30:00')
        rows = [bar(start,100,102,98),bar(start+900000,101,105,99),bar(start+1800000,103,104,100)]
        before = orb_filter(rows,signal_ms=start,expiry_ms=start+1800000,side='LONG',bar_interval_ms=900000)
        self.assertEqual(before['status'],'rejected')
        after = orb_filter(rows,signal_ms=start,expiry_ms=start+3600000,side='LONG',bar_interval_ms=900000)
        self.assertEqual(after['eligible_at_ms'],start+2700000)
        self.assertEqual(after['range_close_ms'],start+900000)
        rows.append(bar(start+5*HOUR,999))
        self.assertEqual(after,orb_filter(rows,signal_ms=start,expiry_ms=start+3600000,side='LONG',bar_interval_ms=900000))

    def test_orb_missing_opening_bar_or_intermediate_bar_cannot_pass(self):
        start = ms('2026-03-09T09:30:00')
        rows = [bar(start,100,102,98),bar(start+1800000,105)]
        for rows in (rows,rows[1:]):
            result = orb_filter(rows,signal_ms=start,expiry_ms=start+3600000,side='LONG',bar_interval_ms=900000)
            self.assertEqual(result['status'],'missing_session_bars')

    def test_orb_can_aggregate_exact_fifteen_one_minute_bars_and_handle_short(self):
        start = ms('2026-03-09T09:30:00')
        rows = [bar(start+i*60000,100,102,98) for i in range(15)]
        rows.append(bar(start+900000,97,100,96))
        result = orb_filter(rows,signal_ms=start,expiry_ms=start+1800000,side='SHORT',bar_interval_ms=60000)
        self.assertEqual(result['eligible_at_ms'],start+960000)
        self.assertEqual(result['range_low'],98)

    def test_fib_uses_confirmed_pivots_and_ignores_future_extrema(self):
        t = ms('2026-03-09T10:00:00')
        # Latest completed upswing is 89 -> 111. Pivots are confirmed using closed bars only.
        prices = [100,99,98,97,96,95,94,93,92,91,90,92,95,98,101,104,108,110,108,106]
        rows = [bar(t+(i-20)*HOUR,p) for i,p in enumerate(prices)]
        result = fibonacci_filter(rows,signal_ms=t,interval_ms=HOUR,side='LONG',entry=100)
        self.assertEqual(result['status'],'accepted')
        self.assertAlmostEqual(result['levels']['0.5'],100)
        self.assertLessEqual(result['confirmed_at_ms'],t)
        self.assertEqual(result,fibonacci_filter(rows+[bar(t,9999)],signal_ms=t,interval_ms=HOUR,side='LONG',entry=100))
        self.assertEqual(fibonacci_filter(rows,signal_ms=t,interval_ms=HOUR,side='LONG',entry=110)['status'],'rejected')
        self.assertEqual(fibonacci_filter(rows[:-1],signal_ms=t,interval_ms=HOUR,side='LONG',entry=100)['status'],'missing_history')

    def test_fib_short_retracement_is_symmetric(self):
        t = ms('2026-03-09T10:00:00')
        prices = [100,99,98,97,96,95,94,93,92,91,90,92,95,98,101,104,108,110,108,106]
        rows = [bar(t+(i-20)*HOUR,200-p) for i,p in enumerate(prices)]
        result = fibonacci_filter(rows,signal_ms=t,interval_ms=HOUR,side='SHORT',entry=100)
        self.assertEqual(result['status'],'accepted')
        self.assertAlmostEqual(result['levels']['0.5'],100)

    def test_statistical_gate_clusters_same_day_coins_and_rejects_small_time_span(self):
        t = ms('2026-01-02T10:00:00')
        def frame(count,spacing):
            return pd.DataFrame([{**_plan(t+i*spacing),'paper_trade_id':str(i),
                'plan_status':'TP1','plan_r_multiple':1,'fill_time_ms':t+i*spacing,
                'outcome_time_ms':t+i*spacing+HOUR} for i in range(count)])
        baseline = frame(240,0)
        candidate = baseline.copy()
        candidate['plan_r_multiple'] = 2
        self.assertFalse(paired_evidence(baseline,candidate,CostModel(),horizon_ms=4*HOUR)['significant'])
        sparse = frame(240,0)
        sparse.loc[sparse.index>=120,'event_time_ms'] += 180*DAY
        improved = sparse.copy()
        improved['plan_r_multiple'] = 2
        self.assertEqual(paired_evidence(sparse,improved,CostModel(),horizon_ms=4*HOUR)['effective_time_blocks'],2)
        self.assertFalse(paired_evidence(sparse,improved,CostModel(),horizon_ms=4*HOUR)['significant'])
        baseline = frame(120,DAY)
        candidate = baseline.copy()
        candidate['plan_r_multiple'] = 2
        positive = paired_evidence(baseline,candidate,CostModel(),horizon_ms=4*HOUR)
        self.assertTrue(positive['significant'])
        self.assertAlmostEqual(positive['delta_net_r_per_setup'],1)
        self.assertFalse(paired_evidence(baseline,baseline,CostModel(),horizon_ms=4*HOUR)['significant'])


class SessionLabTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = LearningStore(self.tmp.name+'/learning.db')
        self.lab = SessionBreakoutLab(self.store,source='paper_plans')

    def tearDown(self):
        self.tmp.cleanup()

    def test_empty_db_returns_insufficient_and_never_touches_production_state(self):
        result = self.lab.run()
        self.assertEqual(result['status'],'insufficient_data')
        self.assertFalse(result['holdout_opened'])
        with self.store._connect() as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM session_lab_experiments').fetchone()[0],0)

    def test_historical_loader_keeps_only_its_source_and_does_not_require_resolved_outcomes(self):
        t = ms('2026-01-02T10:00:00')
        plan = SimpleNamespace(side='LONG',entry_low=99,entry_high=101,entry=100,stop_loss=98,take_profit_1=104)
        for i,(source,research) in enumerate([(OUTCOME_FACTORY.sample_source,True),('live_scanner',False)]):
            self.store.upsert_signal_sample(exchange='binance',symbol='BTC/USDT',timeframe='1h',
                event_time_ms=t+i*HOUR,strategy_version=LEARNING.strategy_version,features={'trend_score':70},
                total_score=80,verdict='STRONG_BULLISH',current_price=100,atr=1,trade_plan=plan,
                sample_source=source,research_only=research,actionable=True)
        lab = SessionBreakoutLab(self.store,source='historical_proxy')
        loaded = lab._load_plans()
        self.assertEqual(len(loaded),1)
        self.assertTrue(loaded.iloc[0]['paper_trade_id'].startswith('historical:'))
        self.assertEqual(loaded.iloc[0]['tracking_horizon_bars'],LEARNING.label_horizon_bars)
        self.assertNotIn('plan_r_multiple',loaded.columns)

    def test_filter_replay_starts_after_confirmation_and_retains_original_horizon(self):
        t = ms('2026-03-09T10:00:00')
        source = {**_plan(t),'paper_trade_id':'x'}
        plans = pd.DataFrame([source])
        future = _future(t)
        cache = {('binance','BTC/USDT','1h'):{b['event_time_ms']:b for b in future}}
        policy = replace(self.lab.candidates()[0],entry_expiry_bars=2)
        with mock.patch.object(self.lab,'_condition',return_value={'status':'accepted','eligible_at_ms':t+HOUR}):
            out = self.lab._replay(plans,policy,cache).iloc[0]
        self.assertIn(out['plan_status'],('NO_FILL_EXPIRED','NO_CONFIRMATION_EXPIRED'))
        with mock.patch.object(self.lab,'_condition',return_value={'status':'accepted','eligible_at_ms':t+2*HOUR}):
            out = self.lab._replay(plans,policy,cache).iloc[0]
        self.assertEqual(out['filter_status'],'rejected')
        self.assertEqual(out['plan_r_multiple'],0)

    def test_dense_historical_days_keep_old_and_new_dates_without_outcome_selection(self):
        t = ms('2026-01-02T00:00:00')
        plan = SimpleNamespace(side='LONG',entry_low=99,entry_high=101,entry=100,stop_loss=98,take_profit_1=104)
        for day in (0,200):
            for hour in range(24):
                self.store.upsert_signal_sample(exchange='binance',symbol='BTC/USDT',timeframe='1h',
                    event_time_ms=t+day*DAY+hour*HOUR,strategy_version=LEARNING.strategy_version,
                    features={'trend_score':70},total_score=80,verdict='STRONG_BULLISH',
                    current_price=100,atr=1,trade_plan=plan,sample_source=OUTCOME_FACTORY.sample_source,
                    research_only=True,actionable=True)
        lab = SessionBreakoutLab(self.store)
        original = lab._load_plans()
        self.assertGreater(original['event_time_ms'].max()-original['event_time_ms'].min(),199*DAY)
        self.assertLessEqual(original.groupby(original['event_time_ms']//DAY).size().max(),8)
        with self.store._connect() as conn:
            conn.execute("UPDATE signal_samples SET plan_r_multiple=999,plan_status='TP1',label=1")
        self.assertEqual(original['paper_trade_id'].tolist(),lab._load_plans()['paper_trade_id'].tolist())

    def test_research_selects_only_one_holdout_and_reruns_cannot_switch_winner(self):
        t = ms('2025-10-01T10:00:00')
        plans = pd.DataFrame([{**_plan(t+i*DAY),'paper_trade_id':str(i),
            'source_policy_version':TRADE_LIFECYCLE.policy_version,'feature_json':'{}'} for i in range(240)])
        opened = []
        def baseline(frame,policy,cache):
            records = []
            for row in frame.to_dict('records'):
                loss = int(row['paper_trade_id'])%2==0
                records.append({**row,'plan_status':'SL' if loss else 'TP1',
                    'plan_r_multiple':-1 if loss else 1.5,
                    'fill_time_ms':row['event_time_ms'],'outcome_time_ms':row['event_time_ms']+HOUR})
            return pd.DataFrame(records),{}
        def filtered(frame,policy,cache):
            result,_ = baseline(frame,policy,cache)
            on_holdout = frame['event_time_ms'].min()>=t+168*DAY
            if on_holdout:
                with self.store._connect() as conn:
                    frozen = conn.execute('SELECT state_json FROM session_lab_experiments').fetchone()
                self.assertEqual(json.loads(frozen[0])['selected']['name'],policy.name)
                opened.append(policy.name)
                result['plan_status'] = 'SL'
                result['plan_r_multiple'] = -2  # failed winner must not open the other hypothesis
            else:
                blocked = result['paper_trade_id'].astype(int)% (2 if policy.name=='orb_15m' else 4)==0
                result.loc[blocked,'plan_status'] = 'NO_FILL_EXPIRED'
                result.loc[blocked,'plan_r_multiple'] = 0
            result['filter_status'] = 'accepted'
            result['sample_source'] = 'historical_proxy'
            return result
        with mock.patch.object(self.store,'load_paper_trade_plans',return_value=plans), \
             mock.patch.object(self.lab.entry,'_bar_cache',return_value={}), \
             mock.patch.object(self.lab.entry,'_replay',side_effect=baseline), \
             mock.patch.object(self.lab,'_replay',side_effect=filtered):
            result = self.lab.run()
        self.assertEqual(opened,['orb_15m'])
        self.assertEqual(result['status'],'not_validated')
        self.assertTrue(result['holdout_opened'])
        with mock.patch.object(self.lab,'_replay',side_effect=AssertionError('holdout reopened')):
            self.assertEqual(result,self.lab.run())
        split = result['split']
        self.assertEqual(split['purge_ms'],4*HOUR)
        self.assertLess(split['research_end_ms'],split['holdout_start_ms'])


class SessionBreakoutLabConfigTests(unittest.TestCase):
    """SESSION_BREAKOUT_LAB.validate() - mục 2.1 Phase 2: đưa hằng số hardcode
    cũ (bootstrap draws, ngưỡng mẫu...) vào config.py theo đúng convention.
    Chỉ test các nhánh validate() mới thêm; giá trị mặc định đã được xác
    nhận khớp hành vi cũ qua toàn bộ test phía trên (không đổi behavior)."""

    def test_defaults_are_valid(self):
        SESSION_BREAKOUT_LAB.validate()

    def test_floor_cannot_be_weakened_below_original_hardcoded_value(self):
        # max(SAN, os.getenv(...)) nghĩa là truyền số NHỎ HƠN sàn vẫn phải bị
        # validate() chặn - kiểm tra trực tiếp validate() (không qua env) để
        # không phụ thuộc việc os.getenv đã áp dụng max() từ trước.
        from dataclasses import replace as _replace
        with self.assertRaises(ValueError):
            _replace(SESSION_BREAKOUT_LAB, min_paired_setups=10).validate()
        with self.assertRaises(ValueError):
            _replace(SESSION_BREAKOUT_LAB, bootstrap_draws=10).validate()

    def test_max_mature_plans_must_cover_min_research_floor(self):
        from dataclasses import replace as _replace
        with self.assertRaises(ValueError):
            _replace(SESSION_BREAKOUT_LAB, max_mature_plans=50).validate()

    def test_query_limit_must_cover_max_mature_plans(self):
        from dataclasses import replace as _replace
        with self.assertRaises(ValueError):
            _replace(SESSION_BREAKOUT_LAB, historical_snapshot_query_limit=100).validate()


if __name__=='__main__': unittest.main()
