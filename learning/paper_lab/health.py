"""Operational evidence only. No per-trade outcomes, balances or performance estimates."""

from collections import Counter
from math import isfinite

from learning.portfolio import account_ledger as ledger
from learning.wave.health import BUCKET


def reconciliation(db, start, end):
    accounts = db.execute("SELECT account_id,initial_balance_usdt FROM paper_accounts").fetchall()
    pending = Counter()
    errors = 0
    for account, initial in accounts:
        if not ledger.reconcile(db, account)["ok"] or not ledger.covers(db, account, start):
            errors += 1
        opening = ledger.balance(db, account, initial, as_of_ms=start-1, known_by_ms=start-1)
        closing = ledger.balance(db, account, initial, as_of_ms=end-1, known_by_ms=end-1)
        # Include corrections to prior trades first known in this window.
        change, = db.execute(
            """SELECT COALESCE(SUM(amount_usdt),0) FROM paper_account_ledger
               WHERE account_id=? AND MAX(occurred_at_ms,known_at_ms)>=?
               AND MAX(occurred_at_ms,known_at_ms)<?""", (account, start, end)
        ).fetchone()
        delta = opening + change - closing
        if not isfinite(delta) or abs(delta) > ledger.TOLERANCE_USDT:
            errors += 1
        for row in ledger.trade_evidence(db, account, as_of_ms=end-1, known_by_ms=end-1):
            if row["pending_reason"]:
                key = "carry" if row["occurred_at_ms"] < start else "current"
                pending[key] += 1
    return {"accounts": len(accounts), "ledger_ok": bool(accounts) and not errors,
            "pending_funding": dict(pending)}


def operational(db, now):
    positions, risk = db.execute(
        """SELECT COUNT(*), SUM(actual_risk_usdt) FROM paper_portfolio_positions
        WHERE allocation_status='OPEN'"""
    ).fetchone()
    gaps, = db.execute("SELECT COUNT(*) FROM paper_trades WHERE status='DATA_REPAIR_PENDING'").fetchone()
    return dict(reconciliation(db, now - 86400000, now), open_positions=positions,
                open_risk_usdt=risk, pending_repairs=gaps, mode="quality_only")


def missing_intervals(db, journal, exchange, strategy, policy, start, end):
    # Only compare fully contained buckets. Registration and collection can
    # straddle a boundary, so match the original collection stamp in scan_id.
    recorded = db.execute(
        """SELECT bucket_ms FROM wave_scan_intervals WHERE exchange=? AND strategy=? AND policy=?
           AND bucket_ms>=? AND bucket_ms<=?""", (exchange, strategy, policy, start, end - BUCKET)
    )
    return sum(bucket not in journal.scan_buckets for bucket, in recorded)
