"""Separate preflight refusals, executable quotes and portfolio decisions by account."""

from collections import Counter, defaultdict

from learning.tracking.helpers import _json_dict


def category(status):
    if status in ("OPEN", "CLOSED"):
        return "funded"
    if status in ("RESEARCH_ONLY_MISSING_INPUTS", "BLOCKED_MISSING_MARKS"):
        return "missing_inputs"
    if status == "REJECTED_EXCHANGE_RULES":
        return "exchange_rules"
    if status in (
        "REJECTED_NO_FREE_MARGIN",
        "BLOCKED_CORRELATION",
        "BLOCKED_PORTFOLIO_RISK",
        "BLOCKED_CIRCUIT_BREAKER",
        "BLOCKED_STRESS_LOSS",
    ):
        return "capital_or_risk"
    return "other"


def attribution(db, start, end):
    """Decision cohort, inclusive like scalp(). Outcomes observed up to the snapshot."""
    preflight, evidence, accounts = Counter(), Counter(), defaultdict(Counter)
    for reason, n in db.execute(
        """SELECT reason,COUNT(*) FROM paper_signal_decisions
           WHERE strategy_type='SCALP' AND signal_decided_at_ms BETWEEN ? AND ?
           AND outcome='rejected_exchange_rules' GROUP BY reason""",
        (start, end),
    ):
        preflight[reason or "unspecified"] += n
    fills, recorded = set(), set()
    for key, fill, model, raw in db.execute(
        """SELECT t.paper_trade_id,t.fill_time_ms,t.execution_model,e.metadata_json
           FROM paper_trades t LEFT JOIN paper_trade_events e
           ON e.paper_trade_id=t.paper_trade_id AND e.event_type='ENTRY_FILLED'
           AND e.event_time_ms=t.fill_time_ms
           WHERE t.strategy_type='SCALP' AND t.signal_decided_at_ms BETWEEN ? AND ?""",
        (start, end),
    ):
        event = _json_dict(raw)
        if fill is None:
            evidence["no_fill"] += 1
        else:
            recorded.add(key)
        if (
            fill is not None
            and model == "bid-ask-single-entry-v1"
            and event.get("execution_model") == model
            and event.get("fill_type") == "executable_quote"
        ):
            fills.add(key)
    evidence["unverified_fill"] = len(recorded - fills)
    evidence["executable_quote"] = len(fills)
    assigned = set()
    for key, account, status in db.execute(
        """SELECT t.paper_trade_id,p.account_id,p.allocation_status FROM paper_trades t
           JOIN paper_portfolio_positions p ON p.paper_trade_id=t.paper_trade_id
           WHERE t.strategy_type='SCALP' AND t.signal_decided_at_ms BETWEEN ? AND ?""",
        (start, end),
    ):
        if key in fills:
            assigned.add(key)
            accounts[account][category(status)] += 1
    return {
        "preflight_exchange_rules": dict(preflight),
        "evidence": dict(evidence),
        "quote_without_allocation": len(fills - assigned),
        "quote_allocations": dict(accounts),
    }
