"""Per-intent PAPER reconciliation. Never change the original position or cash flows."""

from collections import Counter
from math import isclose

from learning.portfolio import account_ledger


def same(a, b, tolerance=account_ledger.TOLERANCE_USDT):
    try:
        return isclose(float(a), float(b), rel_tol=0, abs_tol=tolerance)
    except (TypeError, ValueError):
        return False


def _issue(counts, examples, key, name):
    counts[name] += 1
    if len(examples) < 20:
        examples.append({"paper_trade_id": key, "reason": name})


def original_ledgers(conn):
    """Compare positions with original close flows, then surface subsequent adjustments separately."""
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {"paper_accounts", "paper_account_ledger", "paper_portfolio_positions"} <= tables:
        return {"status": "unavailable"}
    accounts = [r[0] for r in conn.execute("SELECT account_id FROM paper_accounts ORDER BY account_id")]
    counts = Counter(accounts=len(accounts), mismatches=0, closed_checked=0, position_differences=0)
    pending, examples = Counter(), []
    for account in accounts:
        if not account_ledger.reconcile(conn, account)["ok"]:
            counts["mismatches"] += 1
        positions = {r[0]: r[1:] for r in conn.execute(
            "SELECT paper_trade_id, net_pnl_usdt, gross_pnl_usdt, cost_usdt FROM paper_portfolio_positions "
            "WHERE account_id=? AND allocation_status='CLOSED'", (account,))}
        # Include earlier partial fees. A later reversal must not hide a wrong original PnL.
        flows = conn.execute(
            """WITH settled AS (
                   SELECT paper_trade_id, MIN(known_at_ms) AS cutoff, COUNT(*) AS n
                   FROM paper_account_ledger WHERE account_id=? AND kind='SETTLE'
                   GROUP BY paper_trade_id)
               SELECT s.paper_trade_id, s.n,
                   SUM(CASE WHEN e.kind='PRICE_PNL' AND e.known_at_ms<=s.cutoff THEN e.amount_usdt END),
                   -SUM(CASE WHEN e.kind IN ('COSTS','FEE','FUNDING') AND e.known_at_ms<=s.cutoff
                             THEN e.amount_usdt END),
                   SUM(CASE WHEN e.known_at_ms>s.cutoff OR e.kind='ADJUSTMENT' THEN e.amount_usdt ELSE 0 END)
               FROM settled s JOIN paper_account_ledger e ON e.paper_trade_id=s.paper_trade_id
               WHERE e.account_id=? AND e.kind IN ('PRICE_PNL','COSTS','FEE','FUNDING','ADJUSTMENT','SETTLE')
               GROUP BY s.paper_trade_id""", (account, account))
        for key, n, gross, cost, adjustment in flows:
            if key not in positions:
                _issue(counts, examples, key, "orphan_settlements")
                continue
            counts["closed_checked"] += 1
            net, stored_gross, stored_cost = positions.pop(key)
            if n != 1:
                _issue(counts, examples, key, "multiple_settles")
            if not same(stored_gross, gross) or not same(stored_cost, cost):
                _issue(counts, examples, key, "component_differences")
            if gross is None or cost is None or not same(net, gross - cost):
                _issue(counts, examples, key, "position_differences")
            if not same(adjustment, 0):
                _issue(counts, examples, key, "adjusted_differences")
        for key in positions:
            _issue(counts, examples, key, "closed_without_settle")
        if conn.execute("SELECT 1 FROM paper_account_ledger WHERE account_id=? "
                        "AND kind='FUNDING' AND leg='estimate' LIMIT 1", (account,)).fetchone():
            for event in account_ledger.trade_evidence(conn, account, as_of_ms=2**62):
                if event["pending_reason"]:
                    pending[event["pending_reason"]] += 1
    clean = accounts and not any(v for k, v in counts.items() if k not in {"accounts", "closed_checked"})
    return {"status": "ok" if clean else "unverified", **counts,
            "pending_funding": dict(pending), "examples": examples}


def cash_parity(store, cases, book):
    """Compare only matched E0 opportunities. Missing coverage is not a zero PnL."""
    keys = {case.key for case in cases}
    counts = Counter(matched=0, pnl_differences=0, rows=len(keys))
    source, examples = {}, []
    with store._connect() as conn:
        for row in conn.execute(
            "SELECT paper_trade_id, allocation_status, quantity, cost_usdt, gross_pnl_usdt, net_pnl_usdt "
            "FROM paper_portfolio_positions"
        ):
            if row[0] in keys:
                if row[0] in source:
                    _issue(counts, examples, row[0], "ambiguous_account")
                    source[row[0]] = None
                else:
                    source[row[0]] = row
    simulated = book.get("settlement_by_id", {})
    for key in sorted(keys):
        if key in source and source[key] is None:
            continue
        row = source.get(key)
        if row is not None and row[1] == "OPEN":
            _issue(counts, examples, key, "pending_position")
            continue
        if bool(row and row[1] == "CLOSED") != (key in simulated):
            _issue(counts, examples, key, "allocation_differences")
        elif key in simulated:
            counts["matched"] += 1
            for a, b, field in zip(row[2:], simulated[key], ("quantity", "cost", "gross_pnl", "pnl")):
                if not same(a, b, 1e-10 if field == "quantity" else account_ledger.TOLERANCE_USDT):
                    _issue(counts, examples, key, field + "_differences")
    state = "different" if examples else "matched" if counts["matched"] else "no_funded_pairs"
    return {"status": state, **counts, "examples": examples}
