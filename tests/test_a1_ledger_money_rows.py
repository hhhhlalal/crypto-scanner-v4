"""Ledger reads skip rows that cannot move money, so they do not slow down with rejections.

Most ledger rows are 0 USDT bookkeeping (REJECT, RESERVE, FILL, RELEASE, SETTLE and
funding estimates); on the R8 benchmark 92% are REJECT. Balance, peak and per-trade
reads now read only the rows that can change their answer. These tests keep the old
queries as the oracle: every answer, at every as-of and known-by cut, must be the same.
"""

import random
import sqlite3

import pytest

from learning.portfolio import account_ledger as al

ACCOUNT = "acct"
KINDS_ZERO = ("REJECT", "RESERVE", "FILL", "RELEASE", "VOID")


def _old_balance(conn, account_id, initial, *, as_of_ms=None, known_by_ms=None):
    sql = "SELECT COALESCE(SUM(amount_usdt), 0) FROM paper_account_ledger WHERE account_id=?"
    args = [str(account_id)]
    if as_of_ms is not None:
        sql += " AND occurred_at_ms<=?"
        args.append(int(as_of_ms))
    if known_by_ms is not None:
        sql += " AND known_at_ms<=?"
        args.append(int(known_by_ms))
    return float(initial) + float(conn.execute(sql, args).fetchone()[0])


def _old_trading(conn, account_id, start, end, *, known_by_ms=None):
    marks = ",".join("?" for _ in al.TRADING_KINDS)
    known, args = al._known_clause(known_by_ms)
    return float(conn.execute(
        f"""SELECT COALESCE(SUM(amount_usdt), 0) FROM paper_account_ledger
            WHERE account_id=? AND occurred_at_ms>=? AND occurred_at_ms<=?
              AND (kind IN ({marks}) OR (kind='ADJUSTMENT' AND leg<>'opening_balance')){known}""",
        (str(account_id), int(start), int(end), *al.TRADING_KINDS, *args)).fetchone()[0] or 0.0)


def _old_peak(conn, account_id, initial, as_of_ms, *, known_by_ms=None):
    known, args = al._known_clause(known_by_ms)
    rows = conn.execute(
        f"""SELECT SUM(amount_usdt) FROM paper_account_ledger
           WHERE account_id=? AND occurred_at_ms<=?{known}
           GROUP BY occurred_at_ms, COALESCE(paper_trade_id, entry_id)
           ORDER BY occurred_at_ms, COALESCE(paper_trade_id, entry_id)""",
        (str(account_id), int(as_of_ms), *args)).fetchall()
    running = peak = float(initial)
    for (amount,) in rows:
        running += float(amount)
        peak = max(peak, running)
    return peak


def _old_outcomes(conn, account_id, *, as_of_ms, known_by_ms=None):
    known, args = al._known_clause(known_by_ms)
    marks = ",".join("?" for _ in al.TRADING_KINDS)
    rows = conn.execute(
        f"""WITH entries AS (
                SELECT paper_trade_id, occurred_at_ms, known_at_ms, kind,
                       CASE WHEN kind IN ({marks}) OR (kind='ADJUSTMENT' AND leg<>'opening_balance')
                            THEN amount_usdt END AS flow
                FROM paper_account_ledger
                WHERE account_id=? AND paper_trade_id IS NOT NULL AND occurred_at_ms<=?{known}
            )
            SELECT paper_trade_id, MIN(CASE WHEN kind='SETTLE' THEN occurred_at_ms END) AS closed,
                   COALESCE(SUM(flow), 0),
                   MAX(CASE WHEN flow IS NOT NULL THEN known_at_ms END)
                       > MIN(CASE WHEN kind='SETTLE' THEN known_at_ms END)
            FROM entries GROUP BY paper_trade_id HAVING closed IS NOT NULL
            ORDER BY closed, paper_trade_id""",
        (*al.TRADING_KINDS, str(account_id), int(as_of_ms), *args))
    return [{"paper_trade_id": str(t), "closed_at_ms": int(c), "net_usdt": float(n),
             "adjusted": bool(a), "basis": "known_by" if known_by_ms is not None else "adjusted"}
            for t, c, n, a in rows]


