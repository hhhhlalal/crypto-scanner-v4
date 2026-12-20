import copy
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from learning.labs.execution import ExecutionLab
from learning.execution.replay import (
    ExecutionScenario, POLICY_DEFAULTS, replay_execution,
)
from learning.store import LearningStore


START = 1_700_000_100_000
INTERVAL = 900_000


def plan_fixture(trade_id="exec-test", start=START):
    return {"paper_trade_id": trade_id, "exchange": "binance", "symbol": "BTC/USDT",
        "timeframe": "15m", "signal_time_ms": start, "strategy_version": "test-strategy",
        "policy_version": "test-policy", "tracking_horizon_bars": 4,
        **{k: v for k, v in POLICY_DEFAULTS.items() if k not in {"entry_confirmation_mode", "take_profit_r_cap"}},
        "side": "LONG", "entry_low": 99.0, "entry_high": 101.0,
        "planned_entry": 100.0, "stop_loss": 98.0, "take_profit_1": 104.0,
        "created_at_ms": start, "updated_at_ms": start,
        "order_book_observed_at_ms": start - 100, "spread_bps_at_signal": 2.0,
        "ask_depth_notional_at_signal": 100_000.0, "bid_depth_notional_at_signal": 100_000.0,
        "exchange_rules_json": json.dumps({"quantity_step": 0.001, "price_tick": 0.01,
            "min_notional": 5.0, "source": "test"}), "funding_rate": 0.0,
        "status": "WAIT_ENTRY"}


def bars_fixture(start=START):
    values = [(99.5, 100.5, 99.3, 100.0), (100.2, 101, 99.5, 100.5),
              (100.5, 104.5, 100, 104), (104, 105, 103, 104)]
    return [{"event_time_ms": start+i*INTERVAL, "open": o, "high": h,
             "low": l, "close": c, "volume": 1000} for i, (o,h,l,c) in enumerate(values)]


def insert_plan(store, plan):
    with store._connect() as conn:
        conn.execute(f"INSERT INTO paper_trades ({','.join(plan)}) VALUES ({','.join('?' for _ in plan)})", list(plan.values()))


class ExecutionReplayTests(unittest.TestCase):
    def setUp(self):
        self.plan = plan_fixture()
        self.bars = bars_fixture()
        self.policy = {**POLICY_DEFAULTS, "partial_tp_fraction": 0.0, "break_even_trigger_r": 0.0}
        self.scenario = ExecutionScenario()

    def replay(self, **kwargs):
        return replay_execution(kwargs.get("plan", self.plan), kwargs.get("bars", self.bars),
            self.policy, kwargs.get("scenario", self.scenario),
            now_ms=kwargs.get("now_ms", START + 4*INTERVAL))

    def test_wave_replay_cannot_use_a_candle_overlapping_decision(self):
        plan = {**self.plan, "strategy_type": "WAVE", "fill_eligible_at_ms": START+1}
        row = self.replay(plan=plan)
        self.assertEqual(row["confirmation_time_ms"], START + 2*INTERVAL)
        self.assertEqual(row["fill_time_ms"], START + 2*INTERVAL)

    def test_adaptive_replay_uses_registered_trigger_not_the_configured_floor(self):
        self.policy = {**POLICY_DEFAULTS, "policy_version": "rr-adaptive-exit-v1",
                       "min_net_risk_reward": 1.2, "break_even_trigger_r": 0}
        plan = {**self.plan, "policy_version": "rr-adaptive-exit-v1", "partial_tp_r": 1.4}
        adaptive = self.replay(plan=plan)
        self.assertTrue(adaptive["terminal"])
        self.policy["policy_version"] = "confirmed-partial-v1"
        fixed = self.replay(plan=plan)
        self.assertGreater(adaptive["utility_r"], fixed["utility_r"])
        self.policy["policy_version"] = "rr-adaptive-exit-v1"
        invalid = self.replay(plan={**plan, "partial_tp_r": None})
        self.assertFalse(invalid["terminal"])
        self.assertIsNone(invalid["utility_r"])

    def test_entry_is_next_open_and_adverse_tick(self):
        row = self.replay()
        self.assertTrue(row["terminal"])
        self.assertEqual(row["fill_time_ms"], START+INTERVAL)
        self.assertGreater(row["actual_entry_price"], self.bars[1]["open"])
        self.assertAlmostEqual(row["actual_entry_price"] * 100, round(row["actual_entry_price"] * 100))
        self.assertLess(row["net_pnl_usdt"], 4.0)

    def test_observed_outcome_and_post_confirmation_book_are_not_inputs(self):
        changed = {**self.plan, "gross_r": -100, "status": "SL", "exit_price": 1,
                   "fill_audit_ask_depth_notional": 1, "fill_audit_spread_bps": 5000,
                   "realized_funding_rate_sum_long": 9999}
        self.assertEqual(self.replay(), self.replay(plan=changed))

    def test_future_and_stale_book_fail_closed(self):
        for observed, reason in [(START+1, "future_snapshot"), (START-400_000, "stale_snapshot"), (None, "missing_timestamp")]:
            row = self.replay(plan={**self.plan, "order_book_observed_at_ms": observed})
            self.assertEqual(row["book_quality"], reason)
            self.assertFalse(row["terminal"])
            self.assertIsNone(row["utility_r"])

    def test_depth_partial_and_exchange_rejection(self):
        row = self.replay(plan={**self.plan, "ask_depth_notional_at_signal": 2000.0})
        self.assertTrue(row["filled"])
        self.assertLess(row["fill_fraction"], 0.21)
        row = self.replay(plan={**self.plan, "ask_depth_notional_at_signal": 1.0})
        self.assertEqual(row["plan_status"], "EXECUTION_REJECTED")
        self.assertEqual(row["utility_r"], 0.0)

    def test_latency_waits_for_observable_bar_and_open_candle_is_ignored(self):
        scenario = replace(self.scenario, latency_bars=1)
        row = self.replay(scenario=scenario, now_ms=START+2*INTERVAL)
        self.assertEqual(row["plan_status"], "WAIT_EXECUTION")
        original = self.replay(now_ms=START+2*INTERVAL)
        bars = copy.deepcopy(self.bars)
        bars[2].update(high=1000, low=1)
        self.assertEqual(original, self.replay(bars=bars, now_ms=START+2*INTERVAL))

    def test_gap_stop_loses_more_than_one_r(self):
        bars = copy.deepcopy(self.bars)
        bars[2].update(open=95, high=96, low=94, close=95)
        row = self.replay(bars=bars)
        self.assertEqual(row["plan_status"], "SL_GAP")
        self.assertEqual(row["exit_price"], 95)
        self.assertLess(row["net_r_after_fill"], -2)

    def test_short_slippage_and_gap_are_symmetric(self):
        plan = {**self.plan, "side": "SHORT", "stop_loss": 102, "take_profit_1": 96}
        bars = [{**bar, "open": 200-bar["open"], "high": 200-bar["low"],
                 "low": 200-bar["high"], "close": 200-bar["close"]} for bar in self.bars]
        row = self.replay(plan=plan, bars=bars)
        self.assertTrue(row["filled"])
        self.assertLess(row["actual_entry_price"], bars[1]["open"])

    def test_data_gap_is_not_zero_return(self):
        row = self.replay(bars=self.bars[:1]+self.bars[2:])
        self.assertEqual(row["plan_status"], "DATA_GAP")
        self.assertIsNone(row["utility_r"])

    def test_scenario_versions_and_invalid_inputs(self):
        self.assertNotEqual(self.scenario.version, replace(self.scenario, latency_bars=1).version)
        for updates in ({"participation_pct": 0}, {"fee_bps_per_side": float("nan")}, {"latency_bars": 0.5}):
            with self.assertRaises(ValueError):
                replace(self.scenario, **updates)

    def test_lab_uses_bounded_real_loader_and_never_changes_paper(self):
        with tempfile.TemporaryDirectory() as directory:
            store = LearningStore(str(Path(directory)/"test.db"))
            insert_plan(store, self.plan)
            insert_plan(store, {**self.plan, "paper_trade_id": "other", "strategy_version": "other"})
            with store._connect() as conn:
                before = [tuple(row) for row in conn.execute("SELECT * FROM paper_trades ORDER BY paper_trade_id")]
            learning = SimpleNamespace(strategy_version="test-strategy", fee_bps_per_side=4,
                                       slippage_bps_per_side=2, funding_bps_per_8h=1)
            config = SimpleNamespace(enabled=True, max_plans=1, requested_notional_usdt=100,
                                     max_snapshot_age_ms=300000)
            report = ExecutionLab(store, learning, SimpleNamespace(policy_version="test-policy"), config).run(limit=9999)
            self.assertEqual(report["plans"], 1)
            self.assertEqual(report["max_plans"], 1)
            json.dumps(report, allow_nan=False)
            store.initialize()
            with store._connect() as conn:
                after = [tuple(row) for row in conn.execute("SELECT * FROM paper_trades ORDER BY paper_trade_id")]
            self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()


