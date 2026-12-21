"""Descriptive metrics. Resample complete UTC decision days, including skipped IDs."""

from collections import Counter, defaultdict
from datetime import datetime, timezone

import numpy as np

from learning.wave.risk import STOPS

DAY = 86400000


def _ratio(x, y):
    return x / y if y else None


def summarize(rows):
    fills = [x for x in rows if x["fill_time_ms"] is not None]
    wins = [x["net_r"] for x in fills if x["net_r"] > 0]
    losses = [x["net_r"] for x in fills if x["net_r"] < 0]
    stops = [x["net_r"] for x in fills if x["plan_status"] in STOPS]
    value = peak = dd = 0.0
    by_time = defaultdict(float)
    for x in fills:
        by_time[x["known_at_ms"]] += x["net_r"]
    for stamp in sorted(by_time):
        value += by_time[stamp]
        peak = max(peak, value)
        dd = max(dd, peak - value)
    return {
        "setups": len(rows),
        "fills": len(fills),
        "fill_rate": _ratio(len(fills), len(rows)),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": _ratio(len(wins), len(fills)),
        "net_r": value,
        "net_r_per_setup": _ratio(value, len(rows)),
        "net_r_per_fill": _ratio(value, len(fills)),
        "gross_r_per_fill": _ratio(sum(x["gross_r"] for x in fills), len(fills)),
        "avg_win_r": _ratio(sum(wins), len(wins)),
        "avg_loss_r": _ratio(sum(losses), len(losses)),
        "sl_count": len(stops),
        "mean_sl_r": _ratio(sum(stops), len(stops)),
        "payoff": _ratio(sum(wins) * len(losses), -sum(losses) * len(wins)),
        "profit_factor": _ratio(sum(wins), -sum(losses)),
        "max_drawdown_r": dd,
        "forecast_cost_mae_r": _ratio(
            sum(abs(x["cost_r"] - x["fill"]["cost_r"]) for x in fills), len(fills)
        ),
        "measured_funding": sum(x.get("realized_funding_rate_sum_long") is not None for x in fills),
    }


def grouped(rows):
    groups = defaultdict(lambda: defaultdict(list))
    for x in rows:
        date = datetime.fromtimestamp(x["decision_ms"] / 1000, timezone.utc)
        groups["week"][date.strftime("%G-W%V")].append(x)
        groups["side"][x["side"]].append(x)
        groups["grade_volatility"][f"{x['grade'] or '?'}/{x['volatility'] or '?'}"].append(x)
        delay = (x["fill_time_ms"] - x["signal_ms"]) / 60000 if x["fill_time_ms"] is not None else None
        bucket = (
            "no_fill"
            if delay is None
            else "<30"
            if delay < 30
            else "30-60"
            if delay < 60
            else "60-120"
            if delay <= 120
            else ">120"
        )
        groups["signal_to_fill_minutes"][bucket].append(x)
    return {key: {k: summarize(g) for k, g in sub.items()} for key, sub in groups.items()}


def _sums(rows):
    fills = [r for r in rows if r["fill_time_ms"] is not None]
    wins = [r["net_r"] for r in fills if r["net_r"] > 0]
    losses = [r["net_r"] for r in fills if r["net_r"] < 0]
    stops = [r["net_r"] for r in fills if r["plan_status"] in STOPS]
    return [
        len(rows),
        len(fills),
        sum(wins) + sum(losses),
        len(wins),
        len(losses),
        sum(wins),
        -sum(losses),
        sum(stops),
        len(stops),
    ]


