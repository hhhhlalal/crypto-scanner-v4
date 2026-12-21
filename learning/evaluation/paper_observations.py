"""Read-only Alpha.37B diagnostics. R6 measures signed price moves, never trading PnL."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3
from statistics import fmean

from learning.capture.paper_observer import read
from learning.tracking.signal_clock import capital_clock

H12 = 43_200_000
DAY = 86_400_000


def summary(samples):
    if not samples:
        return None
    days = defaultdict(list)
    for stamp, value in samples:
        days[stamp//DAY].append(value)
    return dict(signals=len(samples), days=len(days), signal_weighted_bps=fmean(x for _, x in samples),
                day_weighted_bps=fmean(fmean(group) for group in days.values()))


def r6(scans, *, examples=None):
    """Match peers BEFORE checking future availability. Never reselect around a missing label."""
    prices, used = {}, set()
    missing, comparisons = Counter(), defaultdict(list)
    pairs = []
    labels = {side: Counter() for side in ("LONG", "SHORT")}
    for scan in sorted(scans, key=lambda s: s["rows"][0]["decision_ms"] if s["rows"] else 0):
        valid = []
        peers = defaultdict(list)
        for r in scan["rows"]:
            if r["invalid"]:
                missing[r["invalid"]] += 1
                continue
            key = r["symbol"], r["close_ms"]
            if not (r["close_ms"] <= r["received_ms"] <= r["decision_ms"]
                    and math.isfinite(r["price"]) and r["price"] > 0):
                missing["invalid_observation"] += 1
                continue
            valid.append(r)
            prices.setdefault(key, r)
            if r["verdict"] == "NEUTRAL" and r["asset"]:
                peers[r["close_ms"], r["asset"], r["atr_bucket"]].append(r)
        for r in valid:
            key = r["symbol"], r["close_ms"]
            if key in used or r["side"] not in ("LONG", "SHORT"):
                continue
            if r["verdict"] == "NEUTRAL":
                continue
            used.add(key)
            group = peers[r["close_ms"], r["asset"], r["atr_bucket"]]
            pairs.append((r, [peer for peer in group if peer["symbol"] != r["symbol"]
                              and peer["decision_ms"] == r["decision_ms"]]))

    def move(a):
        b = prices.get((a["symbol"], a["close_ms"]+H12))
        if not b or b["received_ms"] <= a["decision_ms"] or b["decision_ms"] <= a["decision_ms"]:
            return None
        return (b["price"]/a["price"] - 1)*10000

    for r, controls in pairs:
        sign = 1 if r["side"] == "LONG" else -1
        stamp = r["decision_ms"]
        counts = labels[r["side"]]
        counts["candidates"] += 1
        delta = move(r)
        if delta is None:
            missing["no_12h_label"] += 1
            continue
        counts["priced"] += 1
        counts["price_up"] += delta > 0
        counts["flat"] += delta == 0
        counts["direction_correct"] += sign * delta > 0
        if examples is not None and r.get("score") is not None:
            known = prices[r["symbol"], r["close_ms"]+H12]["decision_ms"]
            examples.append((stamp, known, [r["score"], r["atr"]/r["price"], sign], int(delta > 0)))
        for name, x in (("direction", sign*delta), ("always_long", delta), ("always_short", -delta),
                        ("vs_long", (sign-1)*delta), ("vs_short", (sign+1)*delta)):
            comparisons[name].append((stamp, x))
        cohort = [move(peer) for peer in controls]
        if not cohort:
            missing["no_neutral_match"] += 1
        elif None in cohort:
            missing["incomplete_neutral_labels"] += 1
        else:
            relative = sign * (delta - fmean(cohort))
            comparisons["vs_neutral"].append((stamp, relative))
            counts["matched"] += 1
            counts["beats_neutral"] += relative > 0
    by_side = {}
    for side, counts in labels.items():
        result = {k: counts[k] for k in ("candidates", "priced", "price_up", "flat",
                                        "direction_correct", "matched", "beats_neutral")}
        for label in ("price_up", "direction_correct", "beats_neutral"):
            n = counts["matched" if label == "beats_neutral" else "priced"]
            result[label + "_rate"] = counts[label] / n if n else None
        by_side[side] = result
    return dict(candidates=len(pairs), labels_by_side=by_side, missing=dict(missing), horizon="12h_from_closed_bar",
                **{k: summary(comparisons[k]) for k in
                   ("direction", "always_long", "always_short", "vs_long", "vs_short", "vs_neutral")})


def funnel(scans, db, *, end=None):
    from learning.evaluation.wave_funnel import measure
    return measure(scans, db, end=end)


def scalp(db, start, end):
    reasons, clocks, allocations, waits = Counter(), Counter(), Counter(), Counter()
    for outcome, reason, one, five, at, cutoff in db.execute(
        """SELECT outcome,reason,fine_1m_close_ms,fine_5m_close_ms,signal_decided_at_ms,fine_data_cutoff_ms
           FROM paper_signal_decisions WHERE strategy_type='SCALP' AND signal_decided_at_ms BETWEEN ? AND ?""",
        (start, end)):
        reasons[reason or outcome] += 1
        _, problem = capital_clock(one, five, at, cutoff)
        clocks[problem or ("unknown" if one is None else "current")] += 1
    for status, wait in db.execute(
        """SELECT t.status,EXISTS(SELECT 1 FROM paper_trade_events e
            WHERE e.paper_trade_id=t.paper_trade_id AND e.event_type='ENTRY_DEPTH_WAIT')
            FROM paper_trades t WHERE t.strategy_type='SCALP' AND t.signal_decided_at_ms BETWEEN ? AND ?""",
        (start, end)):
        if wait:
            waits[status] += 1
    for allocated, total in db.execute(
        """SELECT p.allocation_status,COUNT(*) FROM paper_trades t
            LEFT JOIN paper_portfolio_positions p ON t.paper_trade_id=p.paper_trade_id
            WHERE t.strategy_type='SCALP' AND t.signal_decided_at_ms BETWEEN ? AND ?
            GROUP BY p.allocation_status""", (start, end)):
        allocations[allocated or "not_allocated"] += total
    from learning.evaluation.scalp_capital import attribution
    return dict(capital=attribution(db, start, end),
                decisions=dict(reasons), clock=dict(clocks), allocation_by_account=dict(allocations),
                depth_wait_to_state=dict(waits))


def pct(values):
    ordered = sorted(values)
    return dict(n=len(ordered), **{f"p{p}": ordered[math.ceil(len(ordered)*p/100)-1] for p in (50, 95, 99)})


def timing(path):
    groups, cache = defaultdict(lambda: defaultdict(list)), defaultdict(Counter)
    load = defaultdict(list)
    losses, refresh, funnel_counts = Counter(), Counter(), Counter()
    stamps = []
    stop = 0
    for item in read(path, "cycle"):
        stamps.append(item["stamp"])
        stop = max(stop, item["stamp"]+math.ceil(item["phases"]["total"]))
        minute = item["stamp"]//60000 % 15
        for phase, duration in item["phases"].items():
            groups[minute][phase].append(duration)
        load[f"{'zero' if not minute else 'other'}:{item['symbols']}"].append(item["phases"]["total"])
        cache[minute].update(item.get("ta_cache") or {})
        cache[minute]["symbols"] += item["symbols"]
        losses |= Counter(item["losses"])
        refresh.update(item["refresh"])
        funnel_counts.update(item["scalp"])
    for item in read(path, "quote_timing"):
        losses |= Counter(item.get("losses", {}))
        for stamp, queued, matching, wait in item["samples"]:
            bucket = groups[stamp//60000 % 15]
            for phase, value in zip(("quote_queue", "matching", "db_wait"), (queued, matching, wait)):
                bucket[phase].append(value)
    for item in cache.values():
        item["reuse_share"] = item["reused"]/item["total"] if item["total"] else None
    return dict(by_minute={m: {k: pct(v) for k, v in group.items()} for m, group in groups.items()},
                symbols_and_cache=cache, losses=losses, refresh=refresh, scalp=funnel_counts,
                by_load={k: pct(v) for k, v in load.items()}, db_bytes=Path(path).stat().st_size,
                first_ms=min(stamps) if stamps else None, last_ms=stop if stamps else None,
                span_ms=max(stamps)-min(stamps) if stamps else None)


def compare_load(current, baseline):
    report = {}
    for load, item in current.items():
        ref = baseline.get(load)
        if not ref or min(item["n"], ref["n"]) < 20 or not ref["p95"]:
            report[load] = None
        else:
            ratio = item["p95"]/ref["p95"]
            report[load] = dict(change_pct=(ratio-1)*100, stop=ratio > 1.1)
    return report


def report(path, paper, baseline=None):
    scopes = defaultdict(list)
    for scan in read(path, "wave"):
        # Drop large feature vectors before retaining the rows for the 12h join.
        for row in scan["rows"]:
            for field in ("features", "inputs", "cost", "blocking_ids"):
                row.pop(field, None)
        scopes[scan["scope"]].append(scan)
    metrics = timing(path)
    comparison = compare_load(metrics["by_load"], timing(baseline)["by_load"]) if baseline else None
    with closing(sqlite3.connect(Path(paper).resolve(strict=True).as_uri()+"?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        studies = {key: dict(funnel=funnel(scans, db), r6=r6(scans)) for key, scans in scopes.items()}
        activity = scalp(db, metrics["first_ms"], metrics["last_ms"]) if metrics["first_ms"] else None
    return dict(status="diagnostic_only", wave=studies, scalp=activity, timings_ms=metrics, p95_change=comparison)


if __name__ == "__main__":
    from learning.paper_lab.registry import guard
    guard()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("journal")
    parser.add_argument("paper")
    parser.add_argument("--baseline")
    args = parser.parse_args()
    print(json.dumps(report(args.journal, args.paper, args.baseline), allow_nan=False, indent=2))
