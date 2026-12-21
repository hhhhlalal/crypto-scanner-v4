"""Walk-forward WAVE research on a private SQLite backup. No orders or policy writes."""

import argparse
import heapq
import json
import math
import time
from collections import Counter, defaultdict
from dataclasses import asdict, replace
from types import SimpleNamespace

from config import DATA_QUALITY, LEARNING, PAPER_PORTFOLIO, TRADE_LIFECYCLE
from learning.backtest import CostModel
from learning.wave.optimizer.entry import MODES, anchors, fine_case
from learning.wave.optimizer.guard import Guard, integrity
from learning.wave.optimizer.regime import History, candidates, regime
from learning.wave.optimizer.stops import after_exit, instrument_tick
from learning.wave.optimizer.targets import abstain, evaluate
from learning.wave.book import new_book, simulate
from learning.wave.cash import cash_parity
from learning.wave.entry import Limits, number
from learning.wave.health import settings_id
from learning.wave_lab import parity
from learning.wave.metrics import (
    compare,
    covered_days,
    daily_comparison,
    grouped,
    summarize,
)
from learning.wave.replay import replay
from learning.wave.risk import WindowConfig
from learning.wave.snapshot import locked_split, snapshot, verified


def horizon(conn, case):
    """A late import cannot teach a decision made before the import."""
    row = case.row
    start = row["signal_time_ms"]
    end = start + len(case.bars) * case.interval
    available = max(end + DATA_QUALITY.candle_close_grace_ms, row.get("terminal_known_at_ms") or 0)
    for tf in {"15m", row["timeframe"]}:
        stamp = conn.execute(
            """SELECT MAX(ingested_at_ms) FROM bars
            WHERE exchange=? AND symbol=? AND timeframe=? AND event_time_ms>=? AND event_time_ms<?""",
            (row["exchange"], row["symbol"], tf, start, end),
        ).fetchone()[0]
        available = max(available, stamp or 0)
    funding = conn.execute(
        """SELECT MAX(ingested_at_ms) FROM funding_rates
          WHERE exchange=? AND symbol=? AND funding_time_ms>? AND funding_time_ms<=?""",
        (row["exchange"], row["symbol"].split(":")[0].upper(), start, end),
    ).fetchone()[0]
    return max(available, funding or 0)


def unavailable(row):
    ctx, meta = anchors(row)
    if not meta or meta.get("unavailable"):
        return "missing_optimizer_snapshot"
    if not instrument_tick(row) or (number(ctx.get("atr")) or 0) <= 0:
        return "missing_atr_or_tick"
    if regime(row) == "unknown":
        return "missing_regime"
    return None


