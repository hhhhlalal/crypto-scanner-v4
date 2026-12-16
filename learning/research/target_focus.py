"""target-focus-v1: which coins, sides and market conditions deserve attention.

Each segment (a symbol, a side, a regime, a session, a volatility bucket, a side
in a trend regime...) is scored by its net R per registered signal: a signal
that never fills counts as 0R, a filled one counts its net R after costs. That
is the quantity a strategy actually earns per opportunity it takes.

Small samples are not trusted at face value:

* the standard error is clustered by UTC day, because trades on one day share
  the same market move;
* the segment mean is shrunk toward the mean of all signals (normal-normal
  empirical Bayes), more strongly when the segment is noisy or small;
* one-sided p-values of all segments are corrected together with the
  Benjamini-Hochberg procedure, because testing many segments finds lucky ones;
* the two chronological halves must agree in sign before a segment is called
  a focus.

``focus`` needs a positive lower bound, a passing false-discovery check and
two positive halves. ``avoid`` needs a negative upper bound. The rest is
``watch``, or ``insufficient`` below the sample minimums. A bucket that holds
every signal (a dimension with one value) is the population and is not judged. The report
recommends; it changes no scanner, gate or sizing.

Read-only; never writes to the database.
"""

from __future__ import annotations

import math
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

TARGET_FOCUS_VERSION = "target-focus-v1"
DAY_MS = 86_400_000
FILLED_EXITS = frozenset({
    "TP1", "SL", "SL_CONSERVATIVE", "SL_AFTER_PARTIAL", "BREAKEVEN", "BREAKEVEN_AFTER_PARTIAL",
    "TIME_STOP", "TIME_STOP_AFTER_PARTIAL", "OPEN_EXPIRED", "OPEN_EXPIRED_PARTIAL",
})
NO_FILL = frozenset({"NO_FILL_EXPIRED", "NO_CONFIRMATION_EXPIRED"})
ATR_EDGES_PCT = (0.5, 1.0, 2.0)
SESSIONS = ((0, 8, "asia_00_08"), (8, 13, "europe_08_13"), (13, 21, "us_13_21"), (21, 24, "late_21_24"))
COLUMNS = (
    "symbol", "side", "status", "net_r", "signal_time_ms", "strategy_type", "setup_grade",
    "market_regime", "trend_regime", "volatility_regime", "atr_at_signal",
    "current_price_at_signal", "dca_count",
)


