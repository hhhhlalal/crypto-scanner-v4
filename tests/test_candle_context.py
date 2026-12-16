import pytest

from learning.features.candle_context import closed_context, INTERVAL
from learning.regime import classify_regime
from learning.research.replay_policy import regime_block
from tests.test_p9_portfolio_replay import STAMP, quote, replay, setup


def bars():
    rows = [dict(event_time_ms=STAMP - i * INTERVAL, open=100, high=101, low=99, close=100, volume=2)
            for i in range(21, 0, -1)]
    rows[-1].update(open=99.5, close=100.5, volume=6)
    return rows


def test_closed_context_excludes_trigger_from_volume_history_and_rejects_gaps():
    history = bars()
    result = closed_context(history, STAMP)
    assert result["relative_volume"] == 3
    assert result["body"] == .5 and result["close_location"] == .75
    assert result["upper_wick"] == result["lower_wick"] == .25
    assert result["atr"] == 2 and result["high_distance_atr"] == .25
    assert closed_context(history, STAMP-1) is None
    assert closed_context(history, STAMP+INTERVAL) is None
    history[2] = history[1]
    assert closed_context(history, STAMP) is None


@pytest.mark.parametrize("method,side,score,adx,vol,expected", [
    ("order_flow", "LONG", 75, 30, 50, None),
    ("breakout_retest", "SHORT", 75, 30, 50, "not_with_trend"),
    ("scalp_rsi", "SHORT", 25, 30, 50, None),
    ("sweep_reclaim", "LONG", 50, 10, 50, None),
    ("sweep_reclaim", "LONG", 75, 30, 50, "outside_range"),
    ("breakout_retest", "LONG", 75, 30, 85, "high_volatility"),
])
def test_regime_distinguishes_volatility_from_trend(method, side, score, adx, vol, expected):
    state = classify_regime(dict(trend_score=score, adx_1h=adx, bb_bandwidth_pctile_1h=vol), side=side)
    assert regime_block(dict(method=method, regime_snapshot=state.to_dict(), plan=dict(side=side))) == expected


def test_versionless_regime_cannot_pass_filtered_branch(tmp_path):
    events = [setup(method="breakout_retest"), quote(100, 5), quote(102, 10)]
    report = replay(tmp_path, events, candidate={"regime_filter": "method_alignment"})
    a, b = report["branches"].values()
    assert a["metrics"]["funded_fills"] == 1
    assert b["rejections"]["missing_regime_snapshot"] == 1
    assert b["metrics"]["funded_fills"] == 0
