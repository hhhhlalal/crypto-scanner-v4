"""Reconcile a funded research exit against the portfolio and the signed ledger legs."""

from math import isclose

from learning.portfolio import account_ledger, funding_settlement


def settled_exit(conn, book, trade, path, position):
    flows = dict(
        conn.execute(
            """SELECT kind, SUM(amount_usdt) FROM paper_account_ledger
           WHERE account_id=? AND paper_trade_id=? GROUP BY kind""",
            (book.account_id, trade["paper_trade_id"]),
        )
    )
    gross = float(position["gross_pnl_usdt"])
    cost = float(position["cost_usdt"])
    paid = float(position["net_pnl_usdt"])
    funding = funding_settlement.estimate_usdt(position, trade)
    checks = [
        (gross, flows.get("PRICE_PNL")),
        (gross - cost, paid),
        (paid, sum(flows.get(k, 0) for k in ("PRICE_PNL", "COSTS", "FUNDING", "FEE"))),
    ]
    if funding_settlement.enabled(book.config) and funding is not None:
        checks.append((funding, flows.get("FUNDING")))
    if not all(
        b is not None
        and isclose(a, b, rel_tol=0, abs_tol=account_ledger.TOLERANCE_USDT)
        for a, b in checks
    ):
        raise ValueError("Research settlement legs do not reconcile")
    applied = (
        path["partial_fraction_used"] if path["partial_time_ms"] is not None else 0.0
    )
    contracts = position["filled_contracts"]
    partial = path.get("sized_contracts") if applied else 0.0
    if (
        partial is not None
        and contracts is not None
        and not isclose(partial, contracts * applied, abs_tol=1e-10)
    ):
        raise ValueError("Partial quantity does not reconcile")
    return {
        "status": trade["status"],
        "exit_price": trade["exit_price"],
        "known_at_ms": path["known_at_ms"],
        "active_stop": path["active_stop"],
        "be_effective_ms": path.get("be_effective_ms"),
        "gap": path["gap_exit"],
        "gap_loss_r": path["gap_loss_r"],
        "gross_r": path["gross_r"],
        "cost_r": path["cost_r"],
        "net_r": path["net_r"],
        "filled_contracts": contracts,
        "partial_contracts": partial,
        "applied_fraction": applied,
        "rounding_reason": path.get("rounding_reason"),
        "partial_time_ms": path["partial_time_ms"],
        "gross_usdt": gross,
        "cost_usdt": cost,
        "funding_usdt": funding,
        "funding_verified": path.get("realized_funding_rate_sum_long") is not None,
        "net_usdt": paid,
        "ledger_usdt": flows,
    }
