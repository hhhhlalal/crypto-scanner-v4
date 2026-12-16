"""Market-cap fallbacks and structural risks remain valid during re-scoring."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from market.capitalization import MarketCapInfo, MarketDataProvider, _compute_risk_flags
from scoring.derivatives_scorer import score_derivatives
from scoring.models import DerivativesSignal
from scoring.orchestrator import MultiFactorScorer
from market.technical import TAResult


@pytest.mark.parametrize("base", ["USAR", "GLW"])
def test_unavailable_market_cap_survives_initial_score_and_derivative_rescore(base):
    provider = MarketDataProvider()
    with patch.object(provider, "_refresh_cache", new=AsyncMock()):
        market_info = asyncio.run(provider.bulk_market_data([base]))[base]

    assert not market_info.has_data
    assert market_info.risk_flags == []
    scorer = MultiFactorScorer(ml_predictor=SimpleNamespace(is_ready=False))
    ta = TAResult(f"{base}/USDT", last_close=100, atr_primary=2, as_of_ms=1_700_000_000_000)
    for deriv in (
        DerivativesSignal(),
        DerivativesSignal(
            funding_rate=0.0001, open_interest_change_pct=8,
            long_short_ratio=1.35, mark_index_basis_pct=0.03,
        ),
    ):
        result = scorer.score_symbol(ta.symbol, ta, deriv, 50, market_info=market_info)
        without_cap = scorer.score_symbol(ta.symbol, ta, deriv, 50)
        assert result == without_cap
        assert result.market_cap is None
        assert result.dilution_ratio is None
        assert result.turnover_ratio is None
        assert result.market_risk_flags == []
        assert result.verdict == "NEUTRAL"
        assert result.trade_plan is None

    assert result.derivatives_score != 50


@pytest.mark.parametrize(("dilution", "pump", "penalty"), [
    (False, False, 0), (True, False, 10), (False, True, 8), (True, True, 18),
])
def test_computed_market_cap_risks_keep_their_derivative_penalties(dilution, pump, penalty):
    market_info = MarketCapInfo(
        market_cap=1_000, fdv=10_000 if dilution else 1_000,
        volume_24h_usd=1_000 if pump else 100,
    )
    thresholds = SimpleNamespace(dilution_risk_threshold=0.25, turnover_pump_threshold=0.5)
    with patch("market.capitalization.MARKET_DATA", thresholds):
        _compute_risk_flags(market_info)

    expected_flags = (["dilution_risk"] if dilution else []) + (["pump_risk"] if pump else [])
    assert market_info.risk_flags == expected_flags
    deriv = DerivativesSignal(funding_rate=0.0001, long_short_ratio=1.35)
    neutral_cap_score = score_derivatives(deriv)
    assert score_derivatives(deriv, market_info) == pytest.approx(neutral_cap_score - penalty)

    scorer = MultiFactorScorer(ml_predictor=SimpleNamespace(is_ready=False))
    result = scorer.score_symbol("TEST/USDT", TAResult("TEST/USDT"), deriv, 50, market_info=market_info)
    assert result.market_risk_flags == expected_flags
    assert result.market_cap == market_info.market_cap
    assert result.dilution_ratio == market_info.dilution_ratio
    assert result.turnover_ratio == market_info.turnover_ratio
    assert score_derivatives(DerivativesSignal(), market_info) == 50
