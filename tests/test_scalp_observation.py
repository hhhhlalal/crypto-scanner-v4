from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
import pytest

from learning.research.scalp_observation import observe_scalp
from learning.scalp_replay import register_replay_setup
from ops.research_capture import captured_opportunity
from scanner.scalp_engine import ScalpRSISnapshot, ScalpSignal, ScalpTradePlan
from tests.test_p05_partial_quantity import _tracker
from tests.test_p9_portfolio_replay import STAMP, setup
from tests.test_research_capture import CaptureHarness, check_arrival_integrity


def _frames():
    return {key: pd.DataFrame(dict(open=100., high=101., low=99., close=100., volume=5.),
                              index=pd.to_datetime([STAMP - ms], unit="ms", utc=True))
            for key, ms in (("1m", 60000), ("5m", 300000), ("1h", 3600000))}


def test_capture_exact_scanner_plan_and_distinct_clocks(tmp_path):
    original = setup()
    sym = original["symbol"]
    frames = _frames()
    hour = SimpleNamespace(event_time_ms=STAMP - 3600000, adx=35., bb_bandwidth_pctile=50.)
    ta = SimpleNamespace(as_of_ms=STAMP, per_tf={"1h": hour}, trend_score=80.)
    signal = ScalpSignal(sym, "BULLISH", ScalpRSISnapshot(), ripple_confirmed=True,
                         trade_plan=ScalpTradePlan(**original["plan"]))
    with patch("learning.research.scalp_observation.evaluate_scalp_signal", return_value=signal) as evaluate:
        item = observe_scalp(sym, ta, frames, STAMP + 10, STAMP + 30)
        evaluate.assert_called_once_with(sym, ta, frames)
    bundle = SimpleNamespace(ohlcv=frames, execution_rules=original["metadata"]["execution_rules"],
                             max_leverage=20, funding_rate=0., funding_rate_mean=0.,
                             funding_interval_hours=8, next_funding_time_ms=None, mark_price_source_ms=STAMP)
    captured = captured_opportunity(item, bundle, None, STAMP + 35)
    assert captured["method"] == "scalp_rsi" and captured["status"] == "accepted"
    tracker = _tracker(tmp_path, .5)
    register_replay_setup(tracker, captured)
    with tracker.store._connect() as conn:
        row = conn.execute("SELECT * FROM paper_trades").fetchone()
        assert row["planned_entry"] == signal.trade_plan.entry
        assert row["fine_data_cutoff_ms"] == STAMP + 10
        assert row["signal_time_ms"] == row["fine_1m_close_ms"] == STAMP
        assert row["signal_decided_at_ms"] == STAMP + 35


def test_future_candle_not_sent_to_scorer():
    with patch("learning.research.scalp_observation.evaluate_scalp_signal") as evaluate:
        item = observe_scalp("BTC/USDT", SimpleNamespace(as_of_ms=STAMP-1), _frames(), STAMP-1, STAMP)
        assert item["status"] == "missing_causal_clock"
        evaluate.assert_not_called()


def test_rsi_only_capture_retains_missing_data_instead_of_emitting_other_strategies(tmp_path):
    path = tmp_path / "research"
    harness = CaptureHarness()
    receipt = harness.capture(path, scalp_rsi=True, observe_seconds=60)
    assert harness.public_only and not receipt["paper_capital_changed"]
    assert receipt["status"] == "incomplete_capture"
    rows = [r for r in check_arrival_integrity(path) if r["kind"] == "opportunity"]
    assert len(rows) == 2 and all(r["method"] == "scalp_rsi" and r["status"] == "missing_frames" for r in rows)
    with pytest.raises(ValueError):
        harness.capture(tmp_path / "invalid", scalp_rsi=True, part_events=500)
