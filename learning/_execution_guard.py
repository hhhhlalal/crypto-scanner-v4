"""Fail-closed entry data gate. Exits never depend on this gate."""
from learning._portfolio_helpers import _number
from learning._portfolio_equity import observe_equity


def entry_data_gate(portfolio, conn, now_ms, max_age_ms):
    if not portfolio.enabled:
        return {"allowed": True, "reason": "portfolio_disabled_no_capital"}
    rows = conn.execute("""SELECT p.paper_trade_id, t.live_mark_price, t.live_mark_time_ms
        FROM paper_portfolio_positions p LEFT JOIN paper_trades t ON t.paper_trade_id=p.paper_trade_id
        WHERE p.account_id=? AND p.allocation_status='OPEN'""", (portfolio.account_id,)).fetchall()
    missing = []
    for row in rows:
        price, stamp = _number(row["live_mark_price"]), _number(row["live_mark_time_ms"])
        if price is None or price <= 0 or stamp is None or not 0 <= now_ms-stamp <= max_age_ms:
            missing.append(row["paper_trade_id"])
    if missing:
        return {"allowed": False, "reason": "missing_or_stale_portfolio_quotes", "trade_ids": missing}
    state = observe_equity(portfolio, conn, int(now_ms), prefer_live=True)
    if state["missing_marks"]:
        return {"allowed": False, "reason": "unavailable_portfolio_equity"}
    return {"allowed": True, "reason": "fresh_portfolio_marks"}