def _number(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _normal_cdf(z: float) -> float:
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def _atr_bucket(row: Mapping[str, Any]) -> str:
    atr, price = _number(row.get("atr_at_signal")), _number(row.get("current_price_at_signal"))
    if atr is None or not price or price <= 0:
        return "unknown"
    pct, low = atr / price * 100.0, 0.0
    for edge in ATR_EDGES_PCT:
        if pct < edge:
            return f"atr_{low:g}-{edge:g}%"
        low = edge
    return f"atr_>={ATR_EDGES_PCT[-1]:g}%"


def _session(row: Mapping[str, Any]) -> str:
    stamp = _number(row.get("signal_time_ms"))
    if stamp is None:
        return "unknown"
    hour = int(stamp // 3_600_000 % 24)
    return next(name for start, end, name in SESSIONS if start <= hour < end)


def _field(name: str) -> Callable[[Mapping[str, Any]], str]:
    return lambda row: str(row.get(name) or "unknown")


DIMENSIONS: Dict[str, Callable[[Mapping[str, Any]], str]] = {
    "symbol": _field("symbol"),
    "side": _field("side"),
    "strategy_type": _field("strategy_type"),
    "setup_grade": _field("setup_grade"),
    "market_regime": _field("market_regime"),
    "trend_regime": _field("trend_regime"),
    "volatility_regime": _field("volatility_regime"),
    "side_x_trend_regime": lambda row: f"{row.get('side') or 'unknown'}|{row.get('trend_regime') or 'unknown'}",
    "utc_session": _session,
    "atr_bucket": _atr_bucket,
}


def signal_value(row: Mapping[str, Any]) -> Optional[float]:
    """Net R a registered signal earned: 0 without a fill, net R after a trusted exit."""
    status = str(row.get("status") or "")
    if status in NO_FILL:
        return 0.0
    if status in FILLED_EXITS:
        return _number(row.get("net_r"))
    return None


def clustered_mean(values: Sequence[float], days: Sequence[int]) -> Tuple[float, Optional[float]]:
    """Mean and its standard error clustered by UTC day (None with one day)."""
    count = len(values)
    mean = sum(values) / count
    clusters: Dict[int, float] = {}
    for value, day in zip(values, days):
        clusters[day] = clusters.get(day, 0.0) + (value - mean)
    groups = len(clusters)
    if groups < 2:
        return mean, None
    variance = groups / (groups - 1) * sum(total * total for total in clusters.values()) / (count * count)
    return mean, math.sqrt(variance)


def benjamini_hochberg(p_values: Sequence[float]) -> List[float]:
    """Benjamini-Hochberg q-values, in the order given."""
    count = len(p_values)
    order = sorted(range(count), key=lambda index: p_values[index])
    q_values = [1.0] * count
    running = 1.0
    for rank in range(count, 0, -1):
        index = order[rank - 1]
        running = min(running, p_values[index] * count / rank)
        q_values[index] = running
    return q_values


def _segment(values: List[float], days: List[int], times: List[int], nets: List[float], min_net_rr: float) -> Dict[str, Any]:
    mean, se = clustered_mean(values, days)
    order = sorted(range(len(values)), key=lambda index: times[index])
    half = len(order) // 2
    halves = [
        sum(values[index] for index in part) / len(part) if part else None
        for part in (order[:half], order[half:])
    ]
    wins = [value for value in nets if value > 0]
    losses = [-value for value in nets if value < 0]
    average_win = sum(wins) / len(wins) if wins else None
    average_loss = sum(losses) / len(losses) if losses else None
    return {
        "signals": len(values),
        "fills": len(nets),
        "days": len(set(days)),
        "fill_rate": len(nets) / len(values),
        "net_r_per_signal": mean,
        "standard_error": se,
        "halves_net_r_per_signal": halves,
        "win_rate_after_fill": len(wins) / len(nets) if nets else None,
        "payoff_ratio": average_win / average_loss if average_win is not None and average_loss else None,
        "wins_below_min_net_rr": sum(value < min_net_rr for value in wins),
    }


def rank_segments(
    rows: Iterable[Mapping[str, Any]],
    *,
    min_signals: int = 30,
    min_days: int = 5,
    fdr: float = 0.10,
    min_net_rr: float = 1.2,
    z: float = 1.96,
) -> Dict[str, Any]:
    """Score every segment of every dimension; ``rows`` are closed paper trades."""
    usable = []
    excluded = {"open_or_unresolved": 0, "legacy_dca": 0}
    for row in rows:
        if (_number(row.get("dca_count")) or 0) > 0:
            excluded["legacy_dca"] += 1
            continue
        value, stamp = signal_value(row), _number(row.get("signal_time_ms"))
        if value is None or stamp is None:
            excluded["open_or_unresolved"] += 1
            continue
        usable.append((row, value, int(stamp)))
    if not usable:
        return {"version": TARGET_FOCUS_VERSION, "signals": 0, "excluded": excluded,
                "segments": {}, "focus": [], "avoid": []}

    all_values = [value for _, value, _ in usable]
    all_days = [stamp // DAY_MS for _, _, stamp in usable]
    prior, prior_se = clustered_mean(all_values, all_days)
    prior_var = (prior_se or 0.0) ** 2

    segments: Dict[str, List[Dict[str, Any]]] = {}
    tested: List[Dict[str, Any]] = []
    for dimension, key_of in DIMENSIONS.items():
        buckets: Dict[str, List[Tuple[Mapping[str, Any], float, int]]] = {}
        for item in usable:
            buckets.setdefault(key_of(item[0]), []).append(item)
        reports = []
        for key, items in buckets.items():
            values = [value for _, value, _ in items]
            nets = [value for row, value, _ in items if str(row.get("status")) in FILLED_EXITS]
            report = {"key": key, **_segment(values, [stamp // DAY_MS for *_, stamp in items],
                                             [stamp for *_, stamp in items], nets, min_net_rr)}
            # A bucket holding every signal is the whole population, not a segment.
            report["population"] = report["signals"] == len(usable)
            report["sufficient"] = (not report["population"] and report["signals"] >= min_signals
                                    and report["days"] >= min_days
                                    and bool(report["standard_error"]))
            reports.append(report)
        # Between-segment variance by the method of moments, from sufficient segments only.
        sufficient = [r for r in reports if r["sufficient"]]
        if len(sufficient) >= 2:
            means = [r["net_r_per_signal"] for r in sufficient]
            centre = sum(means) / len(means)
            spread = sum((m - centre) ** 2 for m in means) / (len(means) - 1)
            noise = sum(r["standard_error"] ** 2 for r in sufficient) / len(sufficient)
            tau2 = max(0.0, spread - noise)
        else:
            tau2 = 0.0
        for report in reports:
            se = report["standard_error"]
            if not report["sufficient"]:
                report.update(classification="population" if report["population"] else "insufficient",
                              shrunk_net_r_per_signal=None, lower_bound=None, upper_bound=None,
                              q_value=None)
                continue
            weight = tau2 / (tau2 + se * se) if tau2 > 0 else 0.0
            shrunk = weight * report["net_r_per_signal"] + (1 - weight) * prior
            posterior_sd = math.sqrt(weight * se * se + (1 - weight) ** 2 * prior_var)
            report.update(
                shrinkage_weight=weight,
                shrunk_net_r_per_signal=shrunk,
                lower_bound=shrunk - z * posterior_sd,
                upper_bound=shrunk + z * posterior_sd,
                p_value=1.0 - _normal_cdf(report["net_r_per_signal"] / se) if se > 0 else 0.5,
            )
            tested.append(report)
        segments[dimension] = sorted(
            reports, key=lambda r: (r["shrunk_net_r_per_signal"] is None,
                                    -(r["shrunk_net_r_per_signal"] or 0.0)))

    for report, q_value in zip(tested, benjamini_hochberg([r["p_value"] for r in tested])):
        report["q_value"] = q_value
        halves = report["halves_net_r_per_signal"]
        if report["lower_bound"] > 0 and q_value <= fdr and all(h is not None and h > 0 for h in halves):
            report["classification"] = "focus"
        elif report["upper_bound"] < 0:
            report["classification"] = "avoid"
        else:
            report["classification"] = "watch"

    def listed(name: str) -> List[Dict[str, Any]]:
        found = [
            {"dimension": dimension, "key": r["key"], "signals": r["signals"],
             "shrunk_net_r_per_signal": r["shrunk_net_r_per_signal"],
             "lower_bound": r["lower_bound"], "upper_bound": r["upper_bound"]}
            for dimension, reports in segments.items() for r in reports
            if r.get("classification") == name
        ]
        return sorted(found, key=lambda r: -(r["shrunk_net_r_per_signal"] or 0.0) if name == "focus"
                      else (r["shrunk_net_r_per_signal"] or 0.0))

    return {
        "version": TARGET_FOCUS_VERSION,
        "signals": len(usable),
        "excluded": excluded,
        "prior_net_r_per_signal": prior,
        "prior_standard_error": prior_se,
        "settings": {"min_signals": min_signals, "min_days": min_days, "fdr": fdr,
                     "z": z, "min_net_rr": min_net_rr},
        "segments_tested": len(tested),
        "focus": listed("focus"),
        "avoid": listed("avoid"),
        "segments": segments,
    }


def load_rows(conn: Any, since_ms: Optional[int] = None) -> List[Dict[str, Any]]:
    """Closed paper trades with the columns the ranking reads; ``conn`` is only read."""
    available = {row[1] for row in conn.execute("PRAGMA table_info(paper_trades)")}
    missing = {"symbol", "side", "status", "net_r", "signal_time_ms"} - available
    if missing:
        raise ValueError("paper_trades thiếu cột: " + ", ".join(sorted(missing)))
    columns = [name for name in COLUMNS if name in available]
    sql = f"SELECT {', '.join(columns)} FROM paper_trades"
    params: List[Any] = []
    if since_ms is not None:
        sql += " WHERE signal_time_ms >= ?"
        params.append(int(since_ms))
    cursor = conn.execute(sql, params)
    names = [description[0] for description in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]
