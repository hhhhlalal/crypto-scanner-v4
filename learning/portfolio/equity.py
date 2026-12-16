"""Position queries, reserved margin, and mark-to-market equity calculations."""

from __future__ import annotations

import contextvars
import logging
import sqlite3
from contextlib import contextmanager

from config import LEARNING
from learning.portfolio import account_ledger, fill_fees, margin_release
from learning.execution.partial_exit import applied_fraction
from typing import Any, Dict, List, Optional

from learning.portfolio.helpers import _now_ms, _number, _canonical_symbol, realized_partial_r
from learning.portfolio.schema import get_account
from learning.data_quality import timeframe_to_milliseconds


def get_position(portfolio: Any, conn: Any, trade_id: str) -> Optional[Any]:
    return conn.execute(
        """
        SELECT * FROM paper_portfolio_positions
        WHERE account_id=? AND paper_trade_id=?
        """,
        (portfolio.account_id, trade_id),
    ).fetchone()


def get_reserved_margin(portfolio: Any, conn: Any, as_of_ms: Optional[int] = None) -> float:
    """Margin held by open positions; margin-release-v1 frees a partial known by ``as_of_ms``."""
    rows = conn.execute(
        """
        SELECT p.margin_usdt, t.partial_time_ms, t.partial_tp_fraction,
               t.partial_fraction_applied
        FROM paper_portfolio_positions AS p
        LEFT JOIN paper_trades AS t ON t.paper_trade_id=p.paper_trade_id
        WHERE p.account_id=? AND p.allocation_status='OPEN'
        """,
        (portfolio.account_id,),
    ).fetchall()
    return sum(margin_release.held_margin(row, portfolio.config, as_of_ms) for row in rows)


def get_open_risk(portfolio: Any, conn: Any, side: Optional[str] = None) -> float:
    """Tổng loss-at-stop đã cấp cho các vị thế đang mở."""
    side_clause = " AND side=?" if side else ""
    params = (portfolio.account_id, str(side).upper()) if side else (portfolio.account_id,)
    row = conn.execute(
        f"""
        SELECT COALESCE(SUM(COALESCE(total_risk_at_stop_usdt, actual_risk_usdt)), 0.0) AS total
        FROM paper_portfolio_positions
        WHERE account_id=? AND allocation_status='OPEN'{side_clause}
        """,
        params,
    ).fetchone()
    return float(row["total"] or 0.0)


# R4d: while a stopped candle step is replayed at its own clock, a candle counts as a
# mark only once it closed ``candle_close_grace_ms`` before that clock, the rule the step
# used to evaluate its bars. A candle stored after the stop (closing at the clock or
# later) is never read back into the stopped step's peak.
_REPLAY_CLOSED_BY: contextvars.ContextVar[Optional[int]] = contextvars.ContextVar(
    "r4d_replay_closed_by", default=None)


@contextmanager
def replaying_step(as_of_ms: int, grace_ms: int):
    token = _REPLAY_CLOSED_BY.set(int(as_of_ms) - max(0, int(grace_ms)))
    try:
        yield
    finally:
        _REPLAY_CLOSED_BY.reset(token)


