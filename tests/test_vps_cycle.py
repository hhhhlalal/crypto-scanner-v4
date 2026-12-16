"""Clock, recovery and side telemetry must leave the scanner's choices alone."""

import asyncio
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, Mock

import pandas as pd
import pytest

import data_collector.universe as module
import scanner.core as scanner_core
from learning.tracking.recovery import PaperRecovery
from tests.test_a2_hybrid_scalp_registration import _run, _scanner
from tests.test_p05_partial_quantity import _tracker, _trade
from tests.test_paper_clock_sync import use
from tests.test_paper_side_mirror import DerivativesSignal, MultiFactorScorer, _trend
from tests.test_paper_swing_clock import GRACE, IV, NOW, SYMBOL, register


def test_local_step_between_refreshes_invalidates_cached_offset(monkeypatch):
    c = use(monkeypatch, skew=2500)
    first = asyncio.run(module.get_server_time_ms(c))
    c.wall_adjustment = 10_000
    second = asyncio.run(module.get_server_time_ms(c))
    assert c.calls == 2
    assert second - first == c.elapsed
    assert c._server_time_sample["reason"] == "accepted"
    assert c._server_time_sample["offset_ms"] == -7500


@pytest.mark.parametrize(
    "elapsed,jump,reason",
    [
        (2100, 0, "high_rtt"),
        (120, 2000, "wall_step"),
        (90, 0, "accepted"),
    ],
)
def test_sample_reason_and_limiter_are_independent(monkeypatch, elapsed, jump, reason):
    c = use(monkeypatch, queue=50_294, elapsed=elapsed, jump=jump)
    asyncio.run(module.get_server_time_ms(c))
    assert c._server_time_sample["reason"] == reason
    assert c._server_time_sample["queue_ms"] == 50_294
    module.log.warning.assert_not_called()


def test_one_hole_three_checks_and_only_one_repair_lease(tmp_path, monkeypatch):
    tracker = register(tmp_path, monkeypatch, NOW + GRACE, NOW + 700_000)
    recovery = PaperRecovery(tracker)
    start = NOW + 2 * IV + GRACE
    frame = pd.DataFrame(
        [[90.0, 91.0, 89.0, 90.0, 5.0]],
        columns=["open", "high", "low", "close", "volume"],
        index=pd.to_datetime([NOW + IV], unit="ms", utc=True),
    )
    tracker.store.append_bars("binance", SYMBOL, "15m", frame)
    for index in range(3):
        check = tracker.update_active(now_ms=start + index, collection_cutoff_ms=start)
        assert check["gap_detail"] == {"internal": 1, "tail": 0, "new": int(index == 0), "recovered": 0}
        assert len(recovery.requests("binance", start + index)) == int(index == 0)
    assert _trade(tracker)[0]["data_gap_repair_attempts"] == 3
    frame.index = pd.to_datetime([NOW], unit="ms", utc=True)
    tracker.store.append_bars("binance", SYMBOL, "15m", frame)
    resolved = tracker.update_active(now_ms=start + 4, collection_cutoff_ms=start)
    assert resolved["gap_detail"]["recovered"] == 1
    assert tracker.update_active(now_ms=start + 5)["gap_detail"]["recovered"] == 0


def test_cycle_prints_clock_evidence_and_explains_repair(tmp_path, monkeypatch):
    scanner = _scanner(_tracker(tmp_path, 0.5), [])
    scanner.collector._server_time_sample = {"accepted": False, "reason": "high_rtt", "rtt_ms": 3300}
    log = Mock()
    monkeypatch.setattr(scanner_core, "log", log)
    _run(monkeypatch, scanner, trading_mode="HYBRID")
    logged = str(log.info.call_args_list)
    assert "high_rtt" in logged and "registered_bar_status" in logged and "gap_detail" in logged


@pytest.mark.parametrize("direction,side", [(1, "LONG"), (-1, "SHORT")])
def test_wave_gate_diagnostics_use_existing_predicates(direction, side):
    scorer = MultiFactorScorer(ml_predictor=Obj(is_ready=False))
    ta = _trend(direction)

    def score():
        return scorer.score_symbol(
            ta.symbol, ta, DerivativesSignal(), 50.0, current_price=100 + 3 * direction
        )

    ok = score()
    assert ok.trade_plan.side == side and ok.wave_gate == side + ".plan"
    ta.confluence_ratio = 0.0
    assert score().wave_gate == side + ".confluence"
    ta.confluence_ratio = 1.0
    ta.volume_direction = "NEUTRAL"
    assert score().wave_gate == side + ".volume_direction"


