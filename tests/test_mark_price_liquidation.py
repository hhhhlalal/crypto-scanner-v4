"""Replay checks liquidation on mark-price candles; backfill stores them."""
import asyncio
import tempfile
from types import SimpleNamespace


from learning.labs.execution import ExecutionLab
from learning.execution.replay import (
    ExecutionScenario, POLICY_DEFAULTS, load_mark_paths, replay_execution,
)
from learning.sources.historical import HistoricalCollector
from learning.portfolio.perpetual_risk import mark_liquidation_check
from learning.store import LearningStore
from test_execution_replay import INTERVAL, START, bars_fixture, insert_plan, plan_fixture

POLICY = {**POLICY_DEFAULTS, "partial_tp_fraction": 0.0, "break_even_trigger_r": 0.0}
NOW = START + 4 * INTERVAL


def _mark(low, offset=0, high=None):
    t = START + offset * INTERVAL
    return {"event_time_ms": t, "open": 100.0, "high": high or 105.0, "low": low, "close": 100.0}


def _replay(mark_bars, leverage=40.0):
    return replay_execution(plan_fixture(), bars_fixture(), POLICY, ExecutionScenario(),
        now_ms=NOW, liquidation={"leverage": leverage, "maintenance_rate": 0.01,
                                 "mark_bars": mark_bars})


def test_check_finds_first_touch_and_refuses_gaps():
    bars = [_mark(99.0, 0), _mark(97.0, 1), _mark(96.0, 2)]
    hit = mark_liquidation_check("LONG", 97.5, bars, start_ms=START,
                                 end_ms=START + 2 * INTERVAL, interval_ms=INTERVAL)
    assert hit["status"] == "LIQUIDATED" and hit["liquidated_bar_ms"] == START + INTERVAL
    gap = mark_liquidation_check("LONG", 90.0, [bars[0], bars[2]], start_ms=START,
                                 end_ms=START + 2 * INTERVAL, interval_ms=INTERVAL)
    assert gap["status"] == "INCOMPLETE_MARK_DATA" and gap["missing_bar_ms"] == START + INTERVAL
    short = mark_liquidation_check("SHORT", 104.0, bars, start_ms=START,
                                   end_ms=START + 2 * INTERVAL, interval_ms=INTERVAL)
    assert short["status"] == "LIQUIDATED"


def test_mark_wick_turns_a_winner_into_lost_margin():
    base = replay_execution(plan_fixture(), bars_fixture(), POLICY, ExecutionScenario(), now_ms=NOW)
    assert base["plan_status"] == "TP1" and base["utility_r"] > 0
    # Last price never went below 99.3, but the mark wicked to 97 in bar 2.
    wick = [_mark(99.5, 0), _mark(99.4, 1), _mark(97.0, 2), _mark(103.0, 3)]
    row = _replay(wick)
    assert row["plan_status"] == "LIQUIDATED_MARK"
    assert row["mark_liquidation"]["guard_would_block"] is True
    margin = row["mark_liquidation"]["margin_usdt"]
    assert row["net_pnl_usdt"] < -margin
    assert row["utility_r"] < 0


def test_calm_mark_keeps_outcome_and_missing_mark_is_reported():
    base = replay_execution(plan_fixture(), bars_fixture(), POLICY, ExecutionScenario(), now_ms=NOW)
    calm = _replay([_mark(99.4, i) for i in range(4)])
    assert calm["mark_liquidation"]["status"] == "SAFE"
    assert calm["utility_r"] == base["utility_r"]
    missing = _replay([])
    assert missing["mark_liquidation"]["status"] == "INCOMPLETE_MARK_DATA"
    assert missing["utility_r"] == base["utility_r"]


def test_store_round_trip_and_lab_scenario():
    with tempfile.TemporaryDirectory() as tmp:
        store = LearningStore(tmp + "/lab.db")
        plan = plan_fixture()
        insert_plan(store, plan)
        store.append_bars("binance", "BTC/USDT", "15m", _frame(bars_fixture()))
        store.append_mark_price_bars("binance", "BTC/USDT", "15m",
            _frame([_mark(99.5, 0), _mark(99.4, 1), _mark(97.0, 2), _mark(103.0, 3)]))
        paths = load_mark_paths(store, [plan], NOW + INTERVAL)
        assert [bar["low"] for bar in paths[plan["paper_trade_id"]]] == [99.5, 99.4, 97.0, 103.0]
        config = SimpleNamespace(enabled=True, max_plans=10, requested_notional_usdt=100.0,
            max_snapshot_age_ms=300_000, book_walk_scenario=False,
            liquidation_leverage=40.0, maintenance_margin_rate_pct=1.0)
        learning = SimpleNamespace(strategy_version="test-strategy", fee_bps_per_side=4.0,
            slippage_bps_per_side=2.0, funding_bps_per_8h=1.0)
        lifecycle = SimpleNamespace(policy_version="test-policy")
        report = ExecutionLab(store, learning, lifecycle, config).run(now_ms=NOW + INTERVAL)
        scenario = report["scenarios"]["mark_liquidation"]
        assert scenario["mark_liquidations"] == 1
        assert scenario["version"].endswith(":mark-liquidation-v1:40x")
        assert report["scenarios"]["conservative"]["mark_liquidations"] == 0


def _frame(rows):
    import pandas as pd
    frame = pd.DataFrame(rows)
    frame.index = pd.to_datetime(frame.pop("event_time_ms"), unit="ms", utc=True)
    return frame


class _FakeExchange:
    id = "binance"

    def __init__(self):
        self.markets = {"BTC/USDT:USDT": {"swap": True, "base": "BTC", "quote": "USDT"}}
        self.calls = []

    async def load_markets(self):
        return self.markets

    async def fetch_mark_ohlcv(self, symbol, timeframe, since, limit):
        self.calls.append((symbol, timeframe, since))
        return [[START + i * INTERVAL, 100, 101, 99, 100, 0] for i in range(5)]


def test_backfill_keeps_only_closed_mark_bars():
    with tempfile.TemporaryDirectory() as tmp:
        store = LearningStore(tmp + "/mark.db")
        exchange = _FakeExchange()
        collector = SimpleNamespace(exchange=exchange, _limiter=asyncio.Semaphore(1))
        historical = HistoricalCollector(store, collector)
        until = START + 4 * INTERVAL + 1  # the fifth bar is still open
        result = asyncio.run(historical.collect(["BTC/USDT"], ["15m"], START, until,
                                                include_funding=False, include_mark_price=True))
        assert result.completed_mark_series == 1 and result.inserted_mark_bars == 4
        stored = store.load_mark_price_bars("binance", "BTC/USDT:USDT", "15m", START, until)
        assert len(stored) == 4
        assert exchange.calls[0][0] == "BTC/USDT:USDT"