def position_mark_at(
    portfolio: Any, conn: Any, row: Any, as_of_ms: int, *, prefer_live: bool
) -> tuple[float, str, bool]:
    """Giá mark causal tại thời điểm cấp vốn; live chỉ dùng cho snapshot hiện tại."""
    entry = float(row["entry_price"])
    from config import LIVE_PRICES
    if prefer_live:
        live = _number(row["tracker_live_mark_price"])
        live_ms = _number(row["tracker_live_mark_time_ms"])
        if (live is not None and live > 0 and live_ms is not None
                and 0 <= as_of_ms - live_ms <= LIVE_PRICES.stale_seconds * 1000):
            return float(live), str(row["tracker_live_mark_source"] or "live"), False

    timeframe = str(row["timeframe"])
    cutoff_ms = int(as_of_ms) - timeframe_to_milliseconds(timeframe)
    closed_by = _REPLAY_CLOSED_BY.get()
    if closed_by is not None:
        cutoff_ms = min(cutoff_ms, closed_by - timeframe_to_milliseconds(timeframe))
    canonical = _canonical_symbol(row["symbol"])
    candidates = list(
        dict.fromkeys(
            (
                str(row["symbol"]).strip().upper(),
                canonical,
                f"{canonical}:USDT",
            )
        )
    )
    for symbol in candidates:
        mark = conn.execute(
            """
            SELECT close, event_time_ms FROM bars
            WHERE exchange=? AND symbol=? AND timeframe=?
              AND event_time_ms<=?
            ORDER BY event_time_ms DESC LIMIT 1
            """,
            (row["exchange"], symbol, timeframe, cutoff_ms),
        ).fetchone()
        if mark is not None and (_number(mark["close"], 0) or 0) > 0:
            stale = as_of_ms - (int(mark["event_time_ms"]) + timeframe_to_milliseconds(timeframe)) > timeframe_to_milliseconds(timeframe)
            return float(mark["close"]), "stale_closed_candle" if stale else "closed_candle_asof", stale

    last_closed = _number(row["tracker_last_mark_price"])
    last_evaluated = _number(row["tracker_last_evaluated_ms"])
    if (
        last_closed is not None and last_closed > 0
        and last_evaluated is not None
        and last_evaluated <= as_of_ms
    ):
        stale = as_of_ms - last_evaluated > 2 * timeframe_to_milliseconds(timeframe)
        return float(last_closed), "stale_tracker_mark" if stale else "tracker_closed_mark", stale
    opened = _number(dict(row).get("opened_at_ms"))
    if not prefer_live and opened is not None and 0 <= as_of_ms-opened <= timeframe_to_milliseconds(timeframe):
        return entry, "recent_fill_asof", False
    return entry, "entry_fallback_missing_mark", True


