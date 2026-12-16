"""Append-only account ledger for the paper portfolio (P0.6, account-ledger-v1).

Every money-relevant step of a paper position is written once to
``paper_account_ledger``: reservation, rejection, fill, price PnL, costs,
funding, adjustments, release and settlement. Rows are never updated or
deleted (SQLite triggers refuse it); a correction is a new ``ADJUSTMENT`` row
that names the row it reverses, so the original stays readable.

Each row carries when it happened (``occurred_at_ms``) and when the system knew
it (``known_at_ms``). A balance can therefore be read as it stood at decision
time (``known_by_ms``) or as later settled, and data published late never
rewrites a decision that already happened.

Row ids are derived from account, trade, kind, leg and time, so replaying the
same step, restarting, or reprocessing late data in another order cannot book
money twice. Replaying a step with a different amount is refused: the change
has to be booked as an adjustment.

Sign convention for USD-M linear contracts: side +1 LONG, -1 SHORT, base
quantity = contracts x contract size, and a funding payment per settlement is
``-side x base quantity held x mark at settlement x rate``.

In this version the ledger runs beside the existing balance column and
``reconcile`` checks the two agree. Costs booked at settlement are the tracker's
cost-model estimate (fees, slippage not already in the fill price, and the
funding estimate), marked with that source; exchange funding settlements are
not yet booked per period.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any, Dict, Iterable, List, Optional, Tuple

LEDGER_VERSION = "account-ledger-v1"
UNIT = "USDT"
KINDS = frozenset({
    "RESERVE", "REJECT", "FILL", "REDUCE", "PRICE_PNL", "COSTS", "FEE",
    "FUNDING", "ADJUSTMENT", "RELEASE", "SETTLE", "VOID",
})
TOLERANCE_USDT = 1e-6

SCHEMA = """
CREATE TABLE IF NOT EXISTS paper_account_ledger (
    entry_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    strategy TEXT,
    trial_id TEXT,
    paper_trade_id TEXT,
    kind TEXT NOT NULL,
    leg TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL,
    occurred_at_ms INTEGER NOT NULL,
    known_at_ms INTEGER NOT NULL,
    side INTEGER,
    quantity REAL,
    price REAL,
    amount_usdt REAL NOT NULL DEFAULT 0,
    unit TEXT NOT NULL DEFAULT 'USDT',
    version TEXT NOT NULL,
    reverses_entry_id TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_paper_account_ledger_account_time
    ON paper_account_ledger(account_id, occurred_at_ms);
CREATE INDEX IF NOT EXISTS idx_paper_account_ledger_trade
    ON paper_account_ledger(paper_trade_id);
CREATE INDEX IF NOT EXISTS idx_paper_account_ledger_account_kind
    ON paper_account_ledger(account_id, kind, leg, occurred_at_ms);
CREATE INDEX IF NOT EXISTS idx_paper_account_ledger_money
    ON paper_account_ledger(account_id, occurred_at_ms, known_at_ms, amount_usdt)
    WHERE amount_usdt<>0;
CREATE INDEX IF NOT EXISTS idx_paper_account_ledger_trade_money
    ON paper_account_ledger(account_id, occurred_at_ms)
    WHERE paper_trade_id IS NOT NULL
      AND kind IN ('SETTLE', 'ADJUSTMENT', 'PRICE_PNL', 'COSTS', 'FEE', 'FUNDING');
CREATE TRIGGER IF NOT EXISTS paper_account_ledger_no_update
    BEFORE UPDATE ON paper_account_ledger
    BEGIN SELECT RAISE(ABORT, 'paper_account_ledger is append-only'); END;
CREATE TRIGGER IF NOT EXISTS paper_account_ledger_no_delete
    BEFORE DELETE ON paper_account_ledger
    BEGIN SELECT RAISE(ABORT, 'paper_account_ledger is append-only'); END;
"""


class LedgerConflict(ValueError):
    """A replayed step carried a different amount than the one already booked."""


def ensure_schema(conn: Any) -> None:
    conn.executescript(SCHEMA)


def side_sign(side: Any) -> Optional[int]:
    text = str(side or "").upper()
    return 1 if text == "LONG" else -1 if text == "SHORT" else None


def entry_id(account_id: Any, paper_trade_id: Any, kind: str, leg: str, occurred_at_ms: int) -> str:
    key = "|".join([LEDGER_VERSION, str(account_id), str(paper_trade_id or ""), kind, leg,
                    str(int(occurred_at_ms))])
    return hashlib.sha256(key.encode()).hexdigest()[:32]


def record(
    conn: Any, *, account_id: Any, kind: str, occurred_at_ms: int, source: str,
    known_at_ms: Optional[int] = None, paper_trade_id: Optional[str] = None,
    amount_usdt: float = 0.0, leg: str = "", side: Any = None,
    quantity: Optional[float] = None, price: Optional[float] = None,
    strategy: Optional[str] = None, trial_id: Optional[str] = None,
    reverses_entry_id: Optional[str] = None, metadata: Optional[Dict[str, Any]] = None,
) -> Tuple[str, bool]:
    """Write one ledger row once. Returns (entry id, whether it was new)."""
    if kind not in KINDS:
        raise ValueError(f"unknown ledger kind {kind!r}")
    amount = float(amount_usdt or 0.0)
    if amount != amount or amount in (float("inf"), float("-inf")):
        raise ValueError("ledger amount must be finite")
    occurred = int(occurred_at_ms)
    known = max(occurred, int(known_at_ms if known_at_ms is not None else occurred))
    row_id = entry_id(account_id, paper_trade_id, kind, leg, occurred)
    sign = side if isinstance(side, int) or side is None else side_sign(side)
    cursor = conn.execute(
        """INSERT OR IGNORE INTO paper_account_ledger(
               entry_id, account_id, strategy, trial_id, paper_trade_id, kind, leg,
               source, occurred_at_ms, known_at_ms, side, quantity, price,
               amount_usdt, unit, version, reverses_entry_id, metadata_json)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (row_id, str(account_id), strategy, trial_id, paper_trade_id, kind, leg, source,
         occurred, known, sign, quantity, price, amount, UNIT, LEDGER_VERSION,
         reverses_entry_id, json.dumps(metadata or {}, sort_keys=True, separators=(",", ":"))),
    )
    if cursor.rowcount:
        return row_id, True
    stored = conn.execute("SELECT amount_usdt FROM paper_account_ledger WHERE entry_id=?",
                          (row_id,)).fetchone()[0]
    if abs(float(stored) - amount) > TOLERANCE_USDT:
        raise LedgerConflict(
            f"ledger entry {kind}/{leg} for {paper_trade_id} already booked {stored}, "
            f"replay gave {amount}; book an ADJUSTMENT instead")
    return row_id, False


