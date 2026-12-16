"""P1.2 · opportunity-accounting-v1: one final state per opportunity, money
checked against the ledger, and the gap between two branches split by cause.

This module only reads what a portfolio replay already produced. It changes no
trading path, no sizing and no admission rule. Rollback is removing the calls
in ``learning.economic_portfolio``; saved reports without these fields still
verify.

Branch difference, for positions closed in a branch:

* both branches closed the opportunity: the candidate's net P&L is split into
  ``sizing`` (baseline P&L scaled to the candidate's quantity), ``cost`` (the
  candidate's costs against the baseline's costs at the candidate's quantity)
  and ``fill_and_path`` (gross P&L the scaling does not explain);
* only one branch closed it: the amount goes to ``displaced`` when the other
  branch filled the same opportunity but the account state refused it
  (margin, risk budget, correlation or breaker, or a size cut to the remaining
  risk budget that fell under the contract minimum), to ``unsettled`` when the
  other branch still holds it open, and to ``selection`` otherwise.

The parts add up to the total difference exactly; ``check_usdt`` shows it.
"""
from __future__ import annotations

import math
from collections import Counter
from typing import Any, Dict, Iterable, List, Mapping, Optional

VERSION = "opportunity-accounting-v2"
TOP_N = 5
HOUR_MS = 3_600_000

# Lý do tài khoản từ chối một lệnh đã khớp ảo vì trạng thái của chính tài khoản
# (vốn, ngân sách rủi ro, tương quan, ngắt). Lệnh khác đang giữ chỗ.
ACCOUNT_STATE_REASONS = frozenset({
    "REJECTED_NO_FREE_MARGIN", "BLOCKED_PORTFOLIO_RISK",
    "BLOCKED_CORRELATION", "BLOCKED_CIRCUIT_BREAKER", "BLOCKED_STRESS_LOSS",
})
# Trạng thái cuối. ``final`` sai nghĩa là kết quả còn chờ thời gian.
STATES = {
    "captured_non_entry": True,
    "filtered": True,
    "missing_geometry": True,
    "rejected_at_registration": True,
    "ranked_out_by_policy": True,
    "unfilled_expired": True,
    "pending_unfilled": False,
    "filled_not_funded": True,
    "funded_open": False,
    "funded_closed": True,
    "void_untrusted": True,
    "filled_unallocated": False,
}
# Khi một mã cơ hội xuất hiện nhiều lần, giữ trạng thái đi xa nhất.
_PRIORITY = ("funded_closed", "funded_open", "void_untrusted", "filled_not_funded",
             "filled_unallocated", "unfilled_expired", "pending_unfilled",
             "rejected_at_registration", "ranked_out_by_policy", "missing_geometry", "filtered", "captured_non_entry")


def opportunity_key(event: Mapping[str, Any], index: int) -> str:
    key = event.get("opportunity_id")
    return str(key) if key is not None else f"event-{index}"


class Tracker:
    """Collects, per opportunity, what happened at admission and registration."""

    def __init__(self) -> None:
        self.entries: Dict[str, List[Dict[str, Any]]] = {}

    def note(self, key: str, event: Mapping[str, Any], *, stage: str,
             reason: Optional[str] = None, trade_ids: Iterable[str] = ()) -> None:
        self.entries.setdefault(key, []).append({
            "stage": stage, "reason": reason, "trade_ids": list(trade_ids),
            "received_ms": int(event["received_ms"]), "symbol": event.get("symbol"),
            "method": event.get("method")})

    def note_registration(self, key: str, event: Mapping[str, Any], result: Mapping[str, Any]) -> None:
        trade_ids = [row["paper_trade_id"] for row in result.get("new_setups", [])]
        if trade_ids:
            self.note(key, event, stage="registered", trade_ids=trade_ids)
            return
        reason = next((name for name in ("invalid", "duplicate", "blocked_active", "ranked_out", "disabled")
                       if result.get(name)), "not_registered")
        self.note(key, event, stage="rejected_at_registration", reason=reason)


def account_state_refusal(position: Mapping[str, Any]) -> bool:
    """True when the account's own state, not the opportunity, refused it.

    A size cut to fit the remaining risk budget that then falls under the
    contract's minimum counts too: the budget was taken by open positions.
    """
    status = position.get("allocation_status")
    if status in ACCOUNT_STATE_REASONS:
        return True
    return (status == "REJECTED_EXCHANGE_RULES"
            and position.get("portfolio_risk_status") == "SCALED_PORTFOLIO_RISK")