def bootstrap(baseline, variant, repetitions=2000):
    if baseline.keys() != variant.keys():
        raise ValueError("Paired bootstrap requires identical IDs")
    days = defaultdict(list)
    for key, row in baseline.items():
        days[row["decision_ms"] // DAY].append(key)
    meta = {"utc_days": len(days), "repetitions": repetitions, "seed": 42}
    if len(days) < 5:
        return dict(meta, status="insufficient_days", ci95=None)
    matrix = np.array(
        [
            _sums([variant[k] for k in keys]) + [sum(baseline[k]["net_r"] for k in keys)]
            for _, keys in sorted(days.items())
        ]
    )
    rng = np.random.default_rng(42)
    # Bound intermediate memory on a long-running scanner.
    draws = np.concatenate(
        [
            matrix[rng.integers(len(days), size=(min(128, repetitions - i), len(days)))].sum(1)
            for i in range(0, repetitions, 128)
        ]
    ).T
    n, f, net, w, l, gains, losses, stopped, ns, base = draws
    with np.errstate(divide="ignore", invalid="ignore"):
        metrics = {
            "delta_r_per_setup": (net - base) / n,
            "net_r_per_setup": net / n,
            "net_r_per_fill": net / f,
            "win_rate": w / f,
            "profit_factor": gains / losses,
            "payoff": gains * l / (losses * w),
            "mean_sl_r": stopped / ns,
        }
    intervals, valid = {}, {}
    for name, values in metrics.items():
        finite = values[np.isfinite(values)]
        valid[name] = len(finite)
        intervals[name] = (
            np.quantile(finite, [0.025, 0.975]).tolist() if len(finite) >= 0.95 * repetitions else None
        )
    return dict(meta, status="descriptive", ci95=intervals, valid_draws=valid)


def compare(base, variant):
    if base.keys() != variant.keys():
        raise ValueError("Compare identical opportunities only")
    skipped = [
        base[k]["net_r"]
        for k, v in variant.items()
        if v["fill_time_ms"] is None and base[k]["fill_time_ms"] is not None
    ]
    return {
        "delta_r_per_setup": _ratio(
            sum(x["net_r"] - base[k]["net_r"] for k, x in variant.items()), len(base)
        ),
        "missed_winners": sum(x > 0 for x in skipped),
        "missed_gains_r": sum(x for x in skipped if x > 0),
        "avoided_losers": sum(x < 0 for x in skipped),
        "avoided_loss_r": -sum(x for x in skipped if x < 0),
        "reasons": dict(Counter(x.get("reason", x["plan_status"]) for x in variant.values())),
        "bootstrap": bootstrap(base, variant),
    }


def covered_days(store, cases, *, empty_identity=None):
    from learning.wave.health import BUCKET

    identities = {(c.row["exchange"], c.row["strategy_version"], c.row["policy_version"]) for c in cases}
    if not identities and empty_identity is not None:
        identities.add(empty_identity)
    if len(identities) != 1:
        return set()
    with store._connect() as conn:
        return {
            r[0]
            for r in conn.execute(
                """SELECT bucket_ms / ? AS day FROM wave_scan_intervals WHERE exchange=?
               AND strategy=? AND policy=? GROUP BY day HAVING COUNT(*)=?""",
                (DAY, *next(iter(identities)), DAY // BUCKET),
            )
        }


def daily_comparison(cases, full_days, original, candidate, daily):
    """Cash on the settlement day. Both books share the same full observed calendar."""
    start = min(c.row["signal_decided_at_ms"] for c in cases)
    end = max(c.row["signal_time_ms"] + c.interval * len(c.bars) for c in cases)
    days = set(range((start + DAY - 1) // DAY, end // DAY))
    known = sorted(days & full_days)
    meta = {"full_days": len(known), "uncovered_days": len(days - full_days), "ci95": None}
    if not known:
        return meta

    def cash(book):
        sums = defaultdict(float)
        for key, at in book["closed_by_id"].items():
            sums[at // DAY] += book["pnl_by_id"][key]
        return np.array([sums[d] - daily for d in known])

    base, test = cash(original), cash(candidate)
    by_week = defaultdict(float)
    for day, amount in zip(known, test):
        by_week[datetime.fromtimestamp(day * 86400, timezone.utc).strftime("%G-W%V")] += float(amount)
    meta.update(
        mean_after_opex_usdt=float(test.mean()),
        mean_delta_usdt=float((test - base).mean()),
        week_usdt=dict(by_week),
    )
    if len(known) < 10 or days != full_days.intersection(days):
        return meta
    # Circular moving blocks retain several adjacent days of correlated PnL.
    rng = np.random.default_rng(42)
    draws = []
    for _ in range(20):
        starts = rng.integers(len(known), size=(100, (len(known) + 2) // 3))
        picks = ((starts[:, :, None] + np.arange(3)) % len(known)).reshape(100, -1)[:, : len(known)]
        draws.append(np.column_stack((test[picks].mean(1), (test - base)[picks].mean(1))))
    bounds = np.quantile(np.concatenate(draws), [0.025, 0.975], axis=0)
    return dict(meta, ci95={"after_opex_usdt": bounds[:, 0].tolist(), "delta_usdt": bounds[:, 1].tolist()})
