"""Short-horizon directional agreement on closed WAVE candles, outside the ML feature map."""
from __future__ import annotations

import math

from config import LIQUIDITY
from market.technical import CONFLUENCE_FAMILIES, _aggregate_family_votes, _compute_method_votes


def price_bias(ta):
    """Signed agreement, not probability. Missing or stale evidence means abstention."""
    cutoff = getattr(ta, "as_of_ms", None)
    if not cutoff:
        return None
    balances = []
    for name, interval in (("15m", 900_000), ("1h", 3_600_000)):
        frame = ta.per_tf.get(name)
        start = getattr(frame, "event_time_ms", None)
        if not start or start % interval or not interval <= cutoff-start < 2*interval:
            return None
        if not getattr(frame, "votes", None):
            return None
        fields = ("close", "ema20", "ema50", "ema200", "macd_hist", "rsi", "stoch_rsi_k",
                  "stoch_rsi_d", "adx", "plus_di", "minus_di", "roc")
        if any(getattr(frame, k, None) is None or not math.isfinite(getattr(frame, k)) for k in fields):
            return None
        votes = _compute_method_votes(frame, symmetric=True)
        votes.pop("macd_cross", None)  # Same sign as MACD histogram.
        families = _aggregate_family_votes(votes)
        balances.append(sum(families.get(f, 0) for f in CONFLUENCE_FAMILIES) / len(CONFLUENCE_FAMILIES))
    # Opposing horizons have no consensus. A neutral family contributes zero.
    return min(balances) if min(balances) > 0 else max(balances) if max(balances) < 0 else 0.


def entry_rank(score, *, use_bias=None):
    """Break near ties only for opt-in plans. Preserve the existing grade and gates."""
    plan = score.trade_plan
    bias = getattr(score, "entry_price_bias", None) or 0.
    if use_bias is None:
        use_bias = LIQUIDITY.rank_price_direction
    adaptive = (use_bias and getattr(plan, "effective_partial_r", None) is not None
                and (getattr(score, "rr_snapshot", None) or {}).get("exit_only") is not True)
    alignment = bias * (1 if plan.side == "LONG" else -1) if adaptive else 0.
    return (int(score.setup_grade == "A"), int(score.setup_score), alignment,
            score.setup_score, plan.entry_score if plan else 0.)
