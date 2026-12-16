import asyncio
from dataclasses import replace
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from config import PAPER_PORTFOLIO, PAPER_TRACKER
from learning.store import LearningStore
from learning.paper_trade_tracker import PaperTradeTracker
from scanner.scalp_engine import ScalpSignal, ScalpRSISnapshot, ScalpTradePlan


class SingleEntryExecutionTests(unittest.TestCase):
    stamp = 1_900_000_000_000

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = LearningStore(self.tmp.name + '/paper.db')
        self.account = replace(PAPER_PORTFOLIO, max_margin_per_trade_pct=100.0)
        self.tracker = PaperTradeTracker(self.store, PAPER_TRACKER, portfolio_config=self.account)
        self.plan = ScalpTradePlan(side='LONG', entry=100, stop_loss=99, take_profit=101.5,
                                   risk_reward=1.5, basis='test', entry_low=99.9, entry_high=100.1,
                                   take_profit_2=103)
        self.signal = ScalpSignal(symbol='BTC/USDT', tide='BULLISH', rsi=ScalpRSISnapshot(),
                                  ripple_confirmed=True, trade_plan=self.plan)
        self.tracker.register_scalp_setups(exchange='binance', scalp_signals=[self.signal], now_ms=self.stamp)

    def row(self, table='paper_trades'):
        with self.store._connect() as conn:
            return dict(conn.execute('SELECT * FROM ' + table).fetchone())

    def tick(self, bid, ask=None, offset=1, *, now_offset=None, sequence=None):
        return self.tracker.update_with_live_prices({'BTC/USDT': {
            'bid': bid, 'ask': bid if ask is None else ask,
            'event_ms': self.stamp + offset, 'update_id': offset if sequence is None else sequence, 'source': 'book_ws'}},
            now_ms=self.stamp + (offset if now_offset is None else now_offset))

    def test_mark_stale_future_and_pre_setup_quotes_cannot_fill(self):
        r = self.tracker.update_with_live_prices({'BTC/USDT': {'price': 100, 'event_ms': self.stamp+1}}, now_ms=self.stamp+1)
        self.assertEqual(r['filled'], 0)
        for offset, now in ((1, 5000), (5000, 1), (-1, 1)):
            self.assertEqual(self.tick(100, offset=offset, now_offset=now)['filled'], 0)
        self.assertEqual(self.row()['status'], 'WAIT_ENTRY')
        self.assertEqual(self.tick(100, 100.01, offset=5001)['filled'], 1)
        self.assertEqual(self.row()['actual_entry_price'], 100.01)

    def test_no_chase_no_scale_in_and_one_percent_all_in(self):
        self.assertEqual(self.tick(99.5)['filled'], 0)  # outside retest zone
        self.tick(100, 100.01, offset=2)
        before = self.row('paper_portfolio_positions')
        self.tick(99.6, 99.61, offset=3)
        self.tick(99.7, 99.71, offset=4)
        after = self.row('paper_portfolio_positions')
        self.assertEqual(self.row()['dca_count'], 0)
        self.assertEqual(self.row()['actual_entry_price'], 100.01)
        self.assertEqual(before['quantity'], after['quantity'])
        self.assertLessEqual(after['total_risk_at_stop_usdt'], after['risk_budget_usdt'] + 1e-9)
        self.assertGreater(after['estimated_costs_usdt'], 0)

    def test_partial_survives_second_tp1_tick_and_restart(self):
        self.tick(100, 100.01)
        self.tick(101.6, 101.61, offset=2)
        partial = self.row()
        self.assertEqual(partial['status'], 'PARTIAL_OPEN')
        self.tracker = PaperTradeTracker(self.store, PAPER_TRACKER, portfolio_config=self.account)
        self.tick(101.7, 101.71, offset=3)
        self.assertEqual(self.row()['status'], 'PARTIAL_OPEN')
        self.tracker.update_active(now_ms=self.stamp + 600000)
        self.assertEqual(self.row()['status'], 'PARTIAL_OPEN')
        result = self.tick(103.1, 103.11, offset=4)
        self.assertEqual(result['exited'], 1)
        row = self.row()
        risk = row['actual_entry_price'] - row['stop_loss']
        expected = .5 * (101.6-row['actual_entry_price'])/risk + .5*(103.1-row['actual_entry_price'])/risk
        self.assertAlmostEqual(row['gross_r'], expected)

    def test_out_of_order_and_duplicate_quotes_never_exit(self):
        self.tick(100, offset=100, sequence=10)
        self.tick(98, offset=99, sequence=9)
        self.tick(98, offset=100, sequence=10)
        self.assertEqual(self.row()['status'], 'OPEN')
        self.assertEqual(self.tick(98, offset=100, sequence=11)['exited'], 1)
        self.assertEqual(self.row()['status'], 'SL')

    def test_confirmation_policy_is_not_bypassed(self):
        with self.store._connect() as conn:
            conn.execute('UPDATE paper_trades SET require_retest_confirmation=1')
        self.assertEqual(self.tick(100)['filled'], 0)

    def test_quote_from_another_exchange_cannot_fill(self):
        quote = {'bid': 100, 'ask': 100.01, 'event_ms': self.stamp+1,
                 'update_id': 1, 'exchange': 'bybit'}
        result = self.tracker.update_with_live_prices({'BTC/USDT': quote}, now_ms=self.stamp+1)
        self.assertEqual(result['filled'], 0)
        self.assertEqual(result['rejected_quotes'], 1)
        quote['exchange'] = 'binanceusdm'
        result = self.tracker.update_with_live_prices({'BTC/USDT': quote}, now_ms=self.stamp+1)
        self.assertEqual(result['filled'], 1)

    def test_mode_blocks_pending_entries_but_keeps_exits(self):
        from config.execution import ExecutionConfig
        with patch('config.execution.EXECUTION', ExecutionConfig(trading_mode='SWING_ONLY')):
            self.assertEqual(self.tick(100)['filled'], 0)
        self.assertEqual(self.tick(100, offset=2)['filled'], 1)
        with patch('config.execution.EXECUTION', ExecutionConfig(trading_mode='SWING_ONLY')):
            self.assertEqual(self.tick(98, offset=3)['exited'], 1)

    def test_scalp_only_blocks_pending_candle_entries(self):
        from config.execution import ExecutionConfig
        with self.store._connect() as conn:
            conn.execute("UPDATE paper_trades SET strategy_type='SWING', execution_model=NULL, require_retest_confirmation=1")
        with patch('learning.tracking.candle_evaluation.EXECUTION', ExecutionConfig(trading_mode='SCALP_ONLY')):
            with patch('learning.tracking.candle_evaluation.simulate_retest_plan') as simulate:
                self.tracker.update_active(now_ms=self.stamp+600000)
                simulate.assert_not_called()
        self.assertEqual(self.row()['status'], 'WAIT_ENTRY')

    def test_expired_setup_and_wide_spread_cannot_fill(self):
        self.assertEqual(self.tick(99, 100)['filled'], 0)
        self.tick(100, offset=12*5*60*1000)
        self.assertEqual(self.row()['status'], 'NO_FILL_EXPIRED')

    def test_retry_budget_is_halved_before_allocation(self):
        with patch('learning.portfolio.execution.circuit_breaker_gate', return_value={
            'allowed': True, 'budget_multiplier': .5, 'status': 'LIMITED_RETRY'}):
            self.tick(100)
        position = self.row('paper_portfolio_positions')
        self.assertAlmostEqual(position['risk_budget_usdt'], .5)
        self.assertLessEqual(position['total_risk_at_stop_usdt'], .5 + 1e-9)

    def test_unconfirmed_scalp_is_not_registered(self):
        signal = replace(self.signal, symbol='ETH/USDT', ripple_confirmed=False)
        result = self.tracker.register_scalp_setups(exchange='binance', scalp_signals=[signal], now_ms=self.stamp)
        self.assertEqual(result['registered'], 0)

    def test_short_uses_ask_for_stop(self):
        with self.store._connect() as conn:
            conn.execute("UPDATE paper_trades SET side='SHORT',stop_loss=101,active_stop=101,take_profit_1=98.5,take_profit_2=97")
        self.tick(100, 100.01)
        result = self.tick(100.99, 101.01, offset=2)
        self.assertEqual(result['exited'], 1)
        self.assertEqual(self.row()['exit_price'], 101.01)


class CommandSafetyTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_success_without_persistence(self):
        from core.commands.place_order import PlaceOrderCommand, PlaceOrderHandler
        result = await PlaceOrderHandler().handle(PlaceOrderCommand('BTC/USDT', 'LONG', 100, 99, 102))
        self.assertEqual(result['status'], 'rejected')

    async def test_missing_price_and_portfolio_fail_closed(self):
        from ai.autonomous_loop import AutonomousTradingLoop
        loop = AutonomousTradingLoop()
        self.assertEqual(await loop._get_current_price('BTC/USDT'), 0)
        self.assertTrue((await loop.run_cycle())['halted'])