def test_scalp_funnel_counts_dropped_tide_and_ripple_without_reordering(monkeypatch):
    scanner = scanner_core.ScannerCore.__new__(scanner_core.ScannerCore)
    scanner.collector = Obj(fetch_fine_timeframes=AsyncMock(return_value={}))
    monkeypatch.setattr(scanner_core, "determine_tide", lambda ta: ta.tide)
    monkeypatch.setattr(
        scanner_core,
        "SCALP",
        Obj(
            enabled=True,
            tide_timeframe="1h",
            fine_timeframes=["1m"],
            max_tide_candidates=2,
            top_signals_count=1,
        ),
    )

    def evaluate(symbol, ta, frames):
        return Obj(symbol=symbol, ripple_confirmed=symbol == "B", wave_screens_confirmed=[1])

    monkeypatch.setattr(scanner_core, "evaluate_scalp_signal", evaluate)
    ta = {
        s: Obj(tide=direction, per_tf={})
        for s, direction in zip("ABC", ["BULLISH", "BEARISH", "BULLISH"])
    }
    result = asyncio.run(scanner._run_scalp_pass(ta, {}))
    assert [s.symbol for s in result] == ["B"]
    assert scanner.last_scalp_funnel == {
        "LONG.tide": 2,
        "LONG.scanned": 1,
        "LONG.no_ripple": 1,
        "SHORT.tide": 1,
        "SHORT.scanned": 1,
        "SHORT.confirmed": 1,
    }


def test_mirrored_wave_population_keeps_both_sides_through_two_caps(monkeypatch):
    """A lower rank among near-ties cannot produce zero candidates before the cap."""
    from collections import Counter
    from dataclasses import replace

    from data_collector.models import SymbolMarketData

    monkeypatch.setattr(
        scanner_core, "KRONOS_FEATURES", replace(scanner_core.KRONOS_FEATURES, enabled=False)
    )
    monkeypatch.setattr(
        scanner_core, "SCANNER", replace(scanner_core.SCANNER, direction_reserve_ratio=0.35)
    )
    monkeypatch.setattr(
        scanner_core, "LIQUIDITY", replace(scanner_core.LIQUIDITY, max_candidates=24, top_setups_count=10)
    )
    scanner = _scanner(Obj(store=None), [])
    scanner.learning = None
    del scanner._finalize_trade_setups
    scanner.scorer = MultiFactorScorer(ml_predictor=Obj(is_ready=False))
    scanner.economic_predictor = Obj(annotate=lambda score: score)
    directions = {f"X{i:04d}/USDT": 1 if i % 2 == 0 else -1 for i in range(700)}
    universe = {
        s: SymbolMarketData(symbol=s, last_price=100 + 3 * d, as_of_ms=NOW) for s, d in directions.items()
    }
    ta = {s: _trend(d) for s, d in directions.items()}
    for symbol, features in ta.items():
        features.symbol = symbol

    async def derivatives(symbols):
        return {
            s: dict(
                funding_rate=directions[s] * 0.0001,
                funding_rate_mean=directions[s] * 0.0001,
                funding_interval_hours=8,
                next_funding_time_ms=NOW + 3600000,
            )
            for s in symbols
        }

    scanner._compute_ta_pool = AsyncMock(return_value=ta)
    scanner.collector.fetch_universe = AsyncMock(return_value=universe)
    scanner.collector.fetch_derivatives = derivatives
    scanner.collector.fetch_order_books = AsyncMock(return_value={})
    scanner.collector.fetch_taker_volume_flows = AsyncMock(
        return_value={s: Obj(buy_pressure_pct=50 + 20 * d) for s, d in directions.items()}
    )
    cycle = asyncio.run(scanner.run_cycle(list(universe), record_learning=False))
    assert cycle.symbols_scanned == 700 and cycle.symbols_failed == 0
    assert Counter(x.wave_gate for x in cycle.scores.values()) == {"LONG.plan": 350, "SHORT.plan": 350}
    books = scanner.last_book_funnel
    assert sum(books.values()) == 24 and min(books["LONG.actionable"], books["SHORT.actionable"]) >= 8
    selected = Counter(s.trade_plan.side for s in cycle.trade_setups)
    assert len(cycle.trade_setups) == 10 and min(selected["LONG"], selected["SHORT"]) >= 3