def _trade_state(trade_id: str, positions: Mapping[str, Mapping[str, Any]],
                 virtual: Mapping[str, Mapping[str, Any]]) -> Dict[str, Any]:
    position = positions.get(trade_id)
    trade = virtual.get(trade_id, {})
    if position is not None:
        status = position["allocation_status"]
        if status == "CLOSED":
            return {"state": "funded_closed", "reason": position.get("tracker_exit_status")}
        if status == "OPEN":
            return {"state": "funded_open", "reason": None}
        if status == "VOID_UNTRUSTED_OUTCOME":
            return {"state": "void_untrusted", "reason": status}
        return {"state": "filled_not_funded", "reason": status,
                "account_state": account_state_refusal(position)}
    if trade.get("status") == "NO_FILL_EXPIRED":
        return {"state": "unfilled_expired", "reason": "NO_FILL_EXPIRED"}
    if trade.get("fill_time_ms") is None:
        return {"state": "pending_unfilled", "reason": trade.get("status")}
    return {"state": "filled_unallocated", "reason": trade.get("status")}


def finalize(tracker: Tracker, ledger: Iterable[Mapping[str, Any]],
             virtual: Iterable[Mapping[str, Any]]) -> Dict[str, Any]:
    """Give every opportunity exactly one state and one reason."""
    positions = {row["paper_trade_id"]: row for row in ledger}
    trades = {row["paper_trade_id"]: row for row in virtual}
    rows = []
    for key in sorted(tracker.entries):
        candidates = []
        for entry in tracker.entries[key]:
            if entry["stage"] == "registered":
                for trade_id in entry["trade_ids"]:
                    candidates.append({**_trade_state(trade_id, positions, trades), "paper_trade_id": trade_id})
            else:
                candidates.append({"state": entry["stage"], "reason": entry["reason"], "paper_trade_id": None})
        chosen = min(candidates, key=lambda item: _PRIORITY.index(item["state"]))
        first = tracker.entries[key][0]
        rows.append({"opportunity_id": key, "state": chosen["state"], "reason": chosen["reason"],
                     "account_state_refusal": bool(chosen.get("account_state", False)),
                     "final": STATES[chosen["state"]], "paper_trade_id": chosen["paper_trade_id"],
                     "symbol": first["symbol"], "method": first["method"],
                     "first_received_ms": first["received_ms"], "events": len(tracker.entries[key])})
    counts = Counter(row["state"] for row in rows)
    return {"version": VERSION, "opportunities": rows,
            "counts": dict(sorted(counts.items())),
            "unresolved": sum(not row["final"] for row in rows),
            "every_opportunity_has_one_state": len(rows) == len(tracker.entries)}


def reconcile_branch(conn: Any, account_id: Any, ledger: Iterable[Mapping[str, Any]],
                     tolerance_usdt: float = 1e-6) -> Dict[str, Any]:
    """Check that the branch's money matches its own event ledger.

    The account balance must equal the ledger balance. Per closed position, from the
    ledger rows themselves (R2a, opportunity-accounting-v2):

    - the rows known when its ``SETTLE`` row was written must equal the position's
      ``net_pnl_usdt``, the result fixed at the close;
    - every row booked for it must equal ``account_ledger.trade_outcomes`` (the settled
      result), so money in a kind that the settled result leaves out is caught.

    Rows known after the close (funding settlements published later) are adjustments,
    reported per trade, not mismatches.
    """
    from learning.portfolio import account_ledger

    account = account_ledger.reconcile(conn, account_id)
    rows: Dict[str, Dict[str, Any]] = {}
    for trade_id, amount, kind, known in conn.execute(
            """SELECT paper_trade_id, amount_usdt, kind, known_at_ms FROM paper_account_ledger
               WHERE account_id=? AND paper_trade_id IS NOT NULL""", (str(account_id),)):
        item = rows.setdefault(str(trade_id), {"rows": [], "settle_known": None})
        item["rows"].append((float(amount or 0.0), int(known)))
        if kind == "SETTLE":
            settle = item["settle_known"]
            item["settle_known"] = int(known) if settle is None else min(settle, int(known))
    settled = {item["paper_trade_id"]: item["net_usdt"]
               for item in account_ledger.trade_outcomes(conn, account_id, as_of_ms=2**62)}
    mismatched = []
    adjusted = []
    closed_total = 0.0
    settled_total = 0.0
    for row in ledger:
        if row["allocation_status"] != "CLOSED":
            continue
        trade_id = str(row["paper_trade_id"])
        pnl = float(row["net_pnl_usdt"] or 0.0)
        closed_total += pnl
        item = rows.get(trade_id, {"rows": [], "settle_known": None})
        everything = sum(amount for amount, _ in item["rows"])
        settle_known = item["settle_known"]
        at_close = (everything if settle_known is None else
                    sum(amount for amount, known in item["rows"] if known <= settle_known))
        difference = at_close - pnl
        if abs(difference) > tolerance_usdt:
            mismatched.append({"paper_trade_id": trade_id, "difference_usdt": difference,
                               "reason": "close_rows_differ_from_position"})
        outcome = settled.get(trade_id)
        if outcome is not None and abs(everything - outcome) > tolerance_usdt:
            mismatched.append({"paper_trade_id": trade_id, "difference_usdt": everything - outcome,
                               "reason": "ledger_rows_outside_trade_outcomes"})
        final = everything if outcome is None else outcome
        reported = row.get("settled_net_pnl_usdt") if hasattr(row, "get") else None
        if reported is not None:
            # P0.1: a report that carries a settled figure is checked against the ledger
            # too; older reports without the column keep the checks above.
            try:
                value = float(reported)
            except (TypeError, ValueError):
                value = math.nan
            if not math.isfinite(value) or abs(value - everything) > tolerance_usdt:
                mismatched.append({"paper_trade_id": trade_id, "reason": "settled_differs_from_ledger",
                                   "difference_usdt": (everything - value) if math.isfinite(value) else None})
        settled_total += final
        if abs(final - at_close) > tolerance_usdt:
            adjusted.append({"paper_trade_id": trade_id, "known_at_close_usdt": at_close,
                             "settled_usdt": final, "adjustment_usdt": final - at_close})
    ok = bool(account.get("ok")) and not mismatched
    return {"version": VERSION, "ok": ok, "account": account,
            "closed_net_pnl_usdt": closed_total,
            "settled_net_pnl_usdt": settled_total,
            "adjusted_after_close": adjusted,
            "closed_positions_mismatched": mismatched}