def equity_state(
    portfolio: Any, conn: Any, as_of_ms: int, *, prefer_live: bool = False
) -> Dict[str, Any]:
    """Tái dựng balance/equity point-in-time cho sizing không nhìn tương lai.

    R4a: chỉ đọc. Mốc đỉnh trả về đã gồm vốn hiện tại để cầu dao tính đúng,
    nhưng hàm không ghi gì. Đường xử lý sự kiện gọi ``observe_equity`` để ghi.
    """
    account = get_account(portfolio, conn)
    initial = float(account["initial_balance_usdt"])
    realized_row = conn.execute(
        """
        SELECT COALESCE(SUM(net_pnl_usdt), 0.0) AS pnl
        FROM paper_portfolio_positions
        WHERE account_id=? AND allocation_status='CLOSED'
          AND closed_at_ms IS NOT NULL AND closed_at_ms<=?
        """,
        (portfolio.account_id, int(as_of_ms)),
    ).fetchone()
    realized_balance = initial + float(realized_row["pnl"] or 0.0)
    balance_source = "positions"
    if account_ledger.reads_enabled(portfolio.config) and account_ledger.covers(
            conn, portfolio.account_id, int(as_of_ms)):
        # P0.6: the ledger is the source of money; it also carries the
        # balance-floor adjustment that the sum of closed PnL leaves out.
        realized_balance = account_ledger.balance(
            conn, portfolio.account_id, initial, as_of_ms=int(as_of_ms), known_by_ms=int(as_of_ms))
        balance_source = "ledger"
    rows = conn.execute(
        """
        SELECT p.*, t.exchange, t.timeframe,
               t.status AS tracker_status, t.partial_time_ms,
               t.partial_tp_r, t.entry_fill_model, t.partial_tp_fraction, t.partial_fraction_applied, t.partial_realized_r, t.partial_exit_price,
               t.live_mark_price AS tracker_live_mark_price,
               t.live_mark_time_ms AS tracker_live_mark_time_ms,
               t.live_mark_source AS tracker_live_mark_source,
               t.last_mark_price AS tracker_last_mark_price,
               t.last_evaluated_ms AS tracker_last_evaluated_ms,
               t.cost_r AS tracker_cost_r
        FROM paper_portfolio_positions AS p
        JOIN paper_trades AS t ON t.paper_trade_id=p.paper_trade_id
        WHERE p.account_id=? AND p.opened_at_ms IS NOT NULL
          AND p.opened_at_ms<=?
          AND (p.closed_at_ms IS NULL OR p.closed_at_ms>?)
          AND p.allocation_status IN ('OPEN', 'CLOSED')
        ORDER BY p.opened_at_ms, p.paper_trade_id
        """,
        (portfolio.account_id, int(as_of_ms), int(as_of_ms)),
    ).fetchall()
    unrealized = 0.0
    orphan_positions = conn.execute("""SELECT COUNT(*) FROM paper_portfolio_positions p
        LEFT JOIN paper_trades t ON t.paper_trade_id=p.paper_trade_id
        WHERE p.account_id=? AND t.paper_trade_id IS NULL AND p.allocation_status='OPEN'
          AND (p.opened_at_ms IS NULL OR p.opened_at_ms<=?)""",
        (portfolio.account_id, int(as_of_ms))).fetchone()[0]
    missing_marks = int(orphan_positions)
    marks: List[Dict[str, Any]] = []
    config = getattr(portfolio, "learning_config", LEARNING)
    incurred_costs = exit_reserve = 0.0
    for row in rows:
        mark, source, missing = position_mark_at(
            portfolio, conn, row, int(as_of_ms), prefer_live=prefer_live
        )
        missing_marks += int(missing)
        entry = float(row["entry_price"])
        stop = float(row["stop_loss"])
        unit_risk = abs(entry - stop)
        direction = 1.0 if str(row["side"]).upper() == "LONG" else -1.0
        current_r = direction * (mark - entry) / unit_risk if unit_risk else 0.0
        partial_before_asof = (
            row["partial_time_ms"] is not None
            and int(row["partial_time_ms"]) <= int(as_of_ms)
        )
        if partial_before_asof:
            fraction = applied_fraction(row)
            gross_r = realized_partial_r(row) * fraction + current_r * (1.0 - fraction)
        else:
            gross_r = current_r
        cost_r = None
        evaluated_ms = _number(row["tracker_last_evaluated_ms"])
        if prefer_live or (evaluated_ms is not None and evaluated_ms <= as_of_ms):
            cost_r = _number(row["tracker_cost_r"])
        risk_usdt = float(row["actual_risk_usdt"] or 0.0)
        if cost_r is None:
            # P0.6: the entry cost is incurred at the fill, so an open position
            # carries it at once; the exit cost stays a reserve and is not booked.
            incurred = account_ledger.incurred_entry_cost_usdt(row, config)
            pnl = risk_usdt * gross_r - incurred
        else:
            incurred = None
            pnl = risk_usdt * (gross_r - cost_r)
        incurred_costs += incurred or 0.0
        exit_reserve += account_ledger.exit_cost_reserve_usdt(
            row, config, as_of_ms=int(as_of_ms),
            partial_fee_booked=row["partial_time_ms"] is not None and balance_source == "ledger"
            and fill_fees.partial_fee_booked(
                conn, portfolio.account_id, row["paper_trade_id"], int(as_of_ms)))
        unrealized += pnl
        marks.append(
            {
                "paper_trade_id": str(row["paper_trade_id"]),
                "mark_price": mark,
                "mark_source": source,
                "mark_unavailable": missing,
                "unrealized_pnl_usdt": pnl,
            }
        )
    equity = realized_balance + unrealized
    risk_equity = 0.0 if missing_marks else max(0.0, min(realized_balance, equity))
    # Historical sizing must not read the future scalar high-water mark.
    # R4c: a peak kept as durable evidence (its write failed) counts as soon as it is stored.
    peak = conn.execute("""SELECT MAX(equity_usdt) FROM (
            SELECT equity_usdt FROM paper_equity_peaks WHERE account_id=? AND observed_at_ms<=?
            UNION ALL
            SELECT equity_usdt FROM paper_equity_peak_evidence WHERE account_id=? AND observed_at_ms<=?)""",
        (portfolio.account_id, int(as_of_ms), portfolio.account_id, int(as_of_ms))).fetchone()[0]
    prev_hwm = max(initial, float(peak or initial))
    current_hwm = max(prev_hwm, equity) if not missing_marks else prev_hwm
    return {
        "as_of_ms": int(as_of_ms),
        "realized_balance_usdt": realized_balance,
        "balance_source": balance_source,
        "unrealized_pnl_usdt": unrealized,
        "equity_usdt": equity,
        "risk_equity_usdt": risk_equity,
        "equity_high_water_mark_usdt": current_hwm,
        "recorded_high_water_mark_usdt": prev_hwm,
        "reserved_margin_usdt": sum(margin_release.held_margin(row, portfolio.config, int(as_of_ms))
                                   for row in rows),
        "open_risk_usdt": sum(float(row["actual_risk_usdt"] or 0.0) for row in rows),
        "missing_marks": missing_marks,
        "open_incurred_entry_costs_usdt": incurred_costs,
        "open_exit_cost_reserve_usdt": exit_reserve,
        "orphan_positions": int(orphan_positions),
        "marks": marks,
    }