def open_existing_account(conn: Any, account_id: Any, now_ms: int) -> None:
    """Carry a balance that predates the ledger in as one opening adjustment.

    An account settled by older code has no ledger rows. Without this the
    ledger would disagree with the stored balance for ever.
    """
    account = conn.execute(
        "SELECT initial_balance_usdt, realized_balance_usdt, updated_at_ms FROM paper_accounts "
        "WHERE account_id=?", (str(account_id),)).fetchone()
    if account is None:
        return
    if conn.execute("SELECT 1 FROM paper_account_ledger WHERE account_id=? LIMIT 1",
                    (str(account_id),)).fetchone():
        return
    carried = float(account["realized_balance_usdt"]) - float(account["initial_balance_usdt"])
    if abs(carried) <= TOLERANCE_USDT:
        return
    record(conn, account_id=account_id, kind="ADJUSTMENT", leg="opening_balance",
           occurred_at_ms=int(account["updated_at_ms"]), known_at_ms=int(now_ms),
           amount_usdt=carried, source="pre_ledger_balance",
           metadata={"reason": "balance settled before account-ledger-v1"})


def compensate(conn: Any, original_entry_id: str, *, known_at_ms: int, reason: str,
               replacement_usdt: Optional[float] = None) -> Optional[str]:
    """Reverse a booked amount (and optionally book its replacement) without editing it."""
    row = conn.execute("SELECT * FROM paper_account_ledger WHERE entry_id=?",
                       (original_entry_id,)).fetchone()
    if row is None:
        raise KeyError(original_entry_id)
    delta = -float(row["amount_usdt"]) + float(replacement_usdt or 0.0)
    new_id, _ = record(
        conn, account_id=row["account_id"], kind="ADJUSTMENT",
        occurred_at_ms=int(row["occurred_at_ms"]), known_at_ms=known_at_ms,
        paper_trade_id=row["paper_trade_id"], amount_usdt=delta,
        leg=f"reverse:{original_entry_id}", source="correction",
        strategy=row["strategy"], trial_id=row["trial_id"],
        reverses_entry_id=original_entry_id,
        metadata={"reason": reason, "replacement_usdt": replacement_usdt})
    return new_id