def capital_occupied_usdt_hours(ledger: Iterable[Mapping[str, Any]], as_of_ms: int) -> float:
    """Margin x hours held up to ``as_of_ms``.

    R6: a row with ``margin_tranches`` (from the ledger's RESERVE and RELEASE rows) is
    counted tranche by tranche: each released amount stops counting when its RELEASE
    happened, so a partial that frees half the margin halves the rest of the integral.
    A row without them keeps the whole ``margin_usdt`` from open to close. Either way
    nothing is counted after ``as_of_ms``, even for a position closed later.
    """
    cutoff = int(as_of_ms)
    total = 0.0
    for row in ledger:
        if row["allocation_status"] not in ("OPEN", "CLOSED") or row.get("opened_at_ms") is None:
            continue
        end = cutoff
        if row["allocation_status"] == "CLOSED" and row.get("closed_at_ms") is not None:
            end = min(end, int(row["closed_at_ms"]))
        tranches = row.get("margin_tranches")
        if not tranches:
            total += float(row.get("margin_usdt") or 0.0) * max(0, end - int(row["opened_at_ms"])) / HOUR_MS
            continue
        start = int(tranches["reserved_at_ms"])
        held = float(tranches["margin_usdt"] or 0.0)
        for at_ms, amount in sorted((int(a), float(q)) for a, q in tranches["releases"]):
            stop = min(at_ms, end)
            if stop > start:
                total += held * (stop - start) / HOUR_MS
                start = stop
            if at_ms >= end:
                break
            held -= min(max(0.0, amount), held)
        if end > start:
            total += held * (end - start) / HOUR_MS
    return total


def _by_opportunity(accounting: Mapping[str, Any], ledger: Iterable[Mapping[str, Any]]):
    positions = {row["paper_trade_id"]: row for row in ledger}
    result = {}
    for row in accounting["opportunities"]:
        result[row["opportunity_id"]] = (row, positions.get(row["paper_trade_id"]))
    return result


def _settled(position: Mapping[str, Any]) -> float:
    """R2a: the settled result of a closed position (``settled_net_pnl_usdt`` when the
    branch has read it from ``trade_outcomes``), else the result fixed at the close."""
    value = position.get("settled_net_pnl_usdt")
    return float(position["net_pnl_usdt"] if value is None else value)


