"""Decision context must be invariant to future market paths."""
import math

import numpy as np
import pytest

from learning.economic_learning import build_economic_learning_frame
from learning.scalp_replay import register_replay_setup
from tests.test_p05_partial_quantity import _tracker
from tests.test_p9_portfolio_replay import STAMP, quote, setup


def _frame(tracker):
    return build_economic_learning_frame(
        tracker.store, tracker.cost_model, strategy_version="scalp-single-entry-v1"
    ).sort_values("event_time_ms")


def _tick(tracker, price, ms, lag=0):
    event = quote(price, ms)
    event["received_ms"] += lag
    return tracker.update_with_live_prices({event["symbol"]: event}, now_ms=STAMP + ms + lag)


def _trade(tracker):
    with tracker.store._connect() as conn:
        return dict(conn.execute("SELECT * FROM paper_trades").fetchone())


def test_expired_alone_and_mixed_with_fill_keep_separate_terminal_clock(tmp_path):
    tracker = _tracker(tmp_path, 0.5)
    first = setup()
    first['metadata']['imbalance'] = 0.
    register_replay_setup(tracker, first)
    _tick(tracker, 102, 3_600_000, lag=12)
    expired = _trade(tracker)
    assert expired["status"] == "NO_FILL_EXPIRED"
    assert expired["exit_time_ms"] is None
    frame = _frame(tracker)
    assert frame.fill_label.tolist() == [0]
    assert frame.outcome_time_ms.tolist() == [STAMP + 3_600_000]
    assert frame.label_available_at_ms.tolist() == [STAMP + 3_600_012]
    assert math.isnan(frame.profit_label.iloc[0])
    second = setup(offset=3_601_000)
    second['metadata']['imbalance'] = 0.
    register_replay_setup(tracker, second)
    _tick(tracker, 100, 3_602_000)
    _tick(tracker, 99, 3_603_000)
    frame = _frame(tracker)
    assert frame.fill_label.tolist() == [0, 1]
    assert frame.realized_utility_r.iloc[0] == 0
    assert frame.realized_utility_r.iloc[1] < 0
    assert frame.spread_bps_signal.tolist() == [1, 1]
    assert np.allclose(frame.log_bid_depth_signal, np.log1p(1_000_000))
    with tracker.store._connect() as conn:
        conn.execute("""UPDATE paper_trades SET terminal_at_ms=NULL, terminal_known_at_ms=NULL,
                     decision_spread_bps=NULL WHERE status='NO_FILL_EXPIRED'""")
    old = _frame(tracker)
    assert old.fill_label.tolist() == [0, 1]
    assert math.isnan(old.spread_bps_signal.iloc[0])
    assert old.label_available_at_ms.iloc[0] == STAMP + 3_600_012


def test_legacy_undated_trade_does_not_acquire_made_up_time(tmp_path):
    tracker = _tracker(tmp_path, 0.5)
    register_replay_setup(tracker, setup())
    with tracker.store._connect() as conn:
        conn.execute("UPDATE paper_trades SET status='NO_FILL_EXPIRED', last_evaluated_ms=NULL")
    assert _frame(tracker).empty


@pytest.mark.parametrize("age,expected", [(60_000, "OPEN"), (360_000, "RESEARCH_ONLY_MISSING_INPUTS"),
                                          (80_000, "RESEARCH_ONLY_MISSING_INPUTS")])
def test_replay_retains_candle_and_fetch_clocks(tmp_path, age, expected):
    tracker = _tracker(tmp_path, 0.5)
    event = setup()
    event.update(candle_close_ms={"1m": STAMP - age, "5m": STAMP - 300_000}, data_as_of_ms=STAMP)
    register_replay_setup(tracker, event)
    _tick(tracker, 100, 100)
    row = _trade(tracker)
    assert row["fine_1m_close_ms"] == STAMP - age
    assert row["fine_data_cutoff_ms"] == STAMP
    with tracker.store._connect() as conn:
        assert conn.execute("SELECT allocation_status FROM paper_portfolio_positions").fetchone()[0] == expected


@pytest.mark.parametrize("context", [{"candle_close_ms": {}}, {"data_as_of_ms": STAMP + 1},
                                     {"candle_close_ms": {"1m": True}}])
def test_explicit_rsi_replays_cannot_silently_use_legacy_clock(tmp_path, context):
    tracker = _tracker(tmp_path, 0.5)
    with pytest.raises(ValueError):
        register_replay_setup(tracker, {**setup(), "method": "scalp_rsi", **context})
