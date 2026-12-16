"""Replay and labels use real funding settlements when the history covers them."""
import tempfile

import pandas as pd
import pytest

from learning.storage.datasets import realized_funding_between
from learning.backtest import CostModel
from learning.execution.replay import (
    ExecutionScenario, POLICY_DEFAULTS, funding_lookup_for, replay_execution, summarize,
)
from learning.evaluation.outcome_analyzer import enrich_plan_outcomes
from learning.store import LearningStore
from test_execution_replay import INTERVAL, START, bars_fixture, plan_fixture

HOUR = 3_600_000
POLICY = {**POLICY_DEFAULTS, "partial_tp_fraction": 0.0, "break_even_trigger_r": 0.0}
NOW = START + 4 * INTERVAL


@pytest.fixture
def store():
    with tempfile.TemporaryDirectory() as tmp:
        yield LearningStore(tmp + "/funding.db")


def _settle(store, times, rate):
    store.append_funding_rates("binance", "BTC/USDT:USDT",
        [{"funding_time_ms": t, "funding_rate": rate} for t in times])


def test_history_that_stops_early_is_not_a_full_sum(store):
    _settle(store, [8 * HOUR, 16 * HOUR], 0.001)
    assert realized_funding_between(store, "binance", "BTC/USDT", 0, 20 * HOUR, 8) == pytest.approx(0.002)
    # Trade held to 40h, but settlements stop at 16h: unknown, not 0.002.
    assert realized_funding_between(store, "binance", "BTC/USDT", 0, 40 * HOUR, 8) is None
    _settle(store, [24 * HOUR, 32 * HOUR, 40 * HOUR], 0.001)
    assert realized_funding_between(store, "binance", "BTC/USDT", 0, 40 * HOUR, 8) == pytest.approx(0.005)


def test_replay_uses_settlements_in_the_simulated_window(store):
    plan = {**plan_fixture(), "funding_rate": None, "funding_interval_hours": 1}
    flat = replay_execution(plan, bars_fixture(), POLICY, ExecutionScenario(), now_ms=NOW)
    assert flat["funding_source"] == "flat_fallback"
    # Hourly settlements of 0.5% across the window: a long pays them.
    _settle(store, [START + i * HOUR // 4 for i in range(-4, 12)], 0.005)
    real = replay_execution(plan, bars_fixture(), POLICY, ExecutionScenario(), now_ms=NOW,
                            funding_lookup=funding_lookup_for(store))
    assert real["funding_source"] == "realized_settlements"
    expected = realized_funding_between(store, "binance", "BTC/USDT", real["fill_time_ms"],
                                        real["outcome_time_ms"] + INTERVAL, 1) * 100
    assert real["funding_cost_pct"] == pytest.approx(expected)
    assert real["utility_r"] < flat["utility_r"]
    assert summarize([real])["funding_sources"]["realized_settlements"] == 1


def test_lookup_without_coverage_keeps_signal_estimate(store):
    plan = {**plan_fixture(), "funding_rate": 0.0001}
    row = replay_execution(plan, bars_fixture(), POLICY, ExecutionScenario(), now_ms=NOW,
                           funding_lookup=funding_lookup_for(store))
    assert row["funding_source"] == "signal_snapshot_estimate"


def test_labels_show_where_funding_came_from():
    base = {"plan_status": "TP1", "entry_price": 100.0, "actual_entry_price": 100.0,
            "stop_loss": 98.0, "take_profit_1": 104.0, "timeframe": "1h", "side": "LONG",
            "event_time_ms": 0, "fill_time_ms": 0, "outcome_time_ms": 8 * HOUR,
            "funding_exit_time_ms": 9 * HOUR, "plan_r_multiple": 2.0}
    frame = pd.DataFrame([
        {**base, "realized_funding_rate_sum_long": 0.002},
        {**base, "funding_rate": 0.0001},
        base,
    ])
    enriched = enrich_plan_outcomes(frame, CostModel())
    assert list(enriched["funding_source"]) == [
        "realized_settlements", "signal_snapshot_estimate", "flat_fallback"]
    assert enriched["cost_r"].iloc[0] > enriched["cost_r"].iloc[2]


def test_paper_trade_funding_needs_coverage_at_exit(store):
    from types import SimpleNamespace
    from learning.tracking.candle_evaluation import realized_funding_sum
    tracker = SimpleNamespace(store=store)
    trade = {"exchange": "binance", "symbol": "BTC/USDT:USDT", "funding_interval_hours": 8}
    _settle(store, [8 * HOUR, 16 * HOUR], 0.001)
    assert realized_funding_sum(tracker, trade, 0, 20 * HOUR) == pytest.approx(0.002)
    assert realized_funding_sum(tracker, trade, 0, 40 * HOUR) is None


def test_real_funding_and_mark_liquidation_work_together(store):
    _settle(store, [START + i * HOUR // 4 for i in range(-4, 12)], 0.005)
    plan = {**plan_fixture(), "funding_rate": None, "funding_interval_hours": 1}
    safe_marks = [{"event_time_ms": START + i * INTERVAL, "open": 100.0, "high": 105.0,
                   "low": 99.0, "close": 100.0} for i in range(4)]
    row = replay_execution(plan, bars_fixture(), POLICY, ExecutionScenario(), now_ms=NOW,
                           funding_lookup=funding_lookup_for(store),
                           liquidation={"leverage": 5.0, "maintenance_rate": 0.01,
                                        "mark_bars": safe_marks})
    assert row["funding_source"] == "realized_settlements"
    assert row["plan_status"] != "LIQUIDATED_MARK"
    report = summarize([row])
    assert report["funding_sources"]["realized_settlements"] == 1
    assert report["mark_liquidations"] == 0
