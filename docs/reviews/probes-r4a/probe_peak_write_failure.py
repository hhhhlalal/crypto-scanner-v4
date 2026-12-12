"""Probe: a failure of the new step-end peak write after the step has committed."""
import sys, sqlite3
sys.path.insert(0, "."); sys.path.insert(0, "tests")
from unittest.mock import patch
from tests.test_p05_partial_quantity import _quote, _register, _tracker
import tempfile, pathlib

with tempfile.TemporaryDirectory() as tmp:
    tr = _tracker(pathlib.Path(tmp), .5)
    sym, d, plan = _register(tr, "LONG")
    _quote(tr, sym, 100.0, 1, d)
    def boom(*a, **k):
        raise sqlite3.OperationalError("database is locked")
    err = None
    with patch("learning._portfolio_equity.record_equity_peak", boom):
        try:
            _quote(tr, sym, plan.take_profit, 2, d)
        except sqlite3.OperationalError as exc:
            err = exc
    with tr.store._connect() as conn:
        row = conn.execute("SELECT status, partial_time_ms IS NOT NULL FROM paper_trades").fetchone()
        pos = conn.execute("SELECT allocation_status FROM paper_portfolio_positions").fetchone()
        ev = conn.execute("SELECT COUNT(*) FROM paper_trade_events WHERE event_type='PARTIAL_TP'").fetchone()[0]
    print("exception raised to caller:", repr(err))
    print("trade after failed step:", tuple(row), "position:", tuple(pos), "PARTIAL_TP events:", ev)
