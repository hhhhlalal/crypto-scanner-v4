"""Position queries, reserved margin, and mark-to-market equity calculations."""

from __future__ import annotations

import logging
import sqlite3

from config import LEARNING
from learning import account_ledger, fill_fees, margin_release
from learning.partial_exit import applied_fraction
from typing import Any, Dict, List, Optional

from learning._portfolio_helpers import _number, _canonical_symbol, realized_partial_r
from learning._portfolio_schema import get_account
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
            conn, portfolio.account_id, initial, as_of_ms=int(as_of_ms))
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
            partial_fee_booked=balance_source == "ledger" and fill_fees.partial_fee_booked(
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
    peak = conn.execute("""SELECT MAX(equity_usdt) FROM paper_equity_peaks
        WHERE account_id=? AND observed_at_ms<=?""", (portfolio.account_id, int(as_of_ms))).fetchone()[0]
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


PEAK_RECORDING_VERSION = "equity-peak-on-events-v2"


def record_equity_peak(portfolio: Any, conn: Any, state: Dict[str, Any]) -> bool:
    """R4a: ghi đỉnh vốn từ một trạng thái do ``equity_state`` trả về.

    Chỉ đường xử lý sự kiện của tài khoản mô phỏng được gọi hàm này
    (``observe_equity``); báo cáo và bảng điều khiển không gọi. Không ghi khi
    thiếu giá đánh dấu, và không bao giờ kéo đỉnh đã ghi xuống.
    """
    current_hwm = float(state["equity_high_water_mark_usdt"])
    if state["missing_marks"] or current_hwm <= float(state["recorded_high_water_mark_usdt"]):
        return False
    as_of_ms = int(state["as_of_ms"])
    conn.execute("""INSERT INTO paper_equity_peaks(account_id, observed_at_ms, equity_usdt)
        VALUES (?,?,?) ON CONFLICT(account_id,observed_at_ms)
        DO UPDATE SET equity_usdt=MAX(equity_usdt,excluded.equity_usdt)""",
        (portfolio.account_id, as_of_ms, current_hwm))
    # The compatibility scalar remains the all-time maximum, never rewound by replay.
    conn.execute("""UPDATE paper_accounts SET
        equity_high_water_mark_usdt=MAX(COALESCE(equity_high_water_mark_usdt,initial_balance_usdt),?),
        updated_at_ms=MAX(updated_at_ms,?) WHERE account_id=?""",
        (current_hwm, as_of_ms, portfolio.account_id))
    return True


_PENDING_PEAKS_ATTR = "_pending_equity_peaks"
_log = logging.getLogger(__name__)


def pending_equity_peaks(portfolio: Any) -> List[Dict[str, Any]]:
    """Đỉnh của các bước đã chốt nhưng chưa ghi được (vd. SQLite báo khóa)."""
    pending = getattr(portfolio, _PENDING_PEAKS_ATTR, None)
    if pending is None:
        pending = []
        setattr(portfolio, _PENDING_PEAKS_ATTR, pending)
    return pending


def flush_pending_equity_peaks(portfolio: Any, conn: Any) -> int:
    """Ghi các đỉnh còn treo trên ``conn`` của bên gọi, theo đúng mốc của bước sinh ra chúng.

    Ở đường vào lệnh, ``conn`` đang giữ khóa ghi của bước (``BEGIN IMMEDIATE``), nên đỉnh
    bị lỡ có mặt trước khi cầu dao quyết. Hàm không xóa hàng chờ: giao dịch của bên gọi
    vẫn có thể bị hoàn tác. ``observe_equity_after_step`` xóa sau khi giao dịch của nó
    chốt xong. Ghi lặp an toàn vì ``record_equity_peak`` chỉ giữ giá trị lớn nhất.
    """
    pending = pending_equity_peaks(portfolio)
    for item in list(pending):
        state = item.get("state")
        if state is None:
            # equity_state cũng lỗi: tính lại tại mốc cũ từ dữ liệu đã chốt.
            state = equity_state(portfolio, conn, int(item["as_of_ms"]), prefer_live=True)
        record_equity_peak(portfolio, conn, state)
    return len(pending)


def observe_equity(
    portfolio: Any, conn: Any, as_of_ms: int, *, prefer_live: bool = False
) -> Dict[str, Any]:
    """Trạng thái vốn tại một sự kiện của tài khoản, kèm ghi đỉnh nếu có đỉnh mới.

    Ghi trước các đỉnh còn treo từ bước trước, để mốc của cầu dao không thiếu chúng.
    """
    flush_pending_equity_peaks(portfolio, conn)
    state = equity_state(portfolio, conn, int(as_of_ms), prefer_live=prefer_live)
    record_equity_peak(portfolio, conn, state)
    return state


def observe_equity_after_step(portfolio: Any, as_of_ms: int) -> Dict[str, Any]:
    """Cuối mỗi bước (giá hoặc nến): ghi đỉnh tại mốc của bước, dù có ai xem báo cáo hay không.

    Bước đã chốt sổ trước khi gọi hàm này, nên lỗi ghi đỉnh không được làm mất kết quả
    của bước. Khi SQLite báo lỗi (vd. ``database is locked`` sau ``busy_timeout``), hàm
    giữ đỉnh trong hàng chờ của tài khoản, ghi log, trả trạng thái lỗi cho bên gọi, và
    lần quan sát vốn kế tiếp (cuối bước sau, cổng vào lệnh, cấp vốn) ghi lại nó.
    Lỗi không phải của SQLite vẫn văng ra để lộ bug.
    """
    if not getattr(portfolio, "enabled", False):
        return {"recorded": False, "reason": "portfolio_disabled", "as_of_ms": int(as_of_ms)}
    state: Optional[Dict[str, Any]] = None
    pending = pending_equity_peaks(portfolio)
    flushed = len(pending)
    try:
        with portfolio.store._connect() as conn:
            if get_account(portfolio, conn) is None:
                return {"recorded": False, "reason": "account_missing", "as_of_ms": int(as_of_ms)}
            flush_pending_equity_peaks(portfolio, conn)
            state = equity_state(portfolio, conn, int(as_of_ms), prefer_live=True)
            recorded = record_equity_peak(portfolio, conn, state)
    except sqlite3.Error as exc:
        pending.append({"as_of_ms": int(as_of_ms), "state": state})
        _log.warning("Equity peak write failed at %s; kept for retry (%d pending): %s",
                     int(as_of_ms), len(pending), exc)
        return {"recorded": False, "reason": "write_failed", "error": str(exc),
                "as_of_ms": int(as_of_ms), "pending": len(pending), "flushed": 0}
    del pending[:flushed]  # committed above
    return {"recorded": bool(recorded), "as_of_ms": int(as_of_ms), "pending": 0, "flushed": flushed,
            "missing_marks": int(state["missing_marks"])}
