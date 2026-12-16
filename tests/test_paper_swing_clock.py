"""Offline SWING scanner: raw trigger age is not the age of a cached frame."""

from types import SimpleNamespace as Obj

import pandas as pd
import pytest

from config import DATA_QUALITY
from learning.tracking import signal_clock
from tests.test_p05_partial_quantity import NOW, _tracker, _trade
from tests.test_p07b_decision_funnel import SYMBOL, _rows, _swing

IV = 900_000
GRACE = DATA_QUALITY.candle_close_grace_ms


def register(tmp_path, monkeypatch, cutoff, decision, close=NOW):
    tracker = _tracker(tmp_path, .5)
    monkeypatch.setattr("learning.tracking.setup_registration._now_ms", lambda: decision)
    ta = Obj(as_of_ms=NOW, per_tf={"15m": Obj(event_time_ms=close - IV)} if close else {})
    out = tracker.register_setups(exchange="binance", setups=[_swing()],
        ta_by_symbol={SYMBOL: ta}, universe={SYMBOL: Obj(as_of_ms=cutoff)},
        timeframe="15m", strategy_version="swing-v1")
    assert out["registered"] == 1
    return tracker


@pytest.mark.parametrize("cutoff,decision,close,status", [
    (NOW+GRACE, NOW+706_000, NOW, "current"),
    (NOW+800_000, NOW+IV+GRACE, NOW, "advanced_during_scan"),
    (NOW+IV+GRACE, NOW+IV+61_000, NOW, "behind_at_cutoff"),
    (NOW+GRACE, NOW+706_000, None, "missing_frame"),
    (NOW+GRACE-1, NOW+706_000, NOW, "not_closed_at_cutoff"),
])
def test_slow_scan_separates_bar_freshness_from_300s_label(
        tmp_path, monkeypatch, cutoff, decision, close, status):
    tracker = register(tmp_path, monkeypatch, cutoff, decision, close)
    row, = _rows(tracker)
    assert row["clock_status"] == "stale"
    assert row["signal_age_ms"] == decision - NOW
    assert row["swing_cutoff_ms"] == cutoff
    assert row["swing_close_ms"] == close
    assert row["swing_bar_status"] == status
    with tracker.store._connect() as conn:
        mode, = signal_clock.coverage(conn)["modes"].values()
    assert mode["swing_bar"] == {status: 1}


def bars(tracker, count):
    frame = pd.DataFrame([[99.5, 101., 99., 100.5, 10.]] * count,
        index=pd.to_datetime([NOW+i*IV for i in range(count)], unit="ms", utc=True),
        columns=["open", "high", "low", "close", "volume"])
    tracker.store.append_bars("binance", SYMBOL, "15m", frame)
    tracker.update_active(now_ms=NOW + count*IV + GRACE)
    return _trade(tracker)[0]


@pytest.mark.parametrize("delay", [706_000, IV+1])
def test_no_candle_touch_or_fill_before_swing_decision(tmp_path, monkeypatch, delay):
    tracker = register(tmp_path, monkeypatch, NOW+GRACE, NOW+delay)
    skipped = (delay + IV-1)//IV
    first = bars(tracker, skipped)
    assert first["fill_time_ms"] is None and first["entry_touch_time_ms"] is None
    assert first["fill_eligible_at_ms"] == NOW + delay
    assert first["signal_time_ms"] == NOW
    later = bars(tracker, skipped+1)
    assert later["entry_touch_time_ms"] == NOW + skipped*IV
    assert later["fill_time_ms"] == NOW + (skipped+1)*IV


def test_elapsed_entry_window_is_not_renewed(tmp_path, monkeypatch):
    tracker = register(tmp_path, monkeypatch, NOW+GRACE, NOW+100*IV)
    n = _trade(tracker)[0]["entry_expiry_bars"]
    result = bars(tracker, n)
    assert result["status"] == "NO_FILL_EXPIRED"
    assert result["fill_time_ms"] is None


def test_no_retroactive_change_to_legacy_trade_without_cutoff(tmp_path, monkeypatch):
    tracker = register(tmp_path, monkeypatch, None, NOW+2*IV)
    assert bars(tracker, 1)["fill_time_ms"] == NOW+IV