PEAK_RECORDING_VERSION = "equity-peak-on-events-v4"
# R4c: when the peak write fails, the step's own write transaction keeps the peak as a row
# of this table (account, time, value), so it survives a restart. Upgrade: the table is
# created by ``initialize_schema`` (CREATE TABLE IF NOT EXISTS). Rollback: older code ignores
# the table; fold first (any later step does it) or the kept peaks are not read.
PEAK_EVIDENCE_TABLE = "paper_equity_peak_evidence"
UNRECONCILED_PEAK_REASON = "EQUITY_PEAK_UNRECONCILED"
# R4d: a candle step writes its evaluations in per-trade transactions and observes the
# peak in sync. A stop between the two lost the step's peak, and the next step measured
# with later prices. The step first stores this mark in a transaction of its own; sync
# deletes it in the transaction that observes the peak. A mark left by a stop makes the
# next candle step replay the stopped step at its own clock (bars up to that clock, the
# marks it wrote) before going on, and keeps new entries blocked until then.
# Upgrade: ``initialize_schema`` creates the table. Rollback: older code ignores it.
STEP_MARK_TABLE = "paper_equity_step_marks"

_log = logging.getLogger("learning._portfolio_equity")


def _upsert_peak(portfolio: Any, conn: Any, as_of_ms: int, value: float) -> None:
    """Write one peak; keeps the larger value and never rewinds the account's scalar."""
    conn.execute("""INSERT INTO paper_equity_peaks(account_id, observed_at_ms, equity_usdt)
        VALUES (?,?,?) ON CONFLICT(account_id,observed_at_ms)
        DO UPDATE SET equity_usdt=MAX(equity_usdt,excluded.equity_usdt)""",
        (portfolio.account_id, int(as_of_ms), float(value)))
    # The compatibility scalar remains the all-time maximum, never rewound by replay.
    conn.execute("""UPDATE paper_accounts SET
        equity_high_water_mark_usdt=MAX(COALESCE(equity_high_water_mark_usdt,initial_balance_usdt),?),
        updated_at_ms=MAX(updated_at_ms,?) WHERE account_id=?""",
        (float(value), int(as_of_ms), portfolio.account_id))


def _new_peak(state: Dict[str, Any]) -> Optional[float]:
    current_hwm = float(state["equity_high_water_mark_usdt"])
    if state["missing_marks"] or current_hwm <= float(state["recorded_high_water_mark_usdt"]):
        return None
    return current_hwm


def record_equity_peak(portfolio: Any, conn: Any, state: Dict[str, Any]) -> bool:
    """R4a: ghi đỉnh vốn từ một trạng thái do ``equity_state`` trả về.

    Chỉ đường xử lý sự kiện của tài khoản mô phỏng được gọi hàm này; báo cáo và bảng
    điều khiển không gọi. Không ghi khi thiếu giá đánh dấu, và không bao giờ kéo đỉnh
    đã ghi xuống.
    """
    value = _new_peak(state)
    if value is None:
        return False
    _upsert_peak(portfolio, conn, int(state["as_of_ms"]), value)
    return True


def _savepoint(conn: Any, name: str, write) -> Optional[sqlite3.Error]:
    """Run ``write`` so a SQLite error undoes only its own rows, never the caller's step."""
    conn.execute(f"SAVEPOINT {name}")
    try:
        write()
    except sqlite3.Error as exc:
        conn.execute(f"ROLLBACK TO {name}")
        conn.execute(f"RELEASE {name}")
        return exc
    except BaseException:
        conn.execute(f"ROLLBACK TO {name}")
        conn.execute(f"RELEASE {name}")
        raise
    conn.execute(f"RELEASE {name}")
    return None


def _keep_evidence(portfolio: Any, conn: Any, as_of_ms: int, value: float, error: Exception) -> None:
    """Store the step's peak in the step's own transaction. A failure here aborts the step."""
    conn.execute(f"""INSERT INTO {PEAK_EVIDENCE_TABLE}
        (account_id, observed_at_ms, equity_usdt, reason, created_at_ms) VALUES (?,?,?,?,?)
        ON CONFLICT(account_id, observed_at_ms)
        DO UPDATE SET equity_usdt=MAX(equity_usdt, excluded.equity_usdt), reason=excluded.reason""",
        (portfolio.account_id, int(as_of_ms), float(value), str(error)[:200], _now_ms()))