class Walk:
    """Resolve a policy at decision time. Future outcomes are quarantined until mature."""

    def __init__(self, tracker, *, limits, mode, matrix, early, history=None):
        self.tracker = tracker
        self.limits = limits
        self.mode = mode
        self.matrix = matrix
        self.early = early
        self.history = history or History()
        self.guard = Guard()
        self.pending = []
        self.reference = {}
        self.selected = {}
        self.cases = []
        self.original = []
        self.excluded = Counter()
        self.unavailable_symbols = defaultdict(Counter)
        self.decisions = Counter()
        self.details = []

    def flush(self, before):
        while self.pending and self.pending[0][0] < before:
            at, _, row, base, outcomes, path, train = heapq.heappop(self.pending)
            if train:
                self.history.learn(row, base, outcomes, at)
            self.guard.observe(at, path, base)

    def process(self, original, case, available, *, train, score):
        row = case.row
        stamp = row["signal_decided_at_ms"]
        self.flush(stamp)
        if available <= stamp:
            raise ValueError("Invalid observation horizon")
        plans = candidates(row, self.matrix)
        reason = self.guard.block(row)
        if reason or self.guard.trip:
            chosen, forecast = None, {"reason": reason or "guard_paused"}
        else:
            chosen, forecast = self.history.choose(row, plans)
        buffer = self.history.buffer(row)
        # Commit before reading a single future candle, never retry another zone.
        decision = {
            "id": case.key,
            "regime": regime(row),
            "side": row["side"],
            "symbol": row["symbol"],
            "decision_ms": stamp,
            "trained_through_ms": self.history.latest,
            "noise_atr": buffer,
            "choice": chosen.key if chosen else None,
            "forecast": forecast,
        }
        # A later settlement cannot turn missing funding into a measured zero.
        end = row["signal_time_ms"] + len(case.bars) * case.interval
        original = replace(original, row=dict(original.row, _research_horizon_ms=end))
        case = replace(case, row=dict(row, _research_horizon_ms=end))
        base = replay(self.tracker, original, "E0", self.limits)
        if base["plan_status"] == "UNKNOWN":
            self.excluded["unknown_E0"] += 1
            return
        if base["fill_time_ms"] is not None:
            base["post_exit"] = after_exit(original, base, original.row["take_profit_1"])
        outcomes = {
            p.key: evaluate(
                self.tracker,
                case,
                p,
                limits=self.limits,
                mode=self.mode,
                noise_atr=buffer,
                early=self.early,
            )
            for p in plans
            if not reason and (train or p == chosen)
        }
        selected = outcomes[chosen.key] if chosen else None
        if not reason and (train or chosen):
            heapq.heappush(self.pending, (available, case.key, row, base, outcomes, selected, train))
        if not score:
            return
        path = selected or abstain(case, forecast["reason"])
        self.decisions[chosen.key if chosen else forecast["reason"]] += 1
        self.details.append(
            dict(decision, path=path, baseline_r=base["net_r"], label_available_ms=available)
        )
        if path["plan_status"] == "UNKNOWN":
            self.excluded[path["reason"]] += 1
            return
        self.cases.append(case)
        self.original.append(original)
        self.reference[case.key] = base
        self.selected[case.key] = path

    def feed(self, conn, cases, cutoff, *, train, score):
        for original in cases:
            reason = unavailable(original.row)
            case = original
            if not reason and self.mode.startswith("mtf"):
                case = fine_case(conn, original)
                if case is None:
                    reason = "missing_1m_tape"
            if not reason:
                at = horizon(conn, case)
                if at >= cutoff:
                    reason = "late_label"
            if reason:
                self.excluded[reason] += 1
                self.unavailable_symbols[reason][original.row["symbol"]] += 1
                continue
            self.process(original, case, at, train=train, score=score)
        self.flush(cutoff)

    def report(self, daily, detail):
        book = new_book(self.tracker)

        def portfolio(cases, paths, name):
            return simulate(book, self.tracker, cases, paths, name, self.limits, WindowConfig(), daily)

        def totals(result):
            return {k: v for k, v in result.items() if not k.endswith("_by_id")}

        base = self.reference
        alt = self.selected
        ref_book = portfolio(self.original, base, "E0")
        alt_book = portfolio(self.cases, alt, "optimizer")
        delta = compare(base, alt)
        if self.cases:
            delta["daily"] = daily_comparison(
                self.cases, covered_days(self.tracker.store, self.cases), ref_book, alt_book, daily
            )
            delta["net_usdt"] = alt_book["net_usdt"] - ref_book["net_usdt"]
        result = {
            "paired_setups": len(alt),
            "guard": self.guard.report(),
            "unavailable": dict(self.excluded),
            "unavailable_by_symbol": {k: dict(v) for k, v in self.unavailable_symbols.items()},
            "training": dict(
                self.history.baseline.estimate(),
                ready=self.history.ready(),
                trained_through_ms=self.history.latest,
                minimum=asdict(self.history.minimum),
            ),
            "matrix": {"/".join(k): dict(
                v.report(), paired_vs_e0=self.history.lift_report(k)
            ) for k, v in sorted(self.history.stats.items())},
            "decisions": dict(self.decisions),
            "parity": parity(self.tracker, self.original, base, self.limits),
            "baseline": summarize(base.values()),
            "strategy": summarize(alt.values()),
            "breakdown": grouped(alt.values()),
            "paired": delta,
            "baseline_book": totals(ref_book),
            "book": totals(alt_book),
            "excursions": {
                "baseline": excursions(self.cases, base),
                "strategy": excursions(self.cases, alt),
            },
        }
        result["parity"]["cash"] = cash_parity(self.tracker.store, self.original, ref_book)
        if detail:
            result["paths"] = [
                dict(
                    item,
                    funded_net_usdt=alt_book.get("pnl_by_id", {}).get(item["id"]),
                    funded_risk_usdt=alt_book.get("risk_by_id", {}).get(item["id"]),
                )
                for item in self.details
            ]
        return result


def excursions(cases, paths):
    buckets = defaultdict(list)
    for case in cases:
        row = case.row
        p = paths[case.key]
        if p["fill_time_ms"] is not None:
            for k in (
                "all",
                row["side"],
                row["symbol"],
                regime(row),
                "grade_" + (row.get("setup_grade") or "?"),
            ):
                buckets[k].append(p)
    return {
        k: {
            "fills": len(paths),
            "mean_mae_r": sum(p["mae_r"] for p in paths) / len(paths),
            "mean_mfe_r": sum(p["mfe_r"] for p in paths) / len(paths),
            "post_stop": dict(Counter(p["post_exit"]["first"] for p in paths if p["post_exit"]["first"])),
            "no_followup": sum(not p["post_exit"]["bars"] for p in paths),
        }
        for k, paths in sorted(buckets.items())
    }


