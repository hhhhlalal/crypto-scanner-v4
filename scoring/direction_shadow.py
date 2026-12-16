"""Paired WAVE diagnostics. Never mutate scores, request books or produce plans.

Each comparison freezes the observed shortlist, ML prediction, volatility/regime
and volume gates. 'eligible' stops BEFORE geometry, liquidity and allocation.
It is neither a trading decision nor an estimate of counterfactual profit.
"""

import math
from collections import Counter

from config import CONSENSUS, RISK, TIMEFRAMES, VOLUME_FLOW, WEIGHTS
from learning.regime import classify_regime
from market.technical import (
    CONFLUENCE_FAMILIES,
    _aggregate_family_votes,
    _compute_confluence,
    _compute_method_votes,
    _score_from_votes,
)
from scoring.derivatives_scorer import score_derivatives

VERSION = "direction-shadow-v1"
VARIANTS = ("baseline", "no_risk_direction", "symmetric_derivatives", "neutral_sentiment",
            "single_macd", "directed_families", "combined")


def _evidence(score):
    # Lack of a request is different from a request that yielded no usable data.
    if not getattr(score, "feedback_eligible", False):
        return "unobserved", "unobserved"
    pct = getattr(score, "taker_buy_pressure_pct", None)
    if pct is None:
        taker = "missing"
    elif isinstance(pct, (float, int)) and not isinstance(pct, bool) and 0 <= pct <= 100:
        taker = "observed"
    else:
        taker = "invalid"
    return taker, "observed" if getattr(score, "liquidity", None) is not None else "missing"


def _profiles(ta):
    """Return weighted trend, traditional confluence and signed family support.

    Support counts all four families per observed frame. Neutral families
    cannot turn a single vote into full agreement. Only the duplicate MACD
    sign is dropped. The cached votes and baseline ML features are untouched.
    """
    profiles = {name: [0., 0., 0., 0.] for name in ("original", "single_macd", "combined")}
    weight = 0.
    for tf, sig in ta.per_tf.items():
        w = TIMEFRAMES.timeframe_weights.get(tf, 0.)
        if not w:
            continue
        if not sig.votes:
            return {}
        weight += w
        single = dict(sig.votes)
        single.pop("macd_cross", None)
        combined = _compute_method_votes(sig, symmetric=True)
        combined.pop("macd_cross", None)
        for name, votes in (("original", sig.votes), ("single_macd", single), ("combined", combined)):
            family = _aggregate_family_votes(votes)
            n = len(CONFLUENCE_FAMILIES)
            row = profiles[name]
            row[0] += w * _score_from_votes(votes)
            row[1] += w * _compute_confluence(votes)
            row[2] += w * sum(family.get(k) == 1 for k in CONFLUENCE_FAMILIES) / n
            row[3] += w * sum(family.get(k) == -1 for k in CONFLUENCE_FAMILIES) / n
    if not weight:
        return {}
    return {key: tuple(v / weight for v in row) for key, row in profiles.items()}


def _weights(score):
    # Same regime shifts as MultiFactorScorer, holding its ML prediction fixed.
    regime = classify_regime(score.ml_features)
    wt, wv, wd, ws = WEIGHTS.w_trend, WEIGHTS.w_vol, WEIGHTS.w_deriv, WEIGHTS.w_sent
    if regime.volatility_regime == "HIGH_VOL":
        wt, wv = max(0., wt - .10), wv + .10
    if regime.trend_regime == "RANGE":
        wt, wd = max(0., wt - .10), wd + .10
    scale = (.8 if score.ml_probability is not None else 1.) / (wt + wv + wd + ws)
    return wt * scale, wd * scale, ws * scale


def _volume_side(score):
    if not (score.volume_alignment_ratio >= VOLUME_FLOW.qualified_min_timeframe_alignment
            and score.relative_volume >= VOLUME_FLOW.qualified_min_relative_volume):
        return "NONE"
    if (score.volume_direction == "BULLISH"
            and score.volume_score >= VOLUME_FLOW.qualified_bullish_score_threshold):
        return "LONG"
    if (score.volume_direction == "BEARISH"
            and score.volume_score <= VOLUME_FLOW.qualified_bearish_score_threshold):
        return "SHORT"
    return "NONE"


