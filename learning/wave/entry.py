"""Read-only entry experiments. No future outcome or funding settlement enters a gate."""

import os
import re
from dataclasses import dataclass
from math import isfinite

from learning.storage.data_quality import timeframe_to_milliseconds
from learning.execution.simulator import effective_slippage_bps


@dataclass(frozen=True)
class Limits:
    net_rr: float = 1.5
    max_cost_r: float = 0.10
    min_stop_atr: float = 1.2
    extension_atr: float = 2.0
    holding_hours: float = 3.0
    trailing_atr: float = 2.0

    def __post_init__(self):
        if any(not isfinite(v) or v <= 0 for v in vars(self).values()):
            raise ValueError("Thresholds must be finite and positive")


def number(x):
    try:
        value = float(x)
    except (ValueError, TypeError):
        return None
    return value if isfinite(value) else None


def _fresh(ta, tf, cutoff):
    sig = (getattr(ta, "per_tf", None) or {}).get(tf)
    stamp = number(getattr(sig, "event_time_ms", None))
    interval = timeframe_to_milliseconds(tf)
    if stamp and stamp + interval <= cutoff < stamp + 2 * interval:
        return sig


def context(ta, universe, timeframe, cutoff):
    """Freeze indicators from completed, co-temporal bars outside the ML feature map."""
    bar = _fresh(ta, timeframe, cutoff)
    result = {"version": 1, "cutoff": cutoff, "timeframe": timeframe}
    sha = os.getenv("SCANNER_COMMIT_SHA", "")
    if re.fullmatch("[a-fA-F0-9]{40}", sha):
        result["sha"] = sha
    for name in ("atr", "ema20", "vwap"):
        value = number(getattr(bar, name, None))
        if value and value > 0:
            result[name] = value
    changes = {}
    for symbol, other in universe.items():
        hour = _fresh(other, "1h", cutoff)
        roc = number(getattr(hour, "roc", None))
        if roc is not None:
            changes[symbol.split(":")[0]] = roc
    result.update(
        btc=changes.get("BTC/USDT"),
        eth=changes.get("ETH/USDT"),
        breadth_n=len(changes),
        breadth=(sum(v > 0 for v in changes.values()) / len(changes) if changes else None),
    )
    return result


def assessment(trade, entry, at, costs, policy, ctx, limits=Limits()):
    sign = 1 if trade["side"] == "LONG" else -1
    risk = sign * (entry - trade["stop_loss"])
    spread = number(trade.get("decision_spread_bps"))
    reward = sign * (trade["take_profit_1"] - entry)
    if risk <= 0 or reward <= 0 or entry <= 0 or spread is None or spread < 0:
        raise ValueError("Invalid WAVE geometry or missing spread")
    slippage = effective_slippage_bps(costs.slippage_bps_per_side, spread)
    trading = 2 * (costs.fee_bps_per_side + slippage) / 10000
    # Never use a projected credit to pass a gate. Model the full exposure.
    funding = costs.funding_cost_pct(
        limits.holding_hours,
        side=trade["side"],
        entry_time_ms=at,
        exit_time_ms=at + round(limits.holding_hours * 3600000),
        **{
            key: trade.get(key)
            for key in (
                "funding_rate",
                "funding_rate_mean",
                "next_funding_time_ms",
                "funding_interval_hours",
            )
        },
    )
    cost = (trading + max(0.0, funding) / 100) * entry / risk
    target = reward / risk
    fraction = policy.partial_tp_fraction if 0 < policy.partial_tp_r < target else 0.0
    weighted = fraction * policy.partial_tp_r + (1 - fraction) * target
    atr = number(ctx.get("atr"))
    prices = [number(ctx.get(key)) for key in ("ema20", "vwap")]
    extension = None
    if atr and atr > 0 and all(p and p > 0 for p in prices):
        extension = max(sign * (entry - p) / atr for p in prices)
    return {
        "net_rr1": (target - cost) / (1 + cost),
        "net_policy_rr": (weighted - cost) / (1 + cost),
        "cost_r": cost,
        "projected_funding_pct": funding,
        "target_r": target,
        "stop_atr": risk / atr if atr and atr > 0 else None,
        "extension": extension,
    }


def cohort_choices(grade, regime):
    """Predeclare the two alternatives at registration, before any outcome."""
    known_grade = grade in ("A", "B")
    known_regime = regime in ("TREND_DOWN", "TREND_UP", "TRANSITION", "HIGH_VOL")
    return {
        "skip_b": grade == "A" if known_grade else None,
        "skip_b_transition": (True if grade == "A" else
                              regime != "TRANSITION" if grade == "B" and known_regime else None),
    }


# None is unknown, False is a measured rejection. Skip unknown pairs in both arms.
def gates(metrics, trade, ctx, limits):
    tests = {
        "rr": metrics["net_rr1"] >= limits.net_rr,
        "policy_rr": metrics["net_policy_rr"] >= limits.net_rr,
        "cost": metrics["cost_r"] <= limits.max_cost_r,
        "atr": None if metrics["stop_atr"] is None else metrics["stop_atr"] >= limits.min_stop_atr,
        "extension": None if metrics["extension"] is None else metrics["extension"] <= limits.extension_atr,
    }
    tests["quality"] = None if tests["atr"] is None else tests["rr"] and tests["cost"] and tests["atr"]
    high = trade.get("volatility_regime")
    grade = trade.get("setup_grade")
    tests["skip_high_vol"] = high != "HIGH_VOL" if high and high != "UNKNOWN" else None
    tests.update(cohort_choices(grade, trade.get("market_regime")))
    tests["market"] = None
    sign = 1 if trade["side"] == "LONG" else -1
    if (
        all(number(ctx.get(k)) is not None for k in ("btc", "eth", "breadth", "breadth_n"))
        and ctx["breadth_n"] >= 5
    ):
        tests["market"] = not (
            sign * ctx["btc"] < 0 and sign * ctx["eth"] < 0 and sign * (ctx["breadth"] - 0.5) < 0
        )
    return tests
