"""Run with python -m learning.wave_lab SNAPSHOT. No exchange, training registry or source writes."""

import argparse
import hashlib
import json
import math
import time
from collections import Counter
from dataclasses import asdict
from types import SimpleNamespace

from config import ECONOMIC_LEARNING, LEARNING, TRADE_LIFECYCLE
from learning.tracking.helpers import _number
from learning.backtest import CostModel
from learning.wave.book import new_book, simulate
from learning.wave.cash import cash_parity
from learning.wave.entry import Limits
from learning.wave.metrics import (
    DAY,
    compare,
    covered_days,
    daily_comparison,
    grouped,
    summarize,
)
from learning.wave.replay import BOOKS, VARIANTS, replay
from learning.wave.risk import WindowConfig
from learning.wave.snapshot import locked_split, snapshot, verified
from learning.wave.training import diagnostics, verified_walk

DEFAULT_LIMITS = Limits()
DEFAULT_WINDOW = WindowConfig()


def parity(tracker, cases, paths, limits):
    """Compare stored outcomes using the recorded partial size, never as a new feature."""
    counts = Counter()
    for case in cases:
        row, path = case.row, paths[case.key]
        f = _number(row["partial_fraction_applied"])
        if f is not None and f != row["partial_tp_fraction"]:
            path = replay(tracker, case, "E0", limits, fraction_override=f)
        for name, key in (
            ("status", "plan_status"),
            ("fill_time_ms", "fill_time_ms"),
            ("partial_time_ms", "partial_time_ms"),
            ("entry_touch_time_ms", "entry_touch_time_ms"),
        ):
            if row[name] != path.get(key):
                counts[name] += 1
        if path["fill_time_ms"] is not None:
            if row["exit_time_ms"] != path.get("outcome_time_ms"):
                counts["exit_time_ms"] += 1
            for key in ("actual_entry_price", "exit_price", "gross_r", "cost_r", "net_r", "funding_cost_pct"):
                if _number(row[key]) is None:
                    counts["missing_" + key] += 1
                elif _number(path.get(key)) is None or not math.isclose(row[key], path[key], rel_tol=1e-7, abs_tol=1e-8):
                    counts[key] += 1
    return {"compared": len(cases), "discrepancies": dict(counts)}


def _report(tracker, cases, variants, limits, window, daily, detail):
    base = {c.key: replay(tracker, c, "E0", limits) for c in cases}
    evidence = parity(tracker, cases, base, limits)
    book = new_book(tracker)
    results = {}
    cached = {}
    full_days = covered_days(tracker.store, cases)

    def portfolio(pairs, paths, name):
        key = tuple(c.key for c in pairs)
        if name == "E0" and key in cached:
            return cached[key]
        value = simulate(book, tracker, pairs, paths, name, limits, window, daily)
        if name == "E0":
            cached[key] = value
        return value

    def totals(book_result):
        return {k: v for k, v in book_result.items() if not k.endswith("_by_id")}

    for name in variants:
        paths = (
            base
            if name == "E0" or name in BOOKS
            else {c.key: replay(tracker, c, name, limits) for c in cases}
        )
        pairs = [
            c
            for c in cases
            if base[c.key]["plan_status"] != "UNKNOWN" and paths[c.key]["plan_status"] != "UNKNOWN"
        ]
        reference = {c.key: base[c.key] for c in pairs}
        alt = {c.key: paths[c.key] for c in pairs}
        original = portfolio(pairs, reference, "E0")
        if name == "E0":
            evidence["cash"] = cash_parity(tracker.store, pairs, original)
        candidate = portfolio(pairs, alt, name)
        delta = compare(reference, alt)
        if pairs:
            delta["daily"] = daily_comparison(pairs, full_days, original, candidate, daily)
            delta.update(
                net_usdt=candidate["net_usdt"] - original["net_usdt"],
                cumulative_risk_reduction_usdt=original["cumulative_risk_usdt"]
                - candidate["cumulative_risk_usdt"],
            )
        result = {
            "paired_setups": len(pairs),
            "unknown": len(cases) - len(pairs),
            "unavailable": dict(
                Counter(paths[c.key].get("reason", "unknown_baseline") for c in cases if c.key not in alt)
            ),
            "baseline": summarize(reference.values()),
            "strategy": summarize(alt.values()),
            "breakdown": grouped(alt.values()),
            "paired": delta,
            "baseline_book": totals(original),
            "book": totals(candidate),
        }
        if detail:
            result["paths"] = [
                dict(
                    path,
                    baseline_r=base[k]["net_r"],
                    funded_net_usdt=candidate["pnl_by_id"].get(k),
                    funded_risk_usdt=candidate["risk_by_id"].get(k),
                )
                for k, path in alt.items()
            ]
        results[name] = result
    return results, evidence