def balance(conn: Any, account_id: Any, initial_usdt: float, *,
            as_of_ms: Optional[int] = None, known_by_ms: Optional[int] = None) -> float:
    """Initial capital plus every booked amount up to ``as_of_ms``.

    With ``known_by_ms`` only rows the system knew by then count: that is the
    balance as it stood when a decision was made.
    """
    # MONEY_ROWS: a 0 USDT row never changes a sum, so only rows that move money are read.
    sql = ("SELECT COALESCE(SUM(amount_usdt), 0) FROM paper_account_ledger "
           "WHERE account_id=? AND amount_usdt<>0")
    args: list = [str(account_id)]
    if as_of_ms is not None:
        sql += " AND occurred_at_ms<=?"
        args.append(int(as_of_ms))
    if known_by_ms is not None:
        sql += " AND known_at_ms<=?"
        args.append(int(known_by_ms))
    return float(initial_usdt) + float(conn.execute(sql, args).fetchone()[0])


def funding_cash_flow(side: Any, base_quantity: float, mark_price: float, rate: float) -> float:
    """Signed USDT the account receives at one funding settlement."""
    sign = side_sign(side) if not isinstance(side, int) else side
    if sign is None:
        raise ValueError("side must be LONG or SHORT")
    return -sign * float(base_quantity) * float(mark_price) * float(rate)


def funding_total(side: Any, settlements: Iterable[Tuple[float, float, float]]) -> float:
    """Sum funding over (base quantity held, mark, rate) settlements."""
    return sum(funding_cash_flow(side, q, mark, rate) for q, mark, rate in settlements)


def entry_cost_bps(row: Any, config: Any) -> float:
    """Entry-side cost not already inside the fill price.

    Bid/ask fills already include the spread. A fill that walked the book
    already includes its slippage, so only the fee is added for it.
    """
    keys = row.keys() if hasattr(row, "keys") else ()
    model = row["entry_fill_model"] if "entry_fill_model" in keys else None
    fee = float(getattr(config, "fee_bps_per_side", 0.0))
    slip = float(getattr(config, "slippage_bps_per_side", 0.0))
    return fee if model == "book-walk-v1" else fee + slip


def incurred_entry_cost_usdt(row: Any, config: Any) -> float:
    notional = float(row["notional_usdt"] or 0.0) if "notional_usdt" in row.keys() else 0.0
    return notional * entry_cost_bps(row, config) / 10_000.0


