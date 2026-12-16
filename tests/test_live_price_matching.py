"""
tests/test_live_price_matching.py
==================================
Tests for:
1. Focus symbol normalization and XAU -> PAXG/USDT mapping.
2. Watchlist tracking of user-selected focus symbols.
3. Real-time live price matching (entry fill, take-profit, stop-loss).
4. Feedback learning resolution from live-settled trades.
"""

from __future__ import annotations

import tempfile
import unittest
from unittest.mock import patch
from dataclasses import replace
from types import SimpleNamespace

from agent_wave_tracker import WaveTrackerAgent, normalize_symbol, parse_symbols_input
from config import LEARNING, LIVE_PRICES, PAPER_PORTFOLIO, PAPER_TRACKER, TRADE_LIFECYCLE
from learning.training.feedback import FeedbackEngine
from learning.paper_trade_tracker import PaperTradeTracker
from learning.store import LearningStore
from market.live_prices import PriceStore, contract_id


class LivePriceMatchingTests(unittest.TestCase):
    def setUp(self):
        clock = patch('learning.tracking.setup_registration._now_ms', return_value=1700000000000)
        clock.start()
        self.addCleanup(clock.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = f"{self.tmp.name}/test_live.db"
        self.store = LearningStore(self.db_path)
        self.tracker = PaperTradeTracker(self.store, PAPER_TRACKER, replace(TRADE_LIFECYCLE, require_retest_confirmation=False))
        self.tracker.portfolio.initialize()
        self.agent = WaveTrackerAgent(capital=100.0, database_path=self.db_path)

    def tearDown(self):
        # R8 sqlite-reuse: agent giữ kết nối SQLite tới khi đóng; Windows không xóa
        # được file đang mở.
        self.agent.store.close()
        self.store.close()
        self.tmp.cleanup()

    def test_symbol_normalization_and_xau_mapping(self):
        self.assertEqual(normalize_symbol("btc"), "BTC/USDT")
        self.assertEqual(normalize_symbol("BTC/USDT"), "BTC/USDT")
        self.assertEqual(normalize_symbol("xau"), "PAXG/USDT")
        self.assertEqual(normalize_symbol("XAU"), "PAXG/USDT")
        self.assertEqual(normalize_symbol("gold"), "PAXG/USDT")
        self.assertEqual(normalize_symbol("XAU/USDT"), "PAXG/USDT")
        self.assertEqual(normalize_symbol("GOLD/USDT"), "PAXG/USDT")
        self.assertEqual(contract_id("binance", "PAXG/USDT"), "PAXGUSDT")
        self.assertEqual(contract_id("binance", "XAU/USDT"), "PAXGUSDT")

        parsed = parse_symbols_input("btc, eth, xau, sol")
        self.assertEqual(parsed, ["BTC/USDT", "ETH/USDT", "PAXG/USDT", "SOL/USDT"])

    def test_focus_symbols_in_watchlist(self):
        price_store = PriceStore(self.store)
        # 1. Ban đầu chưa có paper trades và chưa có user_focus_symbols
        watched_empty = price_store.watchlist("binance")
        self.assertEqual(len(watched_empty), 0)

        # 2. Đặt focus symbols thông qua agent
        self.agent.set_focus_symbols(["BTC/USDT", "ETH/USDT", "XAU/USDT"])
        watched = price_store.watchlist("binance")
        self.assertIn("BTCUSDT", watched)
        self.assertIn("ETHUSDT", watched)
        self.assertIn("PAXGUSDT", watched)

    def test_live_price_entry_fill_and_tp_exit(self):
        # 1. Đăng ký một trade setup LONG cho BTC
        now_ms = 1700000000000
        score = SimpleNamespace(
            symbol="BTC/USDT",
            total_score=85.0,
            setup_score=88.0,
            setup_grade="A",
            actionable=True,
            trade_plan=SimpleNamespace(
                side="LONG",
                entry=68000.0,
                entry_low=67900.0,
                entry_high=68100.0,
                stop_loss=67000.0,
                take_profit_1=69000.0,
                take_profit_2=70000.0,
                risk_reward_1=1.0,
                risk_reward_2=2.0,
                timeframe="15m",
                strategy_version="v4-wave",
                policy_version="retest-v1",
                entry_expiry_bars=12,
                confirmation_max_bars=4,
                tracking_horizon_bars=48,
                require_retest_confirmation=True,
                partial_tp_fraction=0.0,
                partial_tp_r=1.0,
                break_even_trigger_r=1.0,
                time_stop_bars=12,
                time_stop_min_mfe_r=0.3,
            ),
            liquidity=None,
            economic_fill_probability=0.7,
            economic_profit_probability=0.65,
            economic_expected_net_r=0.8,
        )
        self.tracker.register_setups(
            exchange="binance",
            setups=[score],
            ta_by_symbol={"BTC/USDT": SimpleNamespace(as_of_ms=now_ms, atr_primary=500.0)},
            strategy_version="v4-wave",
        )

        with self.store._connect() as conn:
            trade = conn.execute("SELECT * FROM paper_trades WHERE symbol='BTC/USDT'").fetchone()
            self.assertIsNotNone(trade)
            self.assertEqual(trade["status"], "WAIT_ENTRY")

        # 2. Live tick tới vùng entry: 68050.0 (nằm trong [67900, 68100])
        live_tick_entry = {
            "BTC/USDT": {
                "price": 68050.0, "bid": 68050.0, "ask": 68050.0,
                "event_ms": now_ms + 5000,
                "source": "mark_ws",
            }
        }
        res_fill = self.tracker.update_with_live_prices(live_tick_entry, now_ms=now_ms + 5000)
        self.assertEqual(res_fill["filled"], 1)
        self.assertEqual(len(res_fill["transitions"]), 1)
        self.assertEqual(res_fill["transitions"][0]["event_type"], "ENTRY_FILLED")

        # Kiểm tra trạng thái trong DB đã chuyển sang OPEN và khớp đúng giá live 68050.0
        with self.store._connect() as conn:
            trade_after_fill = conn.execute("SELECT * FROM paper_trades WHERE symbol='BTC/USDT'").fetchone()
            self.assertEqual(trade_after_fill["status"], "OPEN")
            self.assertEqual(trade_after_fill["actual_entry_price"], 68050.0)
            self.assertEqual(trade_after_fill["fill_time_ms"], now_ms + 5000)

            # Kiểm tra portfolio đã mở vị thế
            pos = conn.execute("SELECT * FROM paper_portfolio_positions WHERE symbol='BTC/USDT'").fetchone()
            self.assertIsNotNone(pos)
            self.assertEqual(pos["allocation_status"], "OPEN")

        # 3. Live tick chạm Take Profit 1: 69100.0 (>= 69000.0) -> Chốt lời từng phần (PARTIAL_TP)
        live_tick_tp1 = {
            "BTC/USDT": {
                "price": 69100.0, "bid": 69100.0, "ask": 69100.0,
                "event_ms": now_ms + 60000,
                "source": "mark_ws",
            }
        }
        res_tp1 = self.tracker.update_with_live_prices(live_tick_tp1, now_ms=now_ms + 60000)
        self.assertEqual(len(res_tp1["transitions"]), 1)
        self.assertEqual(res_tp1["transitions"][0]["event_type"], "PARTIAL_TP")

        with self.store._connect() as conn:
            trade_partial = conn.execute("SELECT * FROM paper_trades WHERE symbol='BTC/USDT'").fetchone()
            self.assertEqual(trade_partial["status"], "PARTIAL_OPEN")
            self.assertTrue(bool(trade_partial["break_even_armed"]))

        # 4. Live tick chạm Take Profit 2: 70100.0 (>= 70000.0) -> Chốt lời toàn bộ (TP1)
        live_tick_tp2 = {
            "BTC/USDT": {
                "price": 70100.0, "bid": 70100.0, "ask": 70100.0,
                "event_ms": now_ms + 120000,
                "source": "mark_ws",
            }
        }
        res_tp2 = self.tracker.update_with_live_prices(live_tick_tp2, now_ms=now_ms + 120000)
        self.assertEqual(res_tp2["exited"], 1)
        self.assertEqual(len(res_tp2["transitions"]), 1)
        self.assertEqual(res_tp2["transitions"][0]["event_type"], "TP1")

        # Kiểm tra trade đã chốt lời hoàn tất tại giá live 70100.0
        with self.store._connect() as conn:
            trade_after_exit = conn.execute("SELECT * FROM paper_trades WHERE symbol='BTC/USDT'").fetchone()
            self.assertEqual(trade_after_exit["status"], "TP1")
            self.assertEqual(trade_after_exit["exit_price"], 70100.0)
            self.assertGreater(trade_after_exit["net_r"], 0.0)

            # Kiểm tra portfolio vị thế đã closed và balance tăng
            account = conn.execute("SELECT * FROM paper_accounts WHERE account_id=?", (self.tracker.portfolio.account_id,)).fetchone()
            self.assertGreater(account["realized_balance_usdt"], account["initial_balance_usdt"])

    def test_live_price_stop_loss_exit(self):
        now_ms = 1700000000000
        score = SimpleNamespace(
            symbol="ETH/USDT",
            total_score=80.0,
            setup_score=82.0,
            setup_grade="B",
            actionable=True,
            trade_plan=SimpleNamespace(
                side="LONG",
                entry=3000.0,
                entry_low=2990.0,
                entry_high=3010.0,
                stop_loss=2900.0,
                take_profit_1=3200.0,
                take_profit_2=3400.0,
                risk_reward_1=2.0,
                risk_reward_2=4.0,
                timeframe="15m",
                strategy_version="v4-wave",
                policy_version="retest-v1",
                entry_expiry_bars=12,
                confirmation_max_bars=4,
                tracking_horizon_bars=48,
                require_retest_confirmation=True,
                partial_tp_fraction=0.0,
                partial_tp_r=1.0,
                break_even_trigger_r=1.0,
                time_stop_bars=12,
                time_stop_min_mfe_r=0.3,
            ),
            liquidity=None,
            economic_fill_probability=0.7,
            economic_profit_probability=0.65,
            economic_expected_net_r=0.8,
        )
        self.tracker.register_setups(
            exchange="binance",
            setups=[score],
            ta_by_symbol={"ETH/USDT": SimpleNamespace(as_of_ms=now_ms, atr_primary=50.0)},
            strategy_version="v4-wave",
        )

        # 1. Khớp entry tại 3000.0
        self.tracker.update_with_live_prices(
            {"ETH/USDT": {"price": 3000.0, "bid": 3000.0, "ask": 3000.0, "event_ms": now_ms + 1000, "source": "mark_ws"}},
            now_ms=now_ms + 1000,
        )
        # 2. Giá sập thủng SL: 2890.0 (<= 2900.0)
        res_sl = self.tracker.update_with_live_prices(
            {"ETH/USDT": {"price": 2890.0, "bid": 2890.0, "ask": 2890.0, "event_ms": now_ms + 50000, "source": "mark_ws"}},
            now_ms=now_ms + 50000,
        )
        self.assertEqual(res_sl["exited"], 1)
        self.assertEqual(res_sl["transitions"][0]["event_type"], "SL")

        with self.store._connect() as conn:
            trade = conn.execute("SELECT * FROM paper_trades WHERE symbol='ETH/USDT'").fetchone()
            self.assertEqual(trade["status"], "SL")
            self.assertEqual(trade["exit_price"], 2890.0)
            self.assertLess(trade["net_r"], 0.0)

    def test_tick_execution_is_excluded_from_candle_feedback(self):
        engine = FeedbackEngine(self.store)
        now_ms = 1700000000000
        score = SimpleNamespace(
            symbol="BTC/USDT",
            total_score=85.0,
            setup_score=88.0,
            setup_grade="A",
            actionable=True,
            trade_plan=SimpleNamespace(
                side="LONG",
                entry=68000.0,
                entry_low=67900.0,
                entry_high=68100.0,
                stop_loss=67000.0,
                take_profit_1=69000.0,
                take_profit_2=70000.0,
                risk_reward_1=1.0,
                risk_reward_2=2.0,
                timeframe="15m",
                strategy_version=LEARNING.strategy_version,
                policy_version=TRADE_LIFECYCLE.policy_version,
                entry_expiry_bars=12,
                confirmation_max_bars=4,
                tracking_horizon_bars=48,
                require_retest_confirmation=True,
                partial_tp_fraction=0.0,
                partial_tp_r=1.0,
                break_even_trigger_r=1.0,
                time_stop_bars=12,
                time_stop_min_mfe_r=0.3,
            ),
            liquidity=None,
            economic_fill_probability=0.7,
            economic_profit_probability=0.65,
            economic_expected_net_r=0.8,
            feedback_eligible=True,
        )
        reg = self.tracker.register_setups(
            exchange="binance",
            setups=[score],
            ta_by_symbol={"BTC/USDT": SimpleNamespace(as_of_ms=now_ms, atr_primary=500.0)},
            strategy_version=LEARNING.strategy_version,
        )
        # Capture into FeedbackEngine
        engine.capture(
            scores={"BTC/USDT": score},
            ta_by_symbol={"BTC/USDT": SimpleNamespace(as_of_ms=now_ms, atr_primary=500.0)},
            registration=reg,
            selected_symbols={"BTC/USDT"},
            exchange="binance",
            now_ms=now_ms,
        )
        # Match entry with live price
        self.tracker.update_with_live_prices(
            {"BTC/USDT": {"price": 68000.0, "bid": 68000.0, "ask": 68000.0, "event_ms": now_ms + 1000, "source": "mark_ws"}},
            now_ms=now_ms + 1000,
        )
        # Match TP1 (partial TP) with live price: 69500
        self.tracker.update_with_live_prices(
            {"BTC/USDT": {"price": 69500.0, "bid": 69500.0, "ask": 69500.0, "event_ms": now_ms + 60000, "source": "mark_ws"}},
            now_ms=now_ms + 60000,
        )
        # Match TP2 (full exit) with live price: 70500
        self.tracker.update_with_live_prices(
            {"BTC/USDT": {"price": 70500.0, "bid": 70500.0, "ask": 70500.0, "event_ms": now_ms + 120000, "source": "mark_ws"}},
            now_ms=now_ms + 120000,
        )
        # Verify paper trade is settled with TP1
        with self.store._connect() as conn:
            trade = conn.execute("SELECT status, net_r FROM paper_trades WHERE symbol='BTC/USDT'").fetchone()
            self.assertEqual(trade["status"], "TP1")
            self.assertGreater(trade["net_r"], 0.0)

        # Resolve outcomes in feedback engine (after interval)
        resolve_time_ms = now_ms + 120000 + 15 * 60 * 1000 + 1000
        report = engine.resolve(now_ms=resolve_time_ms)
        self.assertEqual(report.get("inspected", 0), 0)
        self.assertEqual(report.get("complete", 0), 0)


if __name__ == "__main__":
    unittest.main()