def _ledger(seed, *, trades=30, rejects=400):
    conn = sqlite3.connect(":memory:")
    al.ensure_schema(conn)
    rng = random.Random(seed)
    al.record(conn, account_id=ACCOUNT, kind="ADJUSTMENT", leg="opening_balance",
              occurred_at_ms=1_000, source="test", amount_usdt=100.0)
    al.record(conn, account_id="other", kind="ADJUSTMENT", leg="opening_balance",
              occurred_at_ms=1_000, source="test", amount_usdt=55.0)
    t = 2_000
    for i in range(rejects):
        t += rng.randint(1, 40)
        al.record(conn, account_id=ACCOUNT, kind="REJECT", occurred_at_ms=t, source="test",
                  paper_trade_id=f"r{i}")
    for i in range(trades):
        tid = f"t{i}"
        start = rng.randint(2_000, t)
        end = start + rng.randint(1, 3_000)
        for kind in KINDS_ZERO[1:4]:
            al.record(conn, account_id=ACCOUNT, kind=kind, occurred_at_ms=start, source="test",
                      paper_trade_id=tid)
        al.record(conn, account_id=ACCOUNT, kind="FEE", leg="fill:entry", occurred_at_ms=start,
                  source="test", paper_trade_id=tid, amount_usdt=-rng.random() / 10)
        # Funding estimates are 0 USDT but still count as a trading row for ``adjusted``.
        al.record(conn, account_id=ACCOUNT, kind="FUNDING", leg="estimate", occurred_at_ms=end - 1,
                  known_at_ms=end + rng.choice([0, 0, 5_000]), source="test", paper_trade_id=tid)
        if rng.random() < 0.8:
            al.record(conn, account_id=ACCOUNT, kind="PRICE_PNL", occurred_at_ms=end, source="test",
                      paper_trade_id=tid, amount_usdt=rng.uniform(-3, 3))
            al.record(conn, account_id=ACCOUNT, kind="COSTS", occurred_at_ms=end, source="test",
                      paper_trade_id=tid, amount_usdt=-rng.random() / 20)
            al.record(conn, account_id=ACCOUNT, kind="SETTLE", occurred_at_ms=end,
                      known_at_ms=end + rng.choice([0, 0, 200]), source="test", paper_trade_id=tid)
            if rng.random() < 0.3:  # correction learned later
                al.record(conn, account_id=ACCOUNT, kind="ADJUSTMENT", leg="late", occurred_at_ms=end,
                          known_at_ms=end + 9_000, source="test", paper_trade_id=tid,
                          amount_usdt=rng.uniform(-0.5, 0.5))
        al.record(conn, account_id="other", kind="PRICE_PNL", occurred_at_ms=end, source="test",
                  paper_trade_id=tid, amount_usdt=7.0)
    return conn, t + 20_000


@pytest.mark.parametrize("seed", range(6))
def test_every_read_matches_the_full_scan_at_every_cut(seed):
    conn, horizon = _ledger(seed)
    rng = random.Random(seed + 100)
    cuts = [None, 1_000, 1_999, horizon] + [rng.randint(1_000, horizon) for _ in range(25)]
    for as_of in cuts:
        for known in (None, as_of, (as_of or horizon) + 3_000, (as_of or horizon) - 500):
            assert al.balance(conn, ACCOUNT, 10.0, as_of_ms=as_of, known_by_ms=known) == \
                _old_balance(conn, ACCOUNT, 10.0, as_of_ms=as_of, known_by_ms=known)
            if as_of is None:
                continue
            assert al.peak_balance(conn, ACCOUNT, 10.0, as_of, known_by_ms=known) == \
                _old_peak(conn, ACCOUNT, 10.0, as_of, known_by_ms=known)
            assert al.trading_pnl_between(conn, ACCOUNT, as_of - 4_000, as_of, known_by_ms=known) == \
                _old_trading(conn, ACCOUNT, as_of - 4_000, as_of, known_by_ms=known)
            assert al.trade_outcomes(conn, ACCOUNT, as_of_ms=as_of, known_by_ms=known) == \
                _old_outcomes(conn, ACCOUNT, as_of_ms=as_of, known_by_ms=known)