def exit_cost_reserve_usdt(row: Any, config: Any, *, as_of_ms: Optional[int] = None,
                           partial_fee_booked: bool = False) -> float:
    """Expected exit fee and slippage, kept as a reserve and not booked.

    R2b: when the partial take-profit's fee is already in the balance
    (``partial_fee_booked``), the fee part covers only what is still open at
    ``as_of_ms``. Slippage stays on the whole notional: the closed part's
    slippage is booked with ``COSTS`` at the close. Defaults keep the old figure.
    """
    keys = row.keys()
    notional = float(row["notional_usdt"] or 0.0) if "notional_usdt" in keys else 0.0
    fee = float(getattr(config, "fee_bps_per_side", 0.0))
    slip = float(getattr(config, "slippage_bps_per_side", 0.0))
    open_share = 1.0
    if partial_fee_booked:
        from learning.portfolio import margin_release

        open_share -= margin_release.released_fraction(row, as_of_ms)
    return notional * (fee * open_share + slip) / 10_000.0


def reconcile(conn: Any, account_id: Any) -> Dict[str, Any]:
    """Compare the ledger balance with the account's stored realized balance."""
    account = conn.execute(
        "SELECT initial_balance_usdt, realized_balance_usdt FROM paper_accounts WHERE account_id=?",
        (str(account_id),)).fetchone()
    if account is None:
        return {"ok": False, "reason": "account_missing"}
    ledger = balance(conn, account_id, float(account["initial_balance_usdt"]))
    stored = float(account["realized_balance_usdt"])
    difference = ledger - stored
    return {"ok": abs(difference) <= TOLERANCE_USDT, "ledger_balance_usdt": ledger,
            "account_balance_usdt": stored, "difference_usdt": difference,
            "version": LEDGER_VERSION}


# --- P0.6 · ledger-reads-v1: balance, daily loss and peak read from the ledger ---

# v2 (R2a): reads take known_by_ms, and trade_outcomes gives each trade before and
# after later adjustments.
LEDGER_READS_VERSION = "ledger-reads-v3"
# Bút toán làm thay đổi tiền do giao dịch (khác số dư mang sang từ trước sổ).
TRADING_KINDS = ("PRICE_PNL", "COSTS", "FEE", "FUNDING")
# MONEY_ROWS: the only kinds ``trade_outcomes`` reads. Written out in the query and in the
# partial index ``idx_paper_account_ledger_trade_money`` (SQLite uses a partial index only
# when the query repeats its condition); a test keeps both in step with TRADING_KINDS.
TRADE_OUTCOME_KINDS = ("SETTLE", "ADJUSTMENT") + TRADING_KINDS


def reads_enabled(config: Any) -> bool:
    """Rollback: ``PAPER_ACCOUNT_FIGURES_FROM_LEDGER=false``."""
    return bool(getattr(config, "account_figures_from_ledger", True))


def coverage_start_ms(conn: Any, account_id: Any) -> Optional[int]:
    """Thời điểm sổ bắt đầu phủ tài khoản đã có trước sổ, hoặc None.

    Trước mốc này số dư nằm trong bút toán ``opening_balance`` gộp, nên phép
    đọc lịch sử cũ hơn phải dùng bảng vị thế như trước.
    """
    row = conn.execute(
        "SELECT MIN(occurred_at_ms) FROM paper_account_ledger "
        "WHERE account_id=? AND kind='ADJUSTMENT' AND leg='opening_balance'",
        (str(account_id),)).fetchone()
    return int(row[0]) if row and row[0] is not None else None


def covers(conn: Any, account_id: Any, as_of_ms: int) -> bool:
    start = coverage_start_ms(conn, account_id)
    return start is None or int(as_of_ms) >= start


def _known_clause(known_by_ms: Optional[int]) -> Tuple[str, list]:
    """R2a: ``known_by_ms`` keeps only rows the system knew by then (the decision-time read)."""
    if known_by_ms is None:
        return "", []
    return " AND known_at_ms<=?", [int(known_by_ms)]


