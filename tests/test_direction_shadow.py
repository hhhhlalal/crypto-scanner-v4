"""Directional comparisons must not alter a PAPER decision or a cached vote."""

from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from market.capitalization import MarketCapInfo
from market.projection import compute_price_projection
from market.technical import _projection_direction, _score_from_votes
from scoring.direction_shadow import observe_direction, summarize_direction_shadow
from scoring.models import DerivativesSignal
from scoring.orchestrator import MultiFactorScorer
from scoring.setup_finalizer import finalize_setup_score
from tests.test_paper_side_mirror import _trend


def _pair(d=1, *, ratio=None, flags=(), sentiment=50.):
    ta = _trend(d)
    scorer = MultiFactorScorer(SimpleNamespace(is_ready=False))
    score = scorer.score_symbol(
        ta.symbol, ta, DerivativesSignal(funding_rate=0., long_short_ratio=ratio),
        sentiment, current_price=100 + 3 * d, market_info=MarketCapInfo(risk_flags=list(flags)),
    )
    return score, ta


@pytest.mark.parametrize("d,side", [(1, "LONG"), (-1, "SHORT")])
def test_missing_flow_is_not_observed_and_has_no_effect_on_real_grade(d, side):
    score, ta = _pair(d)
    assert observe_direction(score, ta)["taker"] == "unobserved"
    finalize_setup_score(score, None, None)
    score.feedback_eligible = True
    before = deepcopy((score, ta))
    assert score.actionable and score.setup_grade == "A"
    row = observe_direction(score, ta)
    assert row["book"] == row["taker"] == "missing"
    counts = summarize_direction_shadow({score.symbol: score}, {ta.symbol: ta}, [score])
    assert counts["selected.taker.missing"] == counts["selected.book.missing"] == 1
    assert counts["baseline." + side] == counts["combined." + side] == 1
    assert (score, ta) == before
    json.dumps([row, counts], allow_nan=False)


@pytest.mark.parametrize("pct,expected", [(0., "observed"), (100., "observed"),
                                         (-1., "invalid"), (float("nan"), "invalid")])
def test_coverage_is_reported_even_if_ta_is_unavailable(pct, expected):
    score = SimpleNamespace(feedback_eligible=True, taker_buy_pressure_pct=pct)
    result = summarize_direction_shadow({"X": score}, {}, [])
    assert result["unavailable"] == result["taker." + expected] == 1
    assert not any(k.startswith("selected.") for k in result)
    json.dumps(result, allow_nan=False)


def test_isolate_market_flags_reciprocal_ratios_and_shared_sentiment():
    flags = ["dilution_risk", "pump_risk"]
    up = observe_direction(*_pair(1, flags=flags, ratio=2., sentiment=15.))["variants"]
    down = observe_direction(*_pair(-1, flags=flags, ratio=.5, sentiment=15.))["variants"]
    for v in (up, down):
        assert v["no_risk_direction"]["total"] - v["baseline"]["total"] == pytest.approx(2.7)
        assert v["neutral_sentiment"]["total"] - v["baseline"]["total"] == pytest.approx(3.5)
    assert up["combined"]["total"] + down["combined"]["total"] == pytest.approx(100)
    assert up["baseline"]["total"] + down["baseline"]["total"] != pytest.approx(100)


def test_low_coverage_cannot_give_full_support_and_single_macd_changes_only_shadow():
    score, ta = _pair()
    votes = {k: int(k in ("macd_cross", "macd_momentum")) for k in ta.per_tf["1h"].votes}
    ta.per_tf["1h"].votes = votes
    ta.trend_score = score.trend_score = _score_from_votes(votes)
    before = deepcopy((score, ta))
    v = observe_direction(score, ta)["variants"]
    assert v["baseline"]["support"] == 1.
    assert v["directed_families"]["support"] == .25
    assert v["directed_families"]["eligible"] == "NONE"
    assert v["single_macd"]["trend"] == 55.
    assert (score, ta) == before


def test_conflicting_timeframes_use_directional_weights_and_leave_ml_frozen():
    score, ta = _pair(sentiment=20.)
    ta.per_tf["4h"] = _trend(-1).per_tf["1h"]
    score.ml_probability = .7
    v = observe_direction(score, ta)["variants"]
    assert v["directed_families"]["support"] == round(.25 / (.25 + .30), 6)
    assert v["neutral_sentiment"]["total"] - v["baseline"]["total"] == pytest.approx(2.4)
    score.volume_direction = "NEUTRAL"
    assert observe_direction(score, ta)["variants"]["directed_families"]["support"] == 0.


def test_bulk_neutral_fast_path_matches_individual_gates(monkeypatch):
    score, ta = _pair()
    score.volume_direction = "NEUTRAL"
    expected = observe_direction(score, ta)["variants"]
    monkeypatch.setattr("scoring.direction_shadow._profiles", lambda x: pytest.fail("unnecessary rescore"))
    result = summarize_direction_shadow({score.symbol: score}, {ta.symbol: ta}, [])
    assert result["volume_blocked"] == 1
    assert len([key for key in result if key.endswith(".NONE")]) == len(expected)
    for name, row in expected.items():
        assert result[name + "." + row["eligible"]] == 1


@pytest.mark.parametrize("direction,sign", [("UP", 1), ("DOWN", -1)])
def test_projection_requires_direction_and_checks_roc_sign(direction, sign):
    def project(roc, side=direction):
        return compute_price_projection(100., 105., 95., roc, 35., side)

    assert _projection_direction(50.) is None
    assert project(4., _projection_direction(50.)) is None
    assert project(float("nan")) is None
    assert project(sign * 4.).momentum_confidence == "cao"
    assert project(sign * 4.).measured_move_target == 100. + sign * 10.
    assert project(-sign * 4.).momentum_confidence == "thấp"
    assert "ngược" in project(-sign * 4.).rhythm_note