def compare(baseline: Mapping[str, Any], candidate: Mapping[str, Any], *, as_of_ms: int) -> Dict[str, Any]:
    """Split candidate minus baseline closed net P&L into causes."""
    base = _by_opportunity(baseline["opportunity_accounting"], baseline["ledger"])
    cand = _by_opportunity(candidate["opportunity_accounting"], candidate["ledger"])
    parts = {"fill_and_path": 0.0, "cost": 0.0, "sizing": 0.0,
             "selection_only_in_baseline": 0.0, "selection_only_in_candidate": 0.0,
             "displaced_in_candidate": 0.0, "displaced_in_baseline": 0.0,
             "adjusted_after_close": 0.0,
             "unsettled_in_candidate": 0.0, "unsettled_in_baseline": 0.0}
    counts = Counter()
    for key in sorted(set(base) | set(cand)):
        base_row, base_pos = base.get(key, (None, None))
        cand_row, cand_pos = cand.get(key, (None, None))
        base_closed = base_row is not None and base_row["state"] == "funded_closed"
        cand_closed = cand_row is not None and cand_row["state"] == "funded_closed"
        if base_closed and cand_closed:
            base_pnl, cand_pnl = float(base_pos["net_pnl_usdt"]), float(cand_pos["net_pnl_usdt"])
            # R2a: rows known after each close (late funding) are their own part.
            parts["adjusted_after_close"] += ((_settled(cand_pos) - cand_pnl)
                                              - (_settled(base_pos) - base_pnl))
            base_cost, cand_cost = float(base_pos["cost_usdt"] or 0.0), float(cand_pos["cost_usdt"] or 0.0)
            base_qty, cand_qty = float(base_pos["quantity"] or 0.0), float(cand_pos["quantity"] or 0.0)
            scale = cand_qty / base_qty if base_qty > 0 else 1.0
            parts["sizing"] += base_pnl * (scale - 1.0)
            parts["cost"] += -(cand_cost - base_cost * scale)
            parts["fill_and_path"] += (cand_pnl + cand_cost) - (base_pnl + base_cost) * scale
            counts["both_closed"] += 1
        elif base_closed or cand_closed:
            closed_side, other = ("baseline", cand_row) if base_closed else ("candidate", base_row)
            other_side = "candidate" if base_closed else "baseline"
            pnl = _settled(base_pos if base_closed else cand_pos)
            signed = -pnl if base_closed else pnl
            if other is not None and other["state"] == "funded_open":
                bucket = "unsettled_in_" + other_side
            elif other is not None and other.get("account_state_refusal"):
                bucket = "displaced_in_" + other_side
            else:
                bucket = "selection_only_in_" + closed_side
            parts[bucket] += signed
            counts[bucket] += 1
    base_total = sum(_settled(pos) for row, pos in base.values() if row["state"] == "funded_closed")
    cand_total = sum(_settled(pos) for row, pos in cand.values() if row["state"] == "funded_closed")
    total = cand_total - base_total
    explained = sum(parts.values())
    return {"version": VERSION, "baseline_closed_net_pnl_usdt": base_total,
            "candidate_closed_net_pnl_usdt": cand_total, "difference_usdt": total,
            "parts_usdt": {key: (0.0 if abs(value) < 1e-12 else value) for key, value in parts.items()},
            "check_usdt": total - explained,
            "opportunity_counts": dict(sorted(counts.items())),
            "capital_occupied_usdt_hours": {
                "baseline": capital_occupied_usdt_hours(baseline["ledger"], as_of_ms),
                "candidate": capital_occupied_usdt_hours(candidate["ledger"], as_of_ms)},
            "displaced_opportunities": {
                "baseline": sum(bool(row.get("account_state_refusal")) for row, _ in base.values()),
                "candidate": sum(bool(row.get("account_state_refusal")) for row, _ in cand.values())}}


def selection_scope(events: Iterable[Mapping[str, Any]], top_n: int = TOP_N) -> Dict[str, Any]:
    """Say whether the feed holds opportunities ranked past the top-N cut.

    Without ranks beyond the cut, conclusions hold only inside the top N.
    """
    ranks, totals, missing = [], [], 0
    for event in events:
        if event.get("kind") not in ("setup", "opportunity"):
            continue
        metadata = event.get("metadata") or {}
        rank, total = metadata.get("signal_rank"), metadata.get("ranked_count")
        if rank is None or total is None:
            missing += 1
            continue
        ranks.append(int(rank))
        totals.append(int(total))
    beyond = sum(rank > top_n for rank in ranks)
    full = bool(ranks) and missing == 0 and beyond > 0
    return {"version": VERSION, "scope": "all_ranked_opportunities" if full else f"top{top_n}_only",
            "top_n": top_n, "ranked_events": len(ranks), "events_without_rank": missing,
            "events_ranked_past_cut": beyond,
            "max_ranked_count": max(totals) if totals else None,
            "conclusion_limit": None if full else
            f"Only opportunities inside the top {top_n} were captured; conclusions hold inside the top {top_n}."}