def trading_pnl_between(conn: Any, account_id: Any, start_ms: int, end_ms: int, *,
                        known_by_ms: Optional[int] = None) -> float:
    """Tiền giao dịch đã hạch toán trong [start, end], không gồm số dư mang sang.

    Với ``known_by_ms``: chỉ bút toán đã biết tại mốc đó (số dùng lúc quyết định).
    """
    marks = ",".join("?" for _ in TRADING_KINDS)
    known, known_args = _known_clause(known_by_ms)
    row = conn.execute(
        f"""SELECT COALESCE(SUM(amount_usdt), 0) FROM paper_account_ledger
            WHERE account_id=? AND amount_usdt<>0 AND occurred_at_ms>=? AND occurred_at_ms<=?
              AND (kind IN ({marks}) OR (kind='ADJUSTMENT' AND leg<>'opening_balance')){known}""",
        (str(account_id), int(start_ms), int(end_ms), *TRADING_KINDS, *known_args)).fetchone()
    return float(row[0] or 0.0)


def peak_balance(conn: Any, account_id: Any, initial_usdt: float, as_of_ms: int, *,
                 known_by_ms: Optional[int] = None) -> float:
    """Số dư cao nhất sau mỗi lần tất toán đến ``as_of_ms``.

    Các bút toán của cùng một vị thế tại cùng thời điểm (PnL giá rồi chi phí)
    được gộp trước khi cộng dồn, để đỉnh không tính PnL gộp trước phí. Với
    ``known_by_ms``: đỉnh như đã biết tại mốc đó; một điều chỉnh đến muộn không
    kéo đỉnh lúc quyết định xuống.
    """
    known, known_args = _known_clause(known_by_ms)
    query = f"""SELECT SUM(amount_usdt) AS amount FROM paper_account_ledger{{index}}
           WHERE account_id=? AND amount_usdt<>0 AND occurred_at_ms<=?{known}
           GROUP BY occurred_at_ms, COALESCE(paper_trade_id, entry_id)
           ORDER BY occurred_at_ms, COALESCE(paper_trade_id, entry_id)"""
    args = (str(account_id), int(as_of_ms), *known_args)
    # Không có thống kê ANALYZE, SQLite mới (3.5x, bản kèm Python trên Windows) chọn
    # idx_paper_account_ledger_account_time và đọc cả dòng từ chối 0 USDT. Chỉ định
    # chỉ mục một phần chỉ chứa dòng có tiền; sổ cũ chưa có chỉ mục dùng truy vấn thường.
    try:
        rows = conn.execute(query.format(index=" INDEXED BY idx_paper_account_ledger_money"),
                            args).fetchall()
    except sqlite3.OperationalError as error:
        if "idx_paper_account_ledger_money" not in str(error):
            raise
        rows = conn.execute(query.format(index=""), args).fetchall()
    running = peak = float(initial_usdt)
    for row in rows:
        running += float(row["amount"] if hasattr(row, "keys") else row[0])
        peak = max(peak, running)
    return peak


def trade_outcomes(conn: Any, account_id: Any, *, as_of_ms: int,
                   known_by_ms: Optional[int] = None) -> List[Dict[str, Any]]:
    """R2a: net result of each position closed by ``as_of_ms``, oldest first.

    A position counts once its ``SETTLE`` row is known. Its net is the sum of every
    trading row booked for it (price PnL, costs, fees, funding and corrections).
    With ``known_by_ms`` only rows known by then count: the result a decision at
    that time saw. Without it the result includes every later adjustment (funding
    settlements published after the close), so a trade estimated as a win can read
    as a loss. ``adjusted`` says whether any row known after the close moved it.
    """
    known, known_args = _known_clause(known_by_ms)
    marks = ",".join("?" for _ in TRADING_KINDS)
    # Aggregate once per account. A SETTLE row is required even if fees
    # or funding payments were already recorded while a trade was open.
    rows = conn.execute(
        f"""WITH entries AS (
                SELECT paper_trade_id, occurred_at_ms, known_at_ms, kind,
                       CASE WHEN kind IN ({marks}) OR (kind='ADJUSTMENT' AND leg<>'opening_balance')
                            THEN amount_usdt END AS flow
                FROM paper_account_ledger
                WHERE account_id=? AND paper_trade_id IS NOT NULL
                  AND kind IN ('SETTLE', 'ADJUSTMENT', 'PRICE_PNL', 'COSTS', 'FEE', 'FUNDING')
                  AND occurred_at_ms<=?{known}
            )
            SELECT paper_trade_id, MIN(CASE WHEN kind='SETTLE' THEN occurred_at_ms END) AS closed,
                   COALESCE(SUM(flow), 0),
                   MAX(CASE WHEN flow IS NOT NULL THEN known_at_ms END)
                       > MIN(CASE WHEN kind='SETTLE' THEN known_at_ms END)
            FROM entries GROUP BY paper_trade_id HAVING closed IS NOT NULL
            ORDER BY closed, paper_trade_id""",
        (*TRADING_KINDS, str(account_id), int(as_of_ms), *known_args))
    return [{"paper_trade_id": str(tid), "closed_at_ms": int(closed), "net_usdt": float(net),
             "adjusted": bool(adjusted), "basis": "known_by" if known_by_ms is not None else "adjusted"}
            for tid, closed, net, adjusted in rows]