def run(
    database,
    *,
    strategy=LEARNING.strategy_version,
    policy=TRADE_LIFECYCLE.policy_version,
    variants=VARIANTS,
    limits=DEFAULT_LIMITS,
    window=DEFAULT_WINDOW,
    daily_cost_usdt=0.0,
    holdout=False,
    expect_split=None,
    walk=False,
    detail=False,
    as_of_ms=None,
):
    if daily_cost_usdt < 0 or not math.isfinite(daily_cost_usdt):
        raise ValueError("Invalid operating cost")
    if set(variants) - set(VARIANTS):
        raise ValueError("Unknown experiment")
    variants = list(dict.fromkeys(("E0", *variants)))
    as_of = int(time.time() * 1000) if as_of_ms is None else int(as_of_ms)
    costs = CostModel(LEARNING.fee_bps_per_side, LEARNING.slippage_bps_per_side, LEARNING.funding_bps_per_8h)
    config = {
        "strategy": strategy,
        "policy": policy,
        "limits": asdict(limits),
        "window": asdict(window),
        "variants": variants,
        "costs": asdict(costs),
        "daily_cost_usdt": daily_cost_usdt,
    }
    with snapshot(database, fingerprint=True) as store:
        tracker = SimpleNamespace(store=store, cost_model=costs)
        all_cases, coverage = verified(store, strategy, policy, as_of)
        dev, test, lock = locked_split(store, all_cases, as_of, dict(config, walk=walk), holdout, expect_split)
        subset = test if holdout else dev
        jobs = diagnostics(store, strategy)
        times = sorted({case.row["signal_decided_at_ms"] for case in all_cases})
        if walk:
            jobs["walk"] = verified_walk(tracker, all_cases, strategy, policy, holdout, times)
        results, evidence = _report(tracker, subset, variants, limits, window, daily_cost_usdt, detail)
    counts = results["E0"]["strategy"]
    span = (
        (subset[-1].row["signal_decided_at_ms"] - subset[0].row["signal_decided_at_ms"]) / DAY
        if subset
        else 0.0
    )
    shortfall = {
        "terminal": max(0, ECONOMIC_LEARNING.min_terminal_samples - counts["setups"]),
        "fills": max(0, ECONOMIC_LEARNING.min_filled_samples - counts["fills"]),
        "days": max(0.0, ECONOMIC_LEARNING.min_training_days - span),
    }
    blockers = [k for k, v in shortfall.items() if v]
    if coverage["source_ledger"]["status"] != "ok":
        blockers.append("source_ledger")
    if coverage["source_ledger"].get("pending_funding"):
        blockers.append("pending_funding")
    if evidence["cash"]["status"] != "matched":
        blockers.append("cash_parity")
    if evidence["discrepancies"]:
        blockers.append("parity")
    if "unknown" in coverage["source_commits"] or len(coverage["source_commits"]) > 1:
        blockers.append("source_version")
    if "unknown" in coverage["source_settings"] or len(coverage["source_settings"]) > 1:
        blockers.append("source_settings")
    if results["E0"]["unknown"]:
        blockers.append("unknown_baseline")
    if any(
        k in coverage["excluded"]
        for k in (
            "early_event",
            "clock_mismatch",
            "inconsistent_events",
            "missing_or_invalid_bars",
            "decision_mismatch",
        )
    ):
        blockers.append("data_quality")
    digest = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()
    return {
        "version": "wave-paired-v1",
        "paper_only": True,
        "auto_promote": False,
        "eligible_for_promotion": False,
        "status": "insufficient_data" if any(shortfall.values()) else "diagnostic_only",
        "mode": "holdout" if holdout else "development",
        "as_of_ms": as_of,
        "split": lock,
        "holdout_start_ms": lock["boundary_ms"],
        "config": config,
        "experiment_sha256": digest,
        "coverage": coverage,
        "parity": evidence,
        "shortfall": shortfall,
        "blockers": blockers,
        "training": jobs,
        "variants": results,
    }


def main():
    from learning.paper_lab.registry import guard
    guard()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database")
    parser.add_argument("--strategy", default=LEARNING.strategy_version)
    parser.add_argument("--policy", default=TRADE_LIFECYCLE.policy_version)
    parser.add_argument("--variants", nargs="+", choices=VARIANTS, default=VARIANTS)
    parser.add_argument("--daily-cost-usdt", type=float, default=0.0)
    parser.add_argument("--walk", action="store_true")
    parser.add_argument("--detail", action="store_true")
    parser.add_argument("--holdout", action="store_true")
    parser.add_argument("--as-of-ms", type=int)
    parser.add_argument("--expect-split", help="Reuse split.sha256 and --as-of-ms from development")
    for settings in (Limits(), WindowConfig()):
        for name, value in vars(settings).items():
            parser.add_argument("--" + name.replace("_", "-"), type=type(value), default=value)
    args = vars(parser.parse_args())
    for key, cls in [("limits", Limits), ("window", WindowConfig)]:
        args[key] = cls(**{name: args.pop(name) for name in vars(cls())})
    print(json.dumps(run(**args), ensure_ascii=False, allow_nan=False, indent=2))


if __name__ == "__main__":
    main()
