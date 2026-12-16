"""Operating-cost sensitivity of sealed paired ledgers, never a promotion path."""
from __future__ import annotations

import math

from learning.economics.evidence import DAY_MS, evaluate_economic_evidence
from learning.research.economic_portfolio import verify_portfolio_report

BRANCHES = ("baseline", "candidate")


def summarize(days, daily_cost):
    """One operating charge per represented UTC date, including no-trade dates."""
    values = [value - daily_cost for value in days]
    total = math.fsum(values)
    gains = sorted((v for v in values if v > 0), reverse=True)
    cumulative = peak = 0.
    underwater = longest = 0
    for value in values:
        cumulative += value
        peak = max(peak, cumulative)
        underwater = underwater + 1 if cumulative < peak else 0
        longest = max(longest, underwater)
    rolling = [math.fsum(values[i-30:i]) for i in range(30, len(values)+1)]
    return dict(days=len(values), net_after_operations_usdt=total,
                mean_per_day_usdt=total/len(values) if values else None,
                longest_underwater_days=longest, current_underwater_days=underwater,
                top5_share_of_positive_pnl=sum(gains[:5])/sum(gains) if gains else None,
                rolling_30d_windows=len(rolling),
                worst_30d_usdt=min(rolling) if rolling else None,
                positive_30d_share=sum(v > 0 for v in rolling)/len(rolling) if rolling else None)


def analyze(report, daily_cost, registration=None):
    verify_portfolio_report(report)
    if type(daily_cost) not in (int, float) or not math.isfinite(daily_cost) or daily_cost < 0:
        raise ValueError("Expected finite nonnegative daily operating cost")
    blockers = set(report["coverage"]["blocking_reasons"])
    if not report["coverage"].get("eligible_for_economic_evidence"):
        blockers.add("ineligible_coverage")
    if report["source"] not in ("observed_feed", "prospective_capture"):
        blockers.add("unobserved_source")
    if not report.get("sealed_cohort"):
        blockers.add("unsealed_cohort")
    blocks = report["paired_blocks"]
    stamps = [row["block_start_ms"] for row in blocks]
    if not stamps or any(b-a != DAY_MS for a, b in zip(stamps, stamps[1:])):
        blockers.add("missing_calendar_blocks")
    by_branch = {}
    for name in BRANCHES:
        branch = report["branches"][name]
        observed = {p["received_ms"] // DAY_MS * DAY_MS for p in branch.get("equity_curve", [])}
        if set(stamps) != observed:
            blockers.add("unobserved_calendar_days")
        series = [float(row[name+"_pnl_usdt"]) for row in blocks]
        if not math.isclose(math.fsum(series), branch["metrics"]["net_pnl_usdt"],
                            rel_tol=0, abs_tol=1e-6):
            raise ValueError("Daily PnL does not reconcile with the ledger summary")
        if not blockers.intersection({"unobserved_calendar_days", "missing_calendar_blocks"}):
            by_branch[name] = summarize(series, daily_cost)
    if len(by_branch) < 2:
        by_branch = {}
    stress = []
    for scenario in report["stress"]:
        costs = scenario["extra_roundtrip_bps"]
        if not all(branch["coverage"].get("eligible_for_economic_evidence")
                   for branch in scenario["branches"].values()):
            blockers.add("incomplete_stress_coverage")
        metrics = scenario["branches"]["candidate"]["metrics"]
        net = metrics["net_pnl_usdt"] - len(blocks) * daily_cost
        if net <= 0:
            blockers.add("stress_after_operations_not_positive")
        stress.append(dict(extra_roundtrip_bps=costs, net_after_operations_usdt=net,
                           closed_positions=metrics["closed_positions"]))
    if sorted(s["extra_roundtrip_bps"] for s in stress) != [6, 12]:
        blockers.add("missing_cost_stress")
    lower = None
    if registration is None:
        blockers.add("missing_preregistration")
    else:
        result = evaluate_economic_evidence(report, registration)
        blockers.update(result["blocking_reasons"])
        if sorted(s.get("extra_roundtrip_bps", -1) for s in registration.get("stress", [])) != [6, 12]:
            blockers.add("incomplete_stress_registration")
        if result.get("ci") and by_branch:
            lower = result["ci"]["candidate_lower_usdt"] - daily_cost
        if lower is None or lower <= 0:
            blockers.add("nonpositive_or_missing_daily_lower_bound_after_operations")
    return dict(version="paper-stability-v1", source_report_hash=report["report_hash"],
                source=report["source"], daily_cost_usdt=daily_cost, branches=by_branch,
                stress=stress, candidate_lower_usdt_per_day_after_operations=lower,
                blocking_reasons=sorted(blockers), status="blocked" if blockers else "diagnostic_only",
                auto_promote=False, paper_ready=False)
