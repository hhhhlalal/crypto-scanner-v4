"""Mirror fixtures for PAPER. These tests never steer the scanner or alter gates."""
from types import SimpleNamespace

import pandas as pd
import pytest

from scanner.scalp_engine import evaluate_scalp_signal
from scoring.derivatives_scorer import score_derivatives
from scoring.models import DerivativesSignal
from scoring.orchestrator import MultiFactorScorer
from scoring.setup_finalizer import apply_funding_to_trade_plan, finalize_setup_score
from market.technical import (TAResult, TimeframeSignal, _compute_confluence, _compute_method_votes,
                       _score_from_votes, _score_timeframe_volume)
from market.volume_profile import VolumeProfileResult


def _trend(d):
    # Reflect price around 100, oscillator around 50; swap +DI and -DI.
    signal = TimeframeSignal(
        timeframe="1h", close=100+2*d, ema20=100-.8*d, ema50=100-2.5*d,
        ema200=100-3*d, vwap=100-d, rsi=50+20*d, stoch_rsi_k=50+5*d,
        stoch_rsi_d=50-5*d, macd=d, macd_hist=d, supertrend_dir=d, roc=d,
        adx=40, plus_di=20+10*d, minus_di=20-10*d, donchian_breakout=d,
        breakout_level=100-.6*d, ichimoku_kijun=100-1.2*d, ichimoku_cloud_position=d,
        buy_pressure_pct=50+45*d, relative_volume=3,
        volume_profile=VolumeProfileResult(
            poc_price=100-.9*d, value_area_high=max(100,100-2.2*d),
            value_area_low=min(100,100-2.2*d), hvn_levels=[100+x*d for x in (-.9,-5,6,10)],
            lvn_levels=[100+d], price_min=89+d, price_max=111+d))
    signal.votes = _compute_method_votes(signal)
    signal.trend_sub_score = _score_from_votes(signal.votes)
    return TAResult(
        symbol="TEST/USDT", per_tf={"1h": signal}, trend_score=signal.trend_sub_score,
        confluence_ratio=_compute_confluence(signal.votes), volume_score=_score_timeframe_volume(signal),
        volume_direction="BULLISH" if d == 1 else "BEARISH", volume_alignment_ratio=1.,
        relative_volume=signal.relative_volume, buy_pressure_pct=signal.buy_pressure_pct,
        atr_primary=2., last_close=signal.close)


def test_mirror_flips_all_non_tied_trend_votes():
    up, down = _trend(1), _trend(-1)
    assert up.per_tf["1h"].votes == {k: -v for k, v in down.per_tf["1h"].votes.items()}
    assert up.trend_score + down.trend_score == pytest.approx(100)
    assert up.volume_score + down.volume_score == pytest.approx(100)


@pytest.mark.parametrize("taker, grade", [(80., "A"), (48., "A"), (47.9, "B"), (45., "B"), (44., "")])
@pytest.mark.parametrize("funding", [.0001, -.0001])
def test_wave_flips_retest_taker_and_funding(taker, grade, funding):
    scorer = MultiFactorScorer(ml_predictor=SimpleNamespace(is_ready=False))
    now = 1_900_000_000_000
    pair = []
    for d, side in ((-1, "SHORT"), (1, "LONG")):
        ta = _trend(d)
        deriv = DerivativesSignal(funding_rate=d*funding, funding_rate_mean=d*funding,
                                  funding_interval_hours=8., next_funding_time_ms=now+3_600_000)
        score = scorer.score_symbol(ta.symbol, ta, deriv, 50., current_price=100+3*d)
        assert score.trade_plan.side == side
        assert score.trade_plan.entry_status == "WAIT_RETEST"
        apply_funding_to_trade_plan(score, now_ms=now)
        assert score.trade_plan.funding_cost_pct * funding > 0
        finalized = finalize_setup_score(score, None, SimpleNamespace(buy_pressure_pct=50+d*(taker-50)))
        assert finalized.setup_grade == grade
        assert finalized.actionable == bool(grade)
        if not grade:
            assert "taker_flow" in finalized.setup_rejection_reasons
        pair.append(finalized)
    assert pair[0].total_score + pair[1].total_score == pytest.approx(100)
    assert pair[0].trade_plan.funding_cost_pct == pytest.approx(pair[1].trade_plan.funding_cost_pct)