def test_zero_trading_row_known_late_still_marks_the_trade_adjusted():
    conn = sqlite3.connect(":memory:")
    al.ensure_schema(conn)
    for kind, amount, known in (("PRICE_PNL", 2.0, 100), ("SETTLE", 0.0, 100), ("FUNDING", 0.0, 900)):
        al.record(conn, account_id=ACCOUNT, kind=kind, leg="estimate" if kind == "FUNDING" else "",
                  occurred_at_ms=100, known_at_ms=known, source="test", paper_trade_id="t",
                  amount_usdt=amount)
    for reader in (al.trade_outcomes, _old_outcomes):
        assert reader(conn, ACCOUNT, as_of_ms=100)[0]["adjusted"] is True
        assert reader(conn, ACCOUNT, as_of_ms=100, known_by_ms=100)[0]["adjusted"] is False


def _plan(conn, sql, args):
    return " | ".join(row[-1] for row in conn.execute("EXPLAIN QUERY PLAN " + sql, args))


def _reader_sql(monkeypatch, conn, call):
    seen = []

    class Spy:
        def execute(self, sql, args=()):
            seen.append((sql, args))
            return conn.execute(sql, args)

    call(Spy())
    return seen[-1]


def test_reads_use_indexes_that_leave_out_bookkeeping_rows(monkeypatch):
    conn, horizon = _ledger(1)
    conn.execute("ANALYZE")
    readers = {
        "balance": lambda c: al.balance(c, ACCOUNT, 0.0, as_of_ms=horizon, known_by_ms=horizon),
        "peak": lambda c: al.peak_balance(c, ACCOUNT, 0.0, horizon, known_by_ms=horizon),
        "outcomes": lambda c: al.trade_outcomes(c, ACCOUNT, as_of_ms=horizon, known_by_ms=horizon),
    }
    for name, call in readers.items():
        sql, args = _reader_sql(monkeypatch, conn, call)
        plan = _plan(conn, sql, args)
        assert "SCAN paper_account_ledger" not in plan, (name, plan)
        expected = "idx_paper_account_ledger_trade_money" if name == "outcomes" \
            else "idx_paper_account_ledger_money"
        assert expected in plan, (name, plan)


def test_rows_read_stay_flat_when_rejections_grow():
    small, h1 = _ledger(3, rejects=50)
    large, h2 = _ledger(3, rejects=5_000)

    def steps(conn, horizon):
        count = [0]
        conn.set_progress_handler(lambda: count.__setitem__(0, count[0] + 1) or 0, 1)
        al.balance(conn, ACCOUNT, 0.0, as_of_ms=horizon, known_by_ms=horizon)
        al.peak_balance(conn, ACCOUNT, 0.0, horizon, known_by_ms=horizon)
        al.trade_outcomes(conn, ACCOUNT, as_of_ms=horizon, known_by_ms=horizon)
        conn.set_progress_handler(None, 1)
        return count[0]

    # 100x more rejected opportunities must not make the money reads 100x more work.
    assert steps(large, h2) < steps(small, h1) * 1.5


def test_peak_reads_money_index_without_analyze():
    # SQLite 3.5x (bản kèm Python trên Windows) không có thống kê ANALYZE chọn
    # idx_paper_account_ledger_account_time cho đỉnh số dư và đọc cả dòng từ chối.
    conn, horizon = _ledger(1)
    seen = []

    class Spy:
        def execute(self, sql, args=()):
            seen.append((sql, args))
            return conn.execute(sql, args)

    al.peak_balance(Spy(), ACCOUNT, 0.0, horizon, known_by_ms=horizon)
    sql, args = seen[-1]
    plan = _plan(conn, sql, args)
    assert "idx_paper_account_ledger_money" in plan, (sqlite3.sqlite_version, plan)


def test_peak_on_a_ledger_without_the_money_index_reads_the_same():
    conn, horizon = _ledger(2)
    expected = al.peak_balance(conn, ACCOUNT, 0.0, horizon, known_by_ms=horizon)
    conn.execute("DROP INDEX idx_paper_account_ledger_money")
    assert al.peak_balance(conn, ACCOUNT, 0.0, horizon, known_by_ms=horizon) == expected


def test_literal_kind_list_matches_trading_kinds():
    import inspect
    literal = "kind IN (" + ", ".join(f"'{k}'" for k in al.TRADE_OUTCOME_KINDS) + ")"
    assert literal in al.SCHEMA
    assert literal in inspect.getsource(al.trade_outcomes)
