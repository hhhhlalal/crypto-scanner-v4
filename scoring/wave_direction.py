"""Attribution only. Preserve the actual ML, regime, flags and book-selection paths."""

from config import CONSENSUS, RISK, TIMEFRAMES
from market.technical import _compute_confluence, _compute_method_votes, _score_from_votes

STAGES = ("confluence", "volume_direction", "volume", "trend", "price_or_atr", "geometry")


def first_empty(counts, side):
    """A first-failure histogram identifies the last predicate any symbol reached."""
    if not counts or "unknown" in counts:
        return "unknown"
    if counts.get(side + ".plan"):
        return "reached_plan"
    return next((stage for stage in reversed(STAGES) if counts.get(side + "." + stage)), "threshold")


def shadow_gate(ta, total, wt, wd, derivative_delta, blended, long_volume, short_volume, valid):
    trend, confluence = ta.trend_score, ta.confluence_ratio
    weight = sum(TIMEFRAMES.timeframe_weights.get(k, 0) for k in ta.per_tf)
    if weight:
        for tf, sig in ta.per_tf.items():
            original = getattr(sig, "votes", None)
            if not original:
                continue
            adjusted = _compute_method_votes(sig, symmetric=True)
            w = TIMEFRAMES.timeframe_weights.get(tf, 0.0) / weight
            trend += w * (_score_from_votes(adjusted) - _score_from_votes(original))
            confluence += w * (_compute_confluence(adjusted) - _compute_confluence(original))
    total += (0.8 if blended else 1.0) * (wt * (trend - ta.trend_score) + wd * derivative_delta)
    if total >= RISK.qualified_bullish_threshold:
        side, direction, volume, trend_ok = (
            "LONG",
            "BULLISH",
            long_volume,
            trend >= RISK.qualified_bullish_trend,
        )
    elif total <= RISK.qualified_bearish_threshold:
        side, direction, volume, trend_ok = (
            "SHORT",
            "BEARISH",
            short_volume,
            trend <= RISK.qualified_bearish_trend,
        )
    else:
        return "below_direction_thresholds"
    passed = (
        confluence >= CONSENSUS.qualified_min_confluence_ratio,
        ta.volume_direction == direction,
        volume,
        trend_ok,
        valid,
    )
    return side + "." + next((name for name, ok in zip(STAGES, passed) if not ok), "eligible")