class BookWalkReplayTests(unittest.TestCase):
    LADDER = {"best_bid": 99.99, "best_ask": 100.01,
              "ask_levels": [[100.01, 0.2], [100.05, 0.5], [100.20, 5.0]],
              "bid_levels": [[99.99, 0.2], [99.95, 0.5], [99.80, 5.0]]}

    def setUp(self):
        self.plan = {**plan_fixture(), "depth_ladder_json": json.dumps(self.LADDER)}
        self.bars = bars_fixture()
        self.policy = {**POLICY_DEFAULTS, "partial_tp_fraction": 0.0, "break_even_trigger_r": 0.0}

    def replay(self, plan=None, scenario=None, fill_model="flat"):
        return replay_execution(plan or self.plan, self.bars, self.policy,
            scenario or ExecutionScenario(), now_ms=START + 4*INTERVAL, fill_model=fill_model)

    def test_flat_model_is_unchanged_by_ladder(self):
        plain = replay_execution(plan_fixture(), self.bars, self.policy, ExecutionScenario(),
                                 now_ms=START + 4*INTERVAL)
        self.assertEqual(plain, self.replay())

    def test_book_walk_charges_more_for_bigger_orders(self):
        small = self.replay(scenario=ExecutionScenario(notional_usdt=10.0), fill_model="book_walk")
        large = self.replay(scenario=ExecutionScenario(notional_usdt=60.0), fill_model="book_walk")
        self.assertTrue(small["terminal"] and large["terminal"])
        self.assertGreater(large["entry_slippage_bps"], small["entry_slippage_bps"])
        self.assertGreater(large["actual_entry_price"], small["actual_entry_price"] - 1e-12)
        self.assertTrue(large["scenario_version"].endswith(":book-walk-v1"))
        self.assertEqual(large["fill_model"], "book_walk")

    def test_book_walk_without_ladder_or_depth_fails_closed(self):
        row = self.replay(plan=plan_fixture(), fill_model="book_walk")
        self.assertEqual(row["book_quality"], "missing_depth_ladder")
        self.assertFalse(row["terminal"])
        row = self.replay(scenario=ExecutionScenario(notional_usdt=5000.0), fill_model="book_walk")
        self.assertEqual(row["book_quality"], "insufficient_depth_ladder")

    def test_unknown_fill_model_raises(self):
        with self.assertRaises(ValueError):
            self.replay(fill_model="close")
