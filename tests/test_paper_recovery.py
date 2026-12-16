import asyncio
import unittest
from types import SimpleNamespace
from unittest import mock

import test_learning_pipeline as fixtures
from data_collector import DataCollector
from learning.tracking.recovery import PaperRecovery, recovery_status


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.fx = fixtures.PaperTradeTrackerTests()
        self.fx.setUp()
        self.addCleanup(self.fx.tearDown)
        self.tracker, self.store = self.fx.tracker, self.fx.store
        self.recovery = PaperRecovery(self.tracker)
        self.start, self.iv = self.fx.start_ms, self.fx.interval_ms
        self.score = self.fx._score('BTC/USDT:USDT', 'LONG')
        self.trade_id = self.tracker.register_setups(exchange='binance', setups=[self.score],
            ta_by_symbol={self.score.symbol: SimpleNamespace(as_of_ms=self.start, atr_primary=1)},
            strategy_version='strategy')['new_setups'][0]['paper_trade_id']

    def frame(self, offset=0, rows=None):
        return fixtures._frame(self.start+offset*self.iv, rows or [[99.5,101,99,100.5,10]])

    def test_full_cached_frame_and_canonical_alias_recover_old_gap(self):
        rows = [[99.5,101,99,100.5,10], [100.5,105,100,104.5,10]] + [[104,105,103,104,10]]*18
        result = self.tracker.sync_active_bars(exchange='binance', universe={
            'BTC/USDT': SimpleNamespace(ohlcv={'1h':self.frame(rows=rows)})})
        self.assertEqual(result['new_bars'], 20)
        self.assertEqual(self.tracker.update_active()['current_status'], {'TP1':1})
        self.assertEqual(self.recovery.requests('binance', self.start+100*self.iv), [])

    def test_since_fetch_is_claimed_once_then_resumes_same_trade_after_restart(self):
        now = self.start+100*self.iv
        self.store.append_bars('binance', self.score.symbol, '1h', self.frame())
        self.assertEqual(self.tracker.update_active(now_ms=now)['current_status'], {'DATA_REPAIR_PENDING':1})
        request = self.recovery.requests('binance', now)[0]
        self.assertEqual(request['since_ms'], self.start+self.iv)
        self.assertEqual(request['limit'], 3)
        self.assertEqual(PaperRecovery(self.tracker).requests('binance', now+1000), [])
        frame = self.frame(1, [[100.5,105,100,104.5,10]])
        self.assertEqual(self.recovery.record(request, {'frame':frame, 'status':'received'}), 1)
        result = self.tracker.update_active(now_ms=now)
        self.assertEqual(result['current_status'], {'TP1':1})
        self.assertEqual(result['portfolio']['closed'], 1)
        self.assertEqual(self.tracker.update_active(now_ms=now)['evaluated'], 0)
        self.assertEqual(recovery_status(self.store)['pending_trades'], 0)

    def test_pending_gap_still_receives_intrabar_marks_without_final_outcome(self):
        self.store.append_bars('binance', self.score.symbol, '1h', self.frame())
        self.tracker.update_active(now_ms=self.start+100*self.iv)
        self.assertEqual(len(self.tracker.intrabar_watchlist()), 1)
        now = self.start+100*self.iv
        result = self.tracker.record_intrabar_extremes({('BTC/USDT','1h'):{
            'open_time_ms':now, 'observed_at_ms':now+1000,'high':105,'low':100,'close':104}},
            observed_at_ms=now+1000)
        self.assertEqual(result['marks_updated'], 1)
        self.assertEqual(result['alerts_created'], 1)
        with self.store._connect() as conn:
            row = conn.execute('SELECT * FROM paper_trades').fetchone()
        self.assertEqual(row['status'], 'DATA_REPAIR_PENDING')
        self.assertIsNone(row['exit_time_ms'])
        self.assertEqual(row['live_mark_price'], 104)

    def test_empty_tail_is_detected_and_failed_request_never_closes_trade(self):
        now = self.start+100*self.iv
        self.assertEqual(self.tracker.update_active(now_ms=now)['current_status'], {'DATA_REPAIR_PENDING':1})
        request = self.recovery.requests('binance', now)[0]
        self.recovery.record(request, {'status':'fetch_error:TimeoutError','frame':None})
        self.assertEqual(self.tracker.update_active(now_ms=now)['current_status'], {'DATA_REPAIR_PENDING':1})
        self.assertEqual(self.recovery.requests('different_exchange', now+400000), [])
        self.assertEqual(len(self.recovery.requests('binance', now+400000)), 1)

    def test_later_gap_cannot_hide_an_exit_observed_in_contiguous_prefix(self):
        self.store.append_bars('binance',self.score.symbol,'1h',self.frame(rows=[
            [99.5,101,99,100.5,10],[100.5,105,100,104.5,10]]))
        self.store.append_bars('binance',self.score.symbol,'1h',self.frame(3))
        self.assertEqual(self.tracker.update_active(now_ms=self.start+100*self.iv)['current_status'],{'TP1':1})

    def test_older_scan_cannot_replace_newer_intrabar_price(self):
        self.store.append_bars('binance', self.score.symbol, '1h', self.frame())
        self.tracker.update_active(now_ms=self.start+100*self.iv)
        now = self.start+100*self.iv
        self.tracker.record_intrabar_extremes({('BTC/USDT','1h'):{
            'open_time_ms':now, 'observed_at_ms':now+1000,'high':105,'low':100,'close':104}},observed_at_ms=now+1000)
        stale = {'BTC/USDT':SimpleNamespace(symbol=self.score.symbol,mark_price=90,as_of_ms=now)}
        self.assertEqual(self.tracker.refresh_live_marks(stale)['updated'],0)
        board = self.tracker.active_board(universe=stale,now_ms=now+2000)
        self.assertEqual(board['long_positions'][0]['mark_price'],104)

    def test_request_budget_rotates_instead_of_starving_later_trades(self):
        for i in range(11):
            score = self.fx._score(f'COIN{i}/USDT', 'LONG')
            self.tracker.register_setups(exchange='binance', setups=[score],
                ta_by_symbol={score.symbol:SimpleNamespace(as_of_ms=self.start,atr_primary=1)},strategy_version='strategy')
        now = self.start+100*self.iv
        first = self.recovery.requests('binance', now)
        second = self.recovery.requests('binance', now+1)
        self.assertEqual((len(first),len(second)), (8,4))
        self.assertFalse({r['paper_trade_id'] for r in first} & {r['paper_trade_id'] for r in second})

    def test_collector_accepts_short_old_closed_page_and_excludes_open_candle(self):
        class Limiter:
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
        collector = DataCollector.__new__(DataCollector)
        collector._limiter = Limiter()
        start = self.start // self.iv * self.iv
        raw = [[start+i*self.iv,100,102,99,101,10] for i in range(3)]
        collector.exchange = SimpleNamespace(id='binance',markets={'BTC/USDT:USDT':{'swap':True}},
            load_markets=mock.AsyncMock(), fetch_ohlcv=mock.AsyncMock(return_value=raw))
        req = {'exchange':'binance','symbol':'BTC/USDT','timeframe':'1h', 'since_ms':start,'limit':3}
        result = asyncio.run(collector.fetch_paper_repair_bars([req], as_of_ms=start+2*self.iv+2000))[0]
        self.assertEqual(result['status'], 'received')
        self.assertEqual(len(result['frame']), 2)
        self.assertEqual(collector.exchange.fetch_ohlcv.call_args.kwargs['since'],start)
        self.assertEqual(collector.exchange.fetch_ohlcv.call_args.args[0],'BTC/USDT:USDT')