def evidence(report, holdout, status, coverage):
    """Conservative research screen, never a promotion or live trading signal."""
    reasons = []
    if coverage["source_ledger"].get("pending_funding"):
        reasons.append("pending_funding")
    if coverage["excluded"] or report["guard"]["blocked"]:
        reasons.append("incomplete_coverage")
    if not holdout:
        reasons.append("development_only")
    if status != "shadow":
        reasons.append(status)
    if not report["training"]["ready"]:
        reasons.append("training_not_ready")
    if not report["book"].get("funded"):
        reasons.append("no_funded_candidate")
    if report["parity"]["cash"]["status"] != "matched":
        reasons.append("cash_not_verified")
    if report["unavailable"]:
        reasons.append("missing_pairs")
    if any(report[k]["fills"] != report[k]["measured_funding"] for k in ("baseline", "strategy")):
        reasons.append("funding_not_measured")
    for unit, fields in (("bootstrap", ("net_r_per_setup", "delta_r_per_setup")),
                         ("daily", ("after_opex_usdt", "delta_usdt"))):
        bounds = report["paired"].get(unit, {}).get("ci95") or {}
        for k in fields:
            if not bounds.get(k) or not bounds[k][0] > 0:
                reasons.append("no_positive_lower_bound_" + k)
    return {"status": "inconclusive" if reasons else "eligible_for_stress_review", "reasons": reasons}


def run(
    database,
    *,
    strategy=LEARNING.strategy_version,
    policy=TRADE_LIFECYCLE.policy_version,
    mode="retest",
    matrix=False,
    early=False,
    daily_cost_usdt=0.0,
    holdout=False,
    expect_split=None,
    detail=False,
    as_of_ms=None,
    limits=Limits(),
):
    if mode not in MODES or daily_cost_usdt < 0 or not math.isfinite(daily_cost_usdt):
        raise ValueError("Invalid mode or operating cost")
    as_of = int(time.time() * 1000) if as_of_ms is None else int(as_of_ms)
    costs = CostModel(
        LEARNING.fee_bps_per_side, LEARNING.slippage_bps_per_side, LEARNING.funding_bps_per_8h
    )
    with snapshot(database, fingerprint=True) as store:
        tracker = SimpleNamespace(store=store, cost_model=costs)
        cases, coverage = verified(store, strategy, policy, as_of)
        config = dict(strategy=strategy, policy=policy, mode=mode, full_matrix=matrix, early=early,
                      daily_cost_usdt=float(daily_cost_usdt), limits=asdict(limits), costs=asdict(costs),
                      settings=settings_id(costs, TRADE_LIFECYCLE, PAPER_PORTFOLIO))
        development, test, lock = locked_split(store, cases, as_of, config, holdout, expect_split)
        boundary = lock["boundary_ms"]
        walk = Walk(tracker, limits=limits, mode=mode, matrix=matrix, early=early)
        with store._connect() as conn:
            walk.feed(conn, development, boundary or as_of + 1, train=True, score=not holdout)
            if holdout:
                walk.feed(conn, test, as_of + 1, train=False, score=True)
        report = walk.report(daily_cost_usdt, detail)
        status = "shadow" if walk.history.ready() and report["strategy"]["fills"] else "insufficient_data"
        blockers = integrity(coverage, report)
        if walk.guard.trip:
            status = "paused"
        if blockers:
            status = "unverified"
        return dict(
            status=status,
            integrity_blocks=blockers,
            auto_promote=False,
            paper_only=True,
            as_of_ms=as_of,
            config=config,
            evidence=evidence(report, holdout, status, coverage),
            split=lock,
            coverage=coverage,
            **report,
        )


def main():
    from learning.paper_lab.registry import guard
    guard()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database")
    parser.add_argument("--strategy", default=LEARNING.strategy_version)
    parser.add_argument("--policy", default=TRADE_LIFECYCLE.policy_version)
    parser.add_argument("--mode", choices=MODES, default="retest")
    parser.add_argument("--daily-cost-usdt", type=float, default=0.0)
    parser.add_argument("--as-of-ms", type=int)
    parser.add_argument(
        "--matrix", action="store_true", help="Research all available plans, up to 36 per setup"
    )
    parser.add_argument(
        "--early", action="store_true", help="Exit at next open on a volume-confirmed structure failure"
    )
    parser.add_argument(
        "--holdout", action="store_true", help="Score the sealed last 15 percent with frozen estimates"
    )
    parser.add_argument("--expect-split", help="Development split.sha256 for this exact snapshot and settings")
    parser.add_argument("--detail", action="store_true")
    print(json.dumps(run(**vars(parser.parse_args())), allow_nan=False, indent=2))


if __name__ == "__main__":
    main()
