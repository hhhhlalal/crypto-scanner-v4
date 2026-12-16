"""P0.7: the newest 1m/5m candle the scalp screens used is recorded (scalp-clock-v2)."""

import pandas as pd
import pytest

from learning.tracking import signal_clock
from scanner.scalp_engine import ScalpSignal, newest_candle_closes
from tests.test_p05_partial_quantity import NOW, _tracker
from tests.test_p07_scalp_clocks import _register, _rows, _signal

M1, M5 = 60_000, 300_000


def _frame(last_open_ms, step_ms, bars=5):
    index = pd.to_datetime([last_open_ms - step_ms * i for i in reversed(range(bars))],
                           unit="ms", utc=True)
    return pd.DataFrame({"open": 1., "high": 1., "low": 1., "close": 1., "volume": 1.}, index=index)


def test_closes_are_open_time_plus_timeframe():
    closes = newest_candle_closes({"1m": _frame(NOW - M1, M1), "5m": _frame(NOW - M5, M5),
                                   "15m": _frame(NOW - 900_000, 900_000), "1h": pd.DataFrame()})
    assert closes == {"1m": NOW, "5m": NOW, "15m": NOW}
    assert ScalpSignal(symbol="X", tide="BULLISH", rsi=None).candle_close_ms == {}


@pytest.mark.parametrize("delay_ms,status", [
    (0, "fresh"), (299_000, "fresh"), (300_000, "stale"), (720_000, "stale"), (-1_000, "future"),
])
def test_fine_age_counts_from_the_newer_of_1m_and_5m(delay_ms, status):
    sig = _signal()
    sig.candle_close_ms = {"1m": NOW, "5m": NOW - 4 * M1, "1h": NOW - 3_600_000}
    fine = signal_clock.fine_clock(sig, NOW + delay_ms)
    assert fine == {"fine_1m_close_ms": NOW, "fine_5m_close_ms": NOW - 4 * M1,
                    "fine_age_ms": delay_ms, "fine_clock_status": status}


def test_signal_without_fine_frames_is_named_missing():
    fine = signal_clock.fine_clock(_signal(), NOW)
    assert fine["fine_clock_status"] == "missing" and fine["fine_age_ms"] is None
    only_5m = _signal()
    only_5m.candle_close_ms = {"5m": NOW - M5}
    assert signal_clock.fine_clock(only_5m, NOW)["fine_age_ms"] == M5


@pytest.mark.parametrize("delay_ms,status", [(0, "fresh"), (299_000, "fresh"),
                                             (300_000, "stale"), (720_000, "stale")])
def test_registration_stores_the_fine_clock_beside_the_feature_clock(tmp_path, delay_ms, status):
    tracker = _tracker(tmp_path, 0.5)
    sig = _signal()
    sig.candle_close_ms = {"1m": NOW, "5m": NOW}
    out = _register(tracker, NOW + delay_ms, signals=[sig])
    assert out["registered"] == 1
    trade = _rows(tracker, "SELECT * FROM paper_trades")[0]
    # The entry window and the intent still count from the trigger candle.
    assert trade["signal_time_ms"] == trade["feature_available_at_ms"] == NOW
    assert (trade["fine_1m_close_ms"], trade["fine_5m_close_ms"]) == (NOW, NOW)
    assert (trade["fine_age_ms"], trade["fine_clock_status"]) == (delay_ms, status)
    log = _rows(tracker, "SELECT * FROM paper_signal_decisions")
    assert [(r["fine_age_ms"], r["fine_clock_status"]) for r in log] == [(delay_ms, status)]
    with tracker.store._connect() as conn:
        report = signal_clock.coverage(conn)
    assert report["fine_clock_version"] == signal_clock.FINE_CLOCK_VERSION
    (mode,) = report["modes"].values()
    assert mode["fine_clock"] == {status: 1}


def test_old_signal_shape_registers_with_fine_clock_missing(tmp_path):
    tracker = _tracker(tmp_path, 0.5)
    assert _register(tracker, NOW)["registered"] == 1
    trade = _rows(tracker, "SELECT * FROM paper_trades")[0]
    assert trade["fine_clock_status"] == "missing" and trade["fine_1m_close_ms"] is None