def closed_results(portfolio: Any, conn: Any, at_ms: Optional[int]) -> List[Dict[str, Any]]:
    """Newest first. Only use position PnL for legacy trades without a SETTLE row."""
    cutoff = int(at_ms) if at_ms is not None else 2**62
    account = str(portfolio.account_id)
    results = []
    legacy = ""
    if reads_enabled(portfolio.config) and covers(conn, account, cutoff):
        results = trade_outcomes(conn, account, as_of_ms=cutoff, known_by_ms=at_ms)
        legacy = """AND NOT EXISTS (SELECT 1 FROM paper_account_ledger l
                    WHERE l.account_id=p.account_id AND l.paper_trade_id=p.paper_trade_id
                    AND l.kind='SETTLE')"""
    rows = conn.execute(
        f"""SELECT paper_trade_id, closed_at_ms, net_pnl_usdt FROM paper_portfolio_positions p
            WHERE account_id=? AND allocation_status='CLOSED' AND closed_at_ms<=? {legacy}""",
        (account, cutoff))
    results.extend({"paper_trade_id": str(tid), "closed_at_ms": int(closed), "net_usdt": float(net or 0)}
                   for tid, closed, net in rows)
    return sorted(results, key=lambda r: (r["closed_at_ms"], r["paper_trade_id"]), reverse=True)


def trade_evidence(conn: Any, account_id: Any, *, as_of_ms: int,
                   known_by_ms: Optional[int] = None) -> List[Dict[str, Any]]:
    """For branch audits, one query for all trade events, including signed reversals.

    Keep both a reversed amount and its compensation when summing. A reversal
    learned later must not change the status shown at the original decision.
    """
    known, args = _known_clause(known_by_ms)
    cursor = conn.execute(
        f"""SELECT * FROM paper_account_ledger WHERE account_id=?
            AND paper_trade_id IS NOT NULL AND occurred_at_ms<=?{known}
            ORDER BY occurred_at_ms, known_at_ms, entry_id""",
        (str(account_id), int(as_of_ms), *args))
    names = [column[0] for column in cursor.description]
    rows = [dict(zip(names, row)) for row in cursor]
    reversed_ids = {r["reverses_entry_id"] for r in rows if r["reverses_entry_id"]}
    restored = {r["reverses_entry_id"] for r in rows
                if r["entry_id"] in reversed_ids and r["reverses_entry_id"]}
    for row in rows:
        row["status"] = "booked"
        row["pending_reason"] = None
        if row["entry_id"] in restored and row["kind"] == "FUNDING" and row["leg"] == "estimate":
            row["status"] = "estimated"
            row["pending_reason"] = "funding_source_conflict"
        elif row["entry_id"] in reversed_ids:
            row["status"] = "reversed"
        elif row["kind"] == "FUNDING" and row["leg"] == "estimate":
            row["status"] = "estimated"
            row["pending_reason"] = "awaiting_funding_reconciliation"
    return rows
