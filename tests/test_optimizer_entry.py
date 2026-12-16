import json
from types import SimpleNamespace as NS

import pandas as pd
import pytest

from learning.wave.optimizer.entry import (
    BAR,
    MINUTE,
    Case,
    find_trigger,
    freeze_levels,
    price_boundary,
    tick_price,
    zones,
)

T = 1735689600000


def tape(side="LONG", fine=False):
    d = 1 if side == "LONG" else -1
    context = {
        "timeframe": "15m",
        "cutoff": T,
        "atr": 0.5,
        "optimizer": {
            "version": 1,
            "trend_4h": 50 + 20 * d,
            "pivots": {"low": 99.8, "high": 100.2},
            "hvn": [100 + 2.5 * d],
            "zones": [
                [100 - d, 100 - d - 0.3, 100 - d + 0.3, "hvn"],
                [100 - 2 * d, 100 - 2 * d - 0.3, 100 - 2 * d + 0.3, "ema"],
            ],
        },
    }
    row = {
        "paper_trade_id": "trade",
        "exchange": "binance",
        "symbol": "BTC/USDT",
        "timeframe": "1m" if fine else "15m",
        "signal_time_ms": T,
        "signal_decided_at_ms": T + 2000,
        "fill_eligible_at_ms": T + 2000,
        "side": side,
        "wave_context_json": json.dumps(context),
        "entry_low": 99.7,
        "entry_high": 100.3,
        "planned_entry": 100.0,
        "entry_expiry_bars": 40 if fine else 8,
        "stop_loss": 100 - d,
        "take_profit_1": 100 + 2 * d,
        "take_profit_2": 100 + 3 * d,
        "decision_spread_bps": 2.0,
        "spread_bps_at_signal": 2.0,
        "funding_rate": 0.0,
        "funding_rate_mean": 0.0,
        "funding_interval_hours": 8.0,
        "next_funding_time_ms": None,
        "exchange_rules_json": '{"price_tick":0.01}',
        "time_stop_bars": 12,
        "time_stop_min_mfe_r": 0.3,
        "require_retest_confirmation": 1,
        "confirmation_max_bars": 2,
        "partial_tp_fraction": 0.5,
        "partial_tp_r": 0.8,
        "break_even_trigger_r": 1.0,
        "policy_version": "test",
    }
    iv = MINUTE if fine else BAR
    bars = [
        {
            "event_time_ms": T + iv * i,
            "open": 100 - 0.1 * d,
            "high": 100.4,
            "low": 99.6,
            "close": 100 + 0.1 * d,
            "volume": 10.0,
        }
        for i in range(60 if fine else 12)
    ]
    return Case(row, bars, iv)


@pytest.mark.parametrize("side,d", [("LONG", 1), ("SHORT", -1)])
def test_price_boundary_and_expiry(side, d):
    limit = price_boundary(side, 100 - 2 * d, 100 + 3.5 * d, 1.5, 0.0014)
    cost = 0.0014 * limit
    assert (d * (100 + 3.5 * d - limit) - cost) / (d * (limit - 100 + 2 * d) + cost) == pytest.approx(1.5)
    assert d * (limit - price_boundary(side, 100 - 2 * d, 100 + 3.5 * d, 1.5, 0.0014, 0.5, 0.8)) > 0
    assert tick_price(1.005, 0.01, d < 0) == (1.01 if d < 0 else 1.0)
    c = tape(side)
    assert len(zones(c.row)) == 3
    hit = find_trigger(c, zones(c.row)[0], "sweep")
    assert hit.index == 2 and hit.confirmed_ms == T + 2 * BAR
    c.row["fill_eligible_at_ms"] = T + 8 * BAR
    assert find_trigger(c, zones(c.row)[0], "retest") is None


@pytest.mark.parametrize("side,d", [("LONG", 1), ("SHORT", -1)])
def test_five_minute_then_one_minute_then_open(side, d):
    c = tape(side, True)
    z = zones(c.row)[0]
    assert find_trigger(c, z, "mtf-sweep") is None
    c.bars[10].update(high=101, low=99, close=100 + 0.5 * d)
    hit = find_trigger(c, z, "mtf-sweep")
    assert hit.index == 11 and hit.confirmed_ms == T + 11 * MINUTE
    c.bars[11]["high"] = 10000
    assert find_trigger(c, z, "mtf-sweep") == hit


def test_pivot_never_reads_forming_candle():
    frame = pd.DataFrame(
        {"low": [9, 8, 7, 8, 9, 1], "high": [11, 12, 13, 12, 11, 18]},
        index=pd.to_datetime([T + i * BAR for i in range(-5, 1)], unit="ms", utc=True),
    )
    snap = freeze_levels(NS(per_tf={}), NS(ohlcv={"15m": frame}), NS(), T, "15m")
    assert snap["pivots"] == {"low": 7, "high": 13}


def test_fresh_levels_from_real_ranking_do_not_move_registered_zone():
    from scoring.trade_planner import _select_retest_zone

    sig = NS(
        event_time_ms=T - 4 * BAR,
        ema20=99.0,
        ema50=98.0,
        ichimoku_kijun=98.0,
        vwap=99.0,
        volume_profile=None,
        donchian_breakout=1,
        breakout_level=99.0,
        trend_sub_score=70,
    )
    plan = NS(current_price=100.0, atr=1.0, entry_low=99.7, entry_high=100.1, side="LONG")
    stale = NS(event_time_ms=T, trend_sub_score=5)
    result = freeze_levels(NS(per_tf={"1h": sig, "4h": stale}), NS(ohlcv={}), plan, T, "15m")
    first = _select_retest_zone("LONG", 100.0, 1.0, {"1h": sig})
    assert first[0] == result["zones"][0][0] == 99.0
    assert result["zones"][1][0] == 98.0 and result["breakout_1h"] == 1
    assert "trend_4h" not in result and plan.entry_low == 99.7