def _record_or_keep(portfolio: Any, conn: Any, state: Dict[str, Any]) -> Dict[str, Any]:
    """Write the peak of ``state``; if SQLite refuses, keep it as evidence in the same transaction."""
    outcome: Dict[str, Any] = {}

    def write() -> None:
        outcome["recorded"] = bool(record_equity_peak(portfolio, conn, state))

    error = _savepoint(conn, "r4c_peak", write)
    if error is None:
        return {"recorded": outcome["recorded"]}
    value = _new_peak(state)
    if value is not None:
        _keep_evidence(portfolio, conn, int(state["as_of_ms"]), value, error)
    _log.warning("Equity peak write failed at %s; kept in %s: %s",
                 int(state["as_of_ms"]), PEAK_EVIDENCE_TABLE, error)
    return {"recorded": False, "reason": "write_failed", "error": str(error),
            "kept": value is not None}


def pending_equity_peaks(portfolio: Any, conn: Any = None) -> List[Dict[str, Any]]:
    """Đỉnh đã chốt cùng bước nhưng chưa nhập vào ``paper_equity_peaks`` (đọc từ SQLite)."""
    if not getattr(portfolio, "enabled", False):
        return []

    def read(c: Any) -> List[Dict[str, Any]]:
        rows = c.execute(f"""SELECT observed_at_ms, equity_usdt, reason FROM {PEAK_EVIDENCE_TABLE}
            WHERE account_id=? ORDER BY observed_at_ms""", (portfolio.account_id,)).fetchall()
        return [{"as_of_ms": int(r[0]), "equity_usdt": float(r[1]), "reason": r[2]} for r in rows]

    if conn is not None:
        return read(conn)
    with portfolio.store._connect() as own:
        return read(own)


def unreconciled_equity_peaks(conn: Any, account_id: Any, as_of_ms: int) -> int:
    """Kept peaks up to ``as_of_ms`` whose value is not yet in ``paper_equity_peaks``."""
    return int(conn.execute(f"""SELECT COUNT(*) FROM {PEAK_EVIDENCE_TABLE} AS e
        WHERE e.account_id=? AND e.observed_at_ms<=? AND NOT EXISTS (
            SELECT 1 FROM paper_equity_peaks AS p WHERE p.account_id=e.account_id
              AND p.observed_at_ms=e.observed_at_ms AND p.equity_usdt>=e.equity_usdt)""",
        (str(account_id), int(as_of_ms))).fetchone()[0])


def open_step_mark(portfolio: Any, as_of_ms: int) -> None:
    """Store the step's clock before it writes anything; a failure here aborts the step."""
    if not getattr(portfolio, "enabled", False):
        return
    with portfolio.store._connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(f"""INSERT OR IGNORE INTO {STEP_MARK_TABLE}(account_id, observe_at_ms, created_at_ms)
            VALUES (?,?,?)""", (portfolio.account_id, int(as_of_ms), _now_ms()))


def close_step_marks(portfolio: Any, conn: Any, as_of_ms: int) -> int:
    """In the step's sync transaction: its peak is observed, so its mark (and older ones) go."""
    return int(conn.execute(f"DELETE FROM {STEP_MARK_TABLE} WHERE account_id=? AND observe_at_ms<=?",
                            (portfolio.account_id, int(as_of_ms))).rowcount)


def open_step_marks(portfolio: Any, before_ms: Optional[int] = None) -> List[int]:
    """Clocks of candle steps that stopped before their sync, oldest first."""
    if not getattr(portfolio, "enabled", False):
        return []
    with portfolio.store._connect() as conn:
        rows = conn.execute(f"""SELECT observe_at_ms FROM {STEP_MARK_TABLE}
            WHERE account_id=? AND observe_at_ms<? ORDER BY observe_at_ms""",
            (portfolio.account_id, int(before_ms) if before_ms is not None else 2 ** 62)).fetchall()
    return [int(r[0]) for r in rows]


def unreconciled_step_marks(conn: Any, account_id: Any, as_of_ms: int) -> int:
    """Stopped candle steps before ``as_of_ms``: their peak is not known yet."""
    return int(conn.execute(f"""SELECT COUNT(*) FROM {STEP_MARK_TABLE}
        WHERE account_id=? AND observe_at_ms<?""", (str(account_id), int(as_of_ms))).fetchone()[0])