@pytest.mark.parametrize("ripple", [True, False])
def test_scalp_mirrors_raw_ohlcv_pullback_and_ripple(ripple):
    def frame(d, minutes):
        index = pd.date_range("2026-01-01", periods=50, freq=f"{minutes}min", tz="UTC")
        close = pd.Series([100-d*i/10 for i in range(len(index))], index=index)
        return pd.DataFrame(dict(open=close+.05*d, high=close+.2, low=close-.2, close=close, volume=10.))
    for d, side in ((-1, "SHORT"), (1, "LONG")):
        ta = _trend(d)
        setup = evaluate_scalp_signal(ta.symbol, ta, {
            "1m": frame(d if ripple else -d, 1), "5m": frame(d, 5), "15m": frame(d, 15)})
        assert setup.trade_plan.side == side
        assert setup.ripple_confirmed is ripple
        assert set(setup.wave_screens_confirmed) == {"5m", "15m"}


def test_characterize_non_mirrored_edges_without_changing_score():
    # Characterization, NOT a live policy: ties are negative in these branches.
    for d in (-1, 1):
        tied = TimeframeSignal(timeframe="1h", close=100, adx=40, plus_di=20, minus_di=20,
                               ema20=100, ema50=100+d, ema200=100)
        votes = _compute_method_votes(tied)
        assert votes["adx_di"] == votes["ema_ribbon"] == -1
    # Inverting 2:1 gives 1:2, not an equal and opposite raw-ratio adjustment.
    assert [score_derivatives(DerivativesSignal(long_short_ratio=r)) for r in (2., .5)] == [42., 53.]


def test_direction_independent_risk_flags_lower_the_direction_score():
    deriv = DerivativesSignal(funding_rate=0.)
    flags = SimpleNamespace(risk_flags=["dilution_risk", "pump_risk"])
    assert score_derivatives(deriv) == 50.
    assert score_derivatives(deriv, flags) == 32.


def test_shadow_only_ties_reciprocals_and_structural_flags():
    for d in (-1, 1):
        tied = TimeframeSignal(timeframe="1h", close=100, adx=40, plus_di=20, minus_di=20,
                               ema20=100, ema50=100+d, ema200=100)
        votes = _compute_method_votes(tied, symmetric=True)
        assert votes["adx_di"] == votes["ema_ribbon"] == 0
    info = SimpleNamespace(risk_flags=["dilution_risk", "pump_risk"])
    for ratio in [1., 1.2, 2., 5., 100.]:
        assert sum(score_derivatives(DerivativesSignal(long_short_ratio=r), info, symmetric=True)
                   for r in (ratio, 1/ratio)) == pytest.approx(100.)
    assert score_derivatives(DerivativesSignal(long_short_ratio=0), symmetric=True) == 50


def test_shadow_gate_is_diagnostic_only():
    from scoring.wave_direction import first_empty
    assert first_empty({"SHORT.plan": 4}, "LONG") == "threshold"
    assert first_empty({"LONG.trend": 4, "LONG.volume": 2}, "LONG") == "trend"
    assert first_empty({"LONG.geometry": 1, "LONG.plan": 2}, "LONG") == "reached_plan"
    for sign, side in [(1, "LONG"), (-1, "SHORT")]:
        scorer = MultiFactorScorer(ml_predictor=SimpleNamespace(is_ready=False))
        ta = _trend(sign)
        score = scorer.score_symbol(ta.symbol, ta, DerivativesSignal(), 50.)
        assert score.shadow_wave_gate == side + ".eligible"
        assert score.wave_gate == side + ".plan"
