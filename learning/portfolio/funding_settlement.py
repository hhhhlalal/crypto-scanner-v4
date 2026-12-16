"""Funding from exchange settlements in the account ledger (funding-settlements-v1).

At settlement a position books its funding as one ``FUNDING`` row, leg
``estimate``, taken from the tracker's cost model (``paper_trades.funding_cost_pct``).
Once the stored exchange funding history covers the whole hold, with a rate and
a mark price for every settlement, the estimate is reversed once by an
``ADJUSTMENT`` and each settlement gets its own ``FUNDING`` row:

    cash = -side x base quantity held at the settlement x mark x rate

The base quantity is the filled contracts times the contract size, and only the
remainder after a partial take-profit. Coverage needs a settlement after the
exit (so the history was read past it) and no gap between the fill, the
settlements and that later settlement longer than 1.5 funding intervals.

Rows carry ``known_at_ms`` = when the reconciliation ran, so a balance read as
known at an earlier decision is unchanged. Re-running books nothing twice.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from learning.portfolio import account_ledger

# v2 (R2a): a mark published later by another source, with that source and when it
# was known, completes a settlement stored without one; marks that disagree keep the estimate.
FUNDING_SETTLEMENTS_VERSION = "funding-settlements-v3"
ESTIMATE_LEG = "estimate"


def enabled(config: Any) -> bool:
    return bool(getattr(config, "funding_from_settlements", True))


def estimate_usdt(position: Any, trade: Any) -> Optional[float]:
    """Signed funding the tracker charged, in USDT (negative = paid), or None."""
    keys = trade.keys() if hasattr(trade, "keys") else ()
    pct = trade["funding_cost_pct"] if "funding_cost_pct" in keys else None
    entry = trade["actual_entry_price"] if "actual_entry_price" in keys else None
    if pct is None or not entry:
        return None
    risk_pct = abs(float(entry) - float(trade["stop_loss"])) / float(entry) * 100.0
    if risk_pct <= 0:
        return None
    # cost_r = cost_pct / risk_pct, and the account books actual_risk x cost_r.
    return -float(position["actual_risk_usdt"] or 0.0) * float(pct) / risk_pct


def _rules(position: Any) -> Dict[str, Any]:
    try:
        execution = json.loads(position["execution_json"] or "{}")
    except (TypeError, ValueError):
        execution = {}
    rules = execution.get("rules") if isinstance(execution, dict) else None
    return rules if isinstance(rules, dict) else {}


def held_base_quantity(position: Any, trade: Any, settlement_ms: int) -> Optional[float]:
    contracts = position["filled_contracts"]
    if contracts is None:
        return None
    size = float(_rules(position).get("contract_size") or 1.0)
    held = float(contracts)
    partial_ms = trade["partial_time_ms"]
    if partial_ms is not None and int(settlement_ms) > int(partial_ms):
        remaining = trade["remaining_quantity"] if "remaining_quantity" in trade.keys() else None
        if remaining is not None:
            held = float(remaining)
        else:
            fraction = trade["partial_fraction_applied"]
            if fraction is None:
                fraction = trade["partial_tp_fraction"]
            held = held * (1.0 - float(fraction or 0.0))
    return held * size


def covered_settlements(conn: Any, trade: Any, *, known_by_ms: Optional[int] = None) -> Optional[List[Any]]:
    """Settlements in (fill, exit] if the stored history covers the hold, else None.

    funding-schedule-v1: a conflict recorded for any settlement in the hold keeps
    the estimate (None). A contract delisted after the exit has no later
    settlement; its delisting time stands in for one.
    """
    from learning.sources import funding_schedule

    symbol = str(trade["symbol"]).split(":", 1)[0].upper()
    fill, exit_ms = int(trade["fill_time_ms"]), int(trade["exit_time_ms"])
    interval_ms = float(trade["funding_interval_hours"] or 8.0) * 3_600_000.0
    max_gap = interval_ms * 1.5
    schedule = funding_schedule.schedule_for(conn, str(trade["exchange"]), [symbol],
                                             fill - int(max_gap), exit_ms + int(max_gap),
                                             known_by_ms=known_by_ms)
    if schedule["lifecycle_conflict"] or funding_schedule.window_conflicts(
            schedule["conflict_ms"], fill, exit_ms, funding_schedule.SAME_SETTLEMENT_MS):
        return None
    rows = conn.execute(
        """SELECT funding_time_ms, funding_rate, mark_price, ingested_at_ms FROM funding_rates
           WHERE exchange=? AND symbol=? AND funding_time_ms>? AND funding_time_ms<=?
           ORDER BY funding_time_ms""",
        (trade["exchange"], symbol, fill, exit_ms)).fetchall()
    after = conn.execute(
        """SELECT funding_time_ms, ingested_at_ms FROM funding_rates WHERE exchange=? AND symbol=?
           AND funding_time_ms>? ORDER BY funding_time_ms LIMIT 1""",
        (trade["exchange"], symbol, exit_ms)).fetchone()
    if funding_schedule.window_conflicts(schedule.get("mark_conflict_ms", []), fill, exit_ms,
                                         funding_schedule.SAME_SETTLEMENT_MS):
        return None  # sources disagree on a mark the cash depends on
    delisted = schedule["delisted_at_ms"]
    if after is not None:
        last = int(after["funding_time_ms"])
    elif delisted is not None and exit_ms <= int(delisted):
        last = int(delisted)
    else:
        return None
    # Even a preloaded archive may not certify the next settlement before it happens.
    if known_by_ms is not None:
        if last > known_by_ms or any(int(r["ingested_at_ms"]) > known_by_ms for r in rows):
            return None
        if after is not None and int(after["ingested_at_ms"]) > known_by_ms:
            return None
    points = [fill] + [int(row["funding_time_ms"]) for row in rows] + [last]
    if any(b - a > max_gap for a, b in zip(points, points[1:])):
        return None
    # R2a: a mark that arrived after the rate, with its source, completes the row.
    supplied = funding_schedule.supplemented_marks(
        conn, str(trade["exchange"]), symbol,
        [int(row["funding_time_ms"]) for row in rows if row["mark_price"] is None], known_by_ms=known_by_ms)
    completed = []
    for row in rows:
        item = dict(row)
        if item["mark_price"] is None:
            item["mark_price"] = supplied.get(int(item["funding_time_ms"]))
        completed.append(item)
    if any(row["mark_price"] is None or float(row["mark_price"]) <= 0 for row in completed):
        return None
    return completed


def _disputes(conn: Any, account_id: Any, cutoff: int) -> Dict[str, int]:
    """First known conflict per exposed trade. No ledger scan on clean feeds."""
    from learning.sources import funding_schedule

    if not funding_schedule._has_table(conn, "funding_conflicts"):
        return {}
    if not conn.execute("SELECT 1 FROM funding_conflicts LIMIT 1").fetchone():
        return {}
    tolerance = funding_schedule.SAME_SETTLEMENT_MS
    return dict(conn.execute(
        """SELECT p.paper_trade_id, MIN(c.recorded_at_ms)
           FROM paper_portfolio_positions p
           JOIN paper_trades t ON p.paper_trade_id=t.paper_trade_id
           JOIN funding_conflicts c ON c.exchange=t.exchange
            AND c.symbol=upper(substr(t.symbol,1,instr(t.symbol||':',':')-1))
            AND c.funding_time_ms > t.fill_time_ms - ?
            AND c.funding_time_ms <= t.exit_time_ms + ?
           WHERE p.account_id=? AND p.allocation_status='CLOSED'
             AND c.recorded_at_ms<=? AND t.exit_time_ms<=?
           GROUP BY p.paper_trade_id""", (tolerance, tolerance, str(account_id), cutoff, cutoff)))


def _restore_disputed(conn: Any, account_id: Any, now_ms: int, cutoff: int):
    """Compensate each measured flow and the original estimate reversal once.

    Preserve their occurrence times. The restoration becomes visible only
    at the sync that observes the disagreement. Caller owns the transaction.
    """
    restored, total = 0, 0.0
    for tid, received in _disputes(conn, account_id, cutoff).items():
        event = conn.execute(
            """SELECT event_time_ms FROM paper_portfolio_events
               WHERE account_id=? AND paper_trade_id=? AND event_type='FUNDING_RECONCILED'
                 AND NOT EXISTS (SELECT 1 FROM paper_portfolio_events
                                 WHERE account_id=? AND paper_trade_id=? AND event_type='FUNDING_DISPUTED')""",
            (account_id, tid, account_id, tid)).fetchone()
        if event is None:
            continue
        # Do not compensate independent fee or manual corrections.
        rows = conn.execute(
            """SELECT l.entry_id, l.amount_usdt, l.known_at_ms FROM paper_account_ledger l
               LEFT JOIN paper_account_ledger orig ON orig.entry_id=l.reverses_entry_id
               WHERE l.account_id=? AND l.paper_trade_id=?
                 AND ((l.kind='FUNDING' AND l.leg LIKE 'settlement:%')
                   OR (l.kind='ADJUSTMENT' AND orig.kind='FUNDING' AND orig.leg=?))
                 AND NOT EXISTS (SELECT 1 FROM paper_account_ledger r
                                 WHERE r.reverses_entry_id=l.entry_id)""",
            (account_id, tid, ESTIMATE_LEG)).fetchall()
        if not rows or max(row[2] for row in rows) > cutoff:
            continue
        known = max(now_ms, received, max(row[2] for row in rows))
        delta = -sum(row[1] for row in rows)
        for entry_id, _, _ in rows:
            account_ledger.compensate(conn, entry_id, known_at_ms=known,
                                      reason="funding_source_conflict")
        conn.execute("""UPDATE paper_accounts SET realized_balance_usdt=realized_balance_usdt+?,
                        updated_at_ms=? WHERE account_id=?""", (delta, known, account_id))
        conn.execute(
            """INSERT INTO paper_portfolio_events(
                   account_id, paper_trade_id, event_type, event_time_ms, amount_usdt,
                   balance_after_usdt, metadata_json, created_at_ms)
               SELECT account_id, ?, 'FUNDING_DISPUTED', ?, ?, realized_balance_usdt, ?, ?
               FROM paper_accounts WHERE account_id=?""",
            (tid, event[0], delta, json.dumps({"conflict_received_ms": received,
                                              "version": FUNDING_SETTLEMENTS_VERSION}), known, account_id))
        restored += 1
        total += delta
    return restored, total


def reconcile_closed(portfolio: Any, conn: Any, now_ms: int, *, replay: bool = False) -> Dict[str, Any]:
    """Replace funding estimates of closed positions with exchange settlements."""
    account_id = portfolio.account_id
    pending = conn.execute(
        """SELECT l.entry_id, l.paper_trade_id, l.amount_usdt, l.occurred_at_ms, l.known_at_ms, l.strategy
           FROM paper_account_ledger l
           WHERE l.account_id=? AND l.kind='FUNDING' AND l.leg=?
             AND NOT EXISTS (SELECT 1 FROM paper_account_ledger r
                             WHERE r.reverses_entry_id=l.entry_id)""",
        (str(account_id), ESTIMATE_LEG)).fetchall()
    reconciled = 0
    restored, delta_total = _restore_disputed(conn, account_id, int(now_ms), int(now_ms) if replay else 2**62)
    for estimate in pending:
        trade_id = estimate["paper_trade_id"]
        trade = conn.execute("SELECT * FROM paper_trades WHERE paper_trade_id=?", (trade_id,)).fetchone()
        position = conn.execute(
            """SELECT * FROM paper_portfolio_positions WHERE account_id=? AND paper_trade_id=?""",
            (account_id, trade_id)).fetchone()
        if trade is None or position is None or trade["fill_time_ms"] is None or trade["exit_time_ms"] is None:
            continue
        settlements = covered_settlements(conn, trade, known_by_ms=now_ms if replay else None)
        if settlements is None:
            continue
        flows = []
        for row in settlements:
            held = held_base_quantity(position, trade, int(row["funding_time_ms"]))
            if held is None:
                flows = None
                break
            flows.append((row, held, account_ledger.funding_cash_flow(
                trade["side"], held, float(row["mark_price"]), float(row["funding_rate"]))))
        if flows is None:
            continue
        known = max(int(now_ms), int(estimate["occurred_at_ms"]), int(estimate["known_at_ms"]))
        common = dict(account_id=account_id, paper_trade_id=trade_id, known_at_ms=known,
                      side=str(trade["side"]), strategy=estimate["strategy"])
        measured = 0.0
        for row, held, cash in flows:
            account_ledger.record(
                conn, kind="FUNDING", leg=f"settlement:{int(row['funding_time_ms'])}",
                occurred_at_ms=int(row["funding_time_ms"]), amount_usdt=cash,
                source="exchange_funding_settlement", quantity=held,
                price=float(row["mark_price"]),
                metadata={"rate": float(row["funding_rate"]), "version": FUNDING_SETTLEMENTS_VERSION},
                **common)
            measured += cash
        account_ledger.compensate(conn, estimate["entry_id"], known_at_ms=known,
                                  reason=f"{FUNDING_SETTLEMENTS_VERSION}: replaced by "
                                         f"{len(flows)} exchange settlements")
        delta = measured - float(estimate["amount_usdt"])
        conn.execute(
            """UPDATE paper_accounts SET realized_balance_usdt=realized_balance_usdt+?, updated_at_ms=?
               WHERE account_id=?""", (delta, int(now_ms), account_id))
        conn.execute(
            """INSERT OR IGNORE INTO paper_portfolio_events(
                   account_id, paper_trade_id, event_type, event_time_ms, amount_usdt,
                   balance_after_usdt, metadata_json, created_at_ms)
               SELECT ?, ?, 'FUNDING_RECONCILED', ?, ?, realized_balance_usdt, ?, ?
               FROM paper_accounts WHERE account_id=?""",
            (account_id, trade_id, int(trade["exit_time_ms"]), delta,
             json.dumps({"estimate_usdt": float(estimate["amount_usdt"]), "settled_usdt": measured,
                         "settlements": len(flows), "version": FUNDING_SETTLEMENTS_VERSION},
                        sort_keys=True), int(now_ms), account_id))
        reconciled += 1
        delta_total += delta
    return {"version": FUNDING_SETTLEMENTS_VERSION, "reconciled_positions": reconciled,
            "restored_estimates": restored, "balance_change_usdt": delta_total}


def summary(conn: Any, account_id: Any, *, known_by_ms: Optional[int] = None) -> Dict[str, Any]:
    """Funding block for reports: estimated vs settled, per position."""
    cutoff = int(known_by_ms) if known_by_ms is not None else 2**62
    rows = conn.execute(
        """SELECT l.paper_trade_id,
                  SUM(CASE WHEN l.leg=? THEN l.amount_usdt ELSE 0 END) AS estimate_usdt,
                  SUM(CASE WHEN l.leg LIKE 'settlement:%' THEN l.amount_usdt ELSE 0 END) AS settled_usdt,
                  SUM(CASE WHEN l.leg LIKE 'settlement:%' THEN 1 ELSE 0 END) AS settlements,
                  MAX(CASE WHEN EXISTS (SELECT 1 FROM paper_account_ledger r
                                        WHERE r.reverses_entry_id=l.entry_id AND r.known_at_ms<=?) THEN 1 ELSE 0 END) AS replaced
           FROM paper_account_ledger l
           WHERE l.account_id=? AND l.kind='FUNDING' AND l.known_at_ms<=?
           GROUP BY l.paper_trade_id""",
        (ESTIMATE_LEG, cutoff, str(account_id), cutoff)).fetchall()
    conflicts = _disputes(conn, account_id, cutoff)
    disputed = sorted(row["paper_trade_id"] for row in rows if row["paper_trade_id"] in conflicts)
    settled = [row for row in rows if row["replaced"] and row["paper_trade_id"] not in conflicts]
    estimated = [row for row in rows if not row["replaced"] or row["paper_trade_id"] in conflicts]
    return {
        "version": FUNDING_SETTLEMENTS_VERSION,
        "conflicted_trade_ids": disputed,
        "settled_positions": len(settled),
        "estimated_positions": len(estimated),
        "settled_funding_usdt": sum(float(row["settled_usdt"]) for row in settled),
        "estimated_funding_usdt": sum(float(row["estimate_usdt"]) for row in estimated),
        "settled_trade_ids": sorted(str(row["paper_trade_id"]) for row in settled),
    }
