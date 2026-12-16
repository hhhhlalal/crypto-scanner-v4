"""Read the stored PAPER ledger without running any portfolio lifecycle code."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path


def read_snapshot(database, account_id):
    from learning.portfolio.account_ledger import reconcile
    uri = Path(database).resolve(strict=True).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=3)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        account = conn.execute(
            "SELECT initial_balance_usdt,realized_balance_usdt,circuit_breaker_state "
            "FROM paper_accounts WHERE account_id=?", (account_id,)).fetchone()
        counts = dict(conn.execute(
            "SELECT allocation_status,count(*) FROM paper_portfolio_positions "
            "WHERE account_id=? GROUP BY allocation_status", (account_id,)))
        cohorts = {"enrolled": 0, "skip_b": 0, "skip_b_transition": 0, "unknown": 0}
        for row in conn.execute(
            "SELECT wave_context_json FROM paper_trades "
            "WHERE strategy_type='WAVE' AND wave_context_json IS NOT NULL"):
            try:
                choices = json.loads(row[0]).get("grade_experiment_v1")
            except (ValueError, AttributeError):
                continue
            if not isinstance(choices, dict):
                continue
            cohorts["enrolled"] += 1
            for key in ("skip_b", "skip_b_transition"):
                cohorts[key] += int(choices.get(key) is True)
            cohorts["unknown"] += int(any(choices.get(k) is None for k in ("skip_b", "skip_b_transition")))
        return {"mode": "PAPER", "account": dict(account) if account else None,
                "positions": counts, "ledger": reconcile(conn, account_id),
                "shadow_accepted_setups_not_fills": cohorts}