def flush_pending_equity_peaks(portfolio: Any, conn: Any) -> int:
    """Nhập các đỉnh đã giữ vào ``paper_equity_peaks`` trên ``conn`` của bên gọi.

    Dùng đúng tài khoản, mốc và giá trị đã lưu cùng bước sinh ra chúng; không tính lại từ
    giá mới. Không xóa bằng chứng: giao dịch của bên gọi vẫn có thể bị hoàn tác. Bước kế
    tiếp xóa chúng trong giao dịch của nó. Nếu SQLite từ chối, bằng chứng vẫn còn và cổng
    cấp vốn chặn mở mới với lý do ``EQUITY_PEAK_UNRECONCILED``.
    """
    pending = pending_equity_peaks(portfolio, conn)
    if not pending:
        return 0

    def write() -> None:
        for item in pending:
            _upsert_peak(portfolio, conn, item["as_of_ms"], item["equity_usdt"])

    error = _savepoint(conn, "r4c_fold", write)
    if error is not None:
        _log.warning("Kept equity peaks could not be folded (%d): %s", len(pending), error)
        return 0
    return len(pending)


def observe_equity(
    portfolio: Any, conn: Any, as_of_ms: int, *, prefer_live: bool = False
) -> Dict[str, Any]:
    """Trạng thái vốn tại một sự kiện của tài khoản, kèm ghi đỉnh nếu có đỉnh mới.

    Nhập trước các đỉnh đã giữ từ bước trước, để mốc của cầu dao không thiếu chúng.
    """
    flush_pending_equity_peaks(portfolio, conn)
    state = equity_state(portfolio, conn, int(as_of_ms), prefer_live=prefer_live)
    _record_or_keep(portfolio, conn, state)
    return state


def observe_step_equity(portfolio: Any, conn: Any, as_of_ms: int) -> Dict[str, Any]:
    """R4c: đỉnh vốn cuối bước, ghi trong chính giao dịch ghi cuối của bước (``conn`` giữ khóa).

    Đường nến gọi trong giao dịch ``sync``; đường báo giá gọi cuối giao dịch khớp lệnh, hoặc
    trong ``sync`` khi bước có khớp/thoát. Khi đã giữ khóa ghi, SQLite không trả
    ``database is locked``; nếu ghi đỉnh vẫn lỗi, đỉnh được giữ làm bằng chứng trong cùng
    giao dịch nên còn sau khi khởi động lại. Kết quả của bước không bị hoàn tác.
    Lỗi không phải của SQLite vẫn văng ra để lộ bug.
    """
    if not getattr(portfolio, "enabled", False):
        return {"recorded": False, "reason": "portfolio_disabled", "as_of_ms": int(as_of_ms)}
    if get_account(portfolio, conn) is None:
        return {"recorded": False, "reason": "account_missing", "as_of_ms": int(as_of_ms)}
    flush_pending_equity_peaks(portfolio, conn)
    state = equity_state(portfolio, conn, int(as_of_ms), prefer_live=True)
    outcome = _record_or_keep(portfolio, conn, state)
    t = PEAK_EVIDENCE_TABLE
    flushed = conn.execute(f"""DELETE FROM {t}
        WHERE {t}.account_id=? AND EXISTS (
            SELECT 1 FROM paper_equity_peaks AS p WHERE p.account_id={t}.account_id
              AND p.observed_at_ms={t}.observed_at_ms AND p.equity_usdt>={t}.equity_usdt)""",
        (portfolio.account_id,)).rowcount
    pending = len(pending_equity_peaks(portfolio, conn))
    result = {"recorded": outcome["recorded"], "as_of_ms": int(as_of_ms), "pending": pending,
              "flushed": int(flushed), "missing_marks": int(state["missing_marks"])}
    if "reason" in outcome:
        result.update(reason=outcome["reason"], error=outcome["error"], kept=outcome["kept"])
    return result


def observe_equity_after_step(portfolio: Any, as_of_ms: int) -> Dict[str, Any]:
    """Đỉnh cuối bước trong một giao dịch riêng, cho bên gọi không có giao dịch của bước.

    Đường nến và đường báo giá dùng ``observe_step_equity`` trong giao dịch của bước. Hàm
    này chỉ còn cho bên gọi khác; khi chính ``BEGIN`` bị khóa thì không có gì được lưu.
    """
    if not getattr(portfolio, "enabled", False):
        return {"recorded": False, "reason": "portfolio_disabled", "as_of_ms": int(as_of_ms)}
    try:
        with portfolio.store._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            return observe_step_equity(portfolio, conn, as_of_ms)
    except sqlite3.Error as exc:
        _log.warning("Equity peak transaction failed at %s: %s", int(as_of_ms), exc)
        return {"recorded": False, "reason": "write_failed", "error": str(exc),
                "as_of_ms": int(as_of_ms), "kept": False}