def _eligible(side, total, trend, support):
    if not support >= CONSENSUS.qualified_min_confluence_ratio:
        return "NONE"
    if (side == "LONG" and total >= RISK.qualified_bullish_threshold
            and trend >= RISK.qualified_bullish_trend):
        return "LONG"
    if (side == "SHORT" and total <= RISK.qualified_bearish_threshold
            and trend <= RISK.qualified_bearish_trend):
        return "SHORT"
    return "NONE"


def _variants(score, ta):
    profiles = _profiles(ta)
    if not profiles:
        return {}
    wt, wd, ws = _weights(score)
    # ScoreResult retains the signal-time raw fields consumed by score_derivatives.
    without_flags = score_derivatives(score)
    symmetric = score_derivatives(score, symmetric=True)
    trend, base = score.trend_score, score.confluence_ratio
    single, single_conf, _, _ = profiles["single_macd"]
    combined, _, long_support, short_support = profiles["combined"]
    _, _, raw_long, raw_short = profiles["original"]
    no_sentiment = ws * (50. - score.sentiment_score)
    no_flags = wd * (without_flags - score.derivatives_score)
    sym_deriv = wd * (symmetric - score.derivatives_score)
    side = _volume_side(score)

    def directed(up, down):
        if score.volume_direction == "BULLISH":
            return up
        return down if score.volume_direction == "BEARISH" else 0.

    variants = {}
    for name, t, support, adjustment in (
        ("baseline", trend, base, 0.),
        ("no_risk_direction", trend, base, no_flags),
        ("symmetric_derivatives", trend, base, sym_deriv),
        ("neutral_sentiment", trend, base, no_sentiment),
        ("single_macd", single, single_conf, 0.),
        ("directed_families", trend, directed(raw_long, raw_short), 0.),
        ("combined", combined, directed(long_support, short_support), sym_deriv + no_sentiment),
    ):
        total = score.total_score + wt * (t - trend) + adjustment
        if not all(math.isfinite(v) for v in (total, t, support)):
            return {}
        total = max(0., min(100., total))
        variants[name] = {
            "total": round(total, 6), "trend": round(t, 6), "support": round(support, 6),
            "eligible": _eligible(side, total, t, support),
        }
    return variants


def observe_direction(score, ta):
    """A JSON-safe record containing only decision-time diagnostics."""
    taker, book = _evidence(score)
    try:
        variants = _variants(score, ta)
    except (AttributeError, KeyError, TypeError, ValueError, ArithmeticError):
        variants = {}
    return {"version": VERSION, "taker": taker, "book": book, "variants": variants}


def summarize_direction_shadow(scores, ta_by_symbol, selected):
    """Bounded aggregate counts. No symbol, network, I/O or portfolio state."""
    counts = Counter(symbols=len(scores))
    selected_ids = {s.symbol for s in selected if getattr(s, "symbol", None)}
    for symbol, score in scores.items():
        # Volume gates are identical across all variants. Avoid rescoring most
        # of a large universe to learn a decision that cannot change.
        ta = ta_by_symbol.get(symbol)
        try:
            frames = [sig for tf, sig in ta.per_tf.items() if TIMEFRAMES.timeframe_weights.get(tf)]
            volume_blocked = bool(frames and all(s.votes for s in frames) and _volume_side(score) == "NONE")
        except (AttributeError, TypeError, ValueError):
            volume_blocked = False
        if volume_blocked:
            counts["volume_blocked"] += 1
            for name in VARIANTS:
                counts[name + ".NONE"] += 1
        else:
            variants = observe_direction(score, ta)["variants"]
            if not variants:
                counts["unavailable"] += 1
            for name, row in variants.items():
                counts[name + "." + row["eligible"]] += 1
        for field, status in zip(("taker", "book"), _evidence(score)):
            counts[field + "." + status] += 1
            if symbol in selected_ids:
                counts["selected." + field + "." + status] += 1
    return {"version": VERSION, **counts}
