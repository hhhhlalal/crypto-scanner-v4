"""Live price matching — extracted from PaperTradeTracker.

Handles real-time live price matching for entry fills, take-profit/stop-loss
exits, DCA scale-ins, and live mark price updates.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from config import LEARNING
from learning._tracker_helpers import (
    ACTIVE_STATUSES,
    OPEN_LIKE_STATUSES,
    _canonical_symbol,
    _now_ms,
    _number,
    _policy_for_trade,
)


def universe_mark_map(universe: Optional[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Lấy mark/last live mà không dùng nó để đánh giá outcome."""
    output: Dict[str, Dict[str, Any]] = {}
    for key, bundle in (universe or {}).items():
        mark = _number(getattr(bundle, "mark_price", None))
        source = "futures_mark"
        if mark is None or mark <= 0:
            mark = _number(getattr(bundle, "last_price", None))
            source = "ticker_last"
        if mark is None or mark <= 0:
            continue

        mark_time_ms = _number(getattr(bundle, "as_of_ms", None))
        if mark_time_ms is None:
            fetched_at = _number(getattr(bundle, "fetched_at", None))
            mark_time_ms = fetched_at * 1000.0 if fetched_at is not None else _now_ms()
        payload = {
            "price": float(mark),
            "time_ms": int(mark_time_ms),
            "source": source,
        }
        aliases = {
            str(key).strip().upper(),
            str(getattr(bundle, "symbol", key)).strip().upper(),
            _canonical_symbol(key),
            _canonical_symbol(getattr(bundle, "symbol", key)),
        }
        for alias in aliases:
            if alias:
                output[alias] = payload
    return output


def refresh_live_marks(tracker: Any, universe: Dict[str, Any]) -> Dict[str, int]:
    """Lưu giá quan sát live riêng khỏi mark của nến đóng."""
    if not bool(tracker.config.enabled):
        return {"active": 0, "updated": 0, "missing": 0}

    marks = universe_mark_map(universe)
    placeholders = ",".join("?" for _ in ACTIVE_STATUSES)
    with tracker.store._connect() as conn:
        trades = conn.execute(
            f"""
            SELECT paper_trade_id, symbol FROM paper_trades
            WHERE status IN ({placeholders})
            """,
            tuple(sorted(ACTIVE_STATUSES)),
        ).fetchall()
        updated = 0
        missing = 0
        for trade in trades:
            exact = str(trade["symbol"]).strip().upper()
            mark = marks.get(exact) or marks.get(_canonical_symbol(exact))
            if mark is None:
                missing += 1
                continue
            cursor = conn.execute(
                """
                UPDATE paper_trades
                SET live_mark_price=?, live_mark_time_ms=?, live_mark_source=?
                WHERE paper_trade_id=? AND COALESCE(live_mark_time_ms,0)<=?
                """,
                (
                    mark["price"],
                    mark["time_ms"],
                    mark["source"],
                    trade["paper_trade_id"],
                    mark["time_ms"],
                ),
            )
            updated += cursor.rowcount
    return {"active": len(trades), "updated": updated, "missing": missing}


def update_with_live_prices(
    tracker: Any,
    quotes: Dict[str, Dict[str, Any]],
    *,
    now_ms: Optional[int] = None,
) -> Dict[str, Any]:
    """Khớp lệnh và chốt lời/cắt lỗ theo đúng giá live thời gian thực (không chờ nến đóng)."""
    if not bool(tracker.config.enabled) or not quotes:
        return {"evaluated": 0, "filled": 0, "exited": 0, "dca_count": 0, "dca_scale_ins": 0, "transitions": []}

    try:
        from live_prices import contract_id
    except ImportError:
        contract_id = lambda ex, s: None

    now = int(now_ms if now_ms is not None else _now_ms())
    placeholders = ",".join("?" for _ in ACTIVE_STATUSES)
    transitions: List[Dict[str, Any]] = []
    filled_count = 0
    exited_count = 0
    dca_count = 0

    with tracker.store._connect() as conn:
        trades = conn.execute(
            f"""
            SELECT * FROM paper_trades
            WHERE status IN ({placeholders})
            ORDER BY signal_time_ms, paper_trade_id
            """,
            tuple(sorted(ACTIVE_STATUSES)),
        ).fetchall()

        for trade in trades:
            sym = str(trade["symbol"]).strip().upper()
            c_sym = _canonical_symbol(sym)
            base = sym.split("/")[0]
            contract = contract_id(trade["exchange"], sym)
            # Tìm quote phù hợp theo thứ tự ưu tiên
            quote = (
                quotes.get(sym)
                or quotes.get(c_sym)
                or (quotes.get(contract) if contract else None)
                or quotes.get(f"{base}/USDT")
                or (quotes.get("PAXG/USDT") if base in ("XAU", "GOLD") else None)
                or (quotes.get("PAXGUSDT") if base in ("XAU", "GOLD") else None)
            )
            if not quote:
                continue

            price = _number(quote.get("price"))
            if price is None or price <= 0:
                continue
            quote_time_ms = int(
                _number(
                    quote.get("event_ms")
                    or quote.get("time_ms")
                    or quote.get("received_ms"),
                    now,
                )
                or now
            )
            source = str(quote.get("source") or "live_price")
            trade_id = trade["paper_trade_id"]
            status = str(trade["status"])
            side = str(trade["side"]).upper()
            direction = 1.0 if side == "LONG" else -1.0
            policy = _policy_for_trade(trade)

            # Cập nhật live mark price
            conn.execute(
                """
                UPDATE paper_trades
                SET live_mark_price=?, live_mark_time_ms=?, live_mark_source=?
                WHERE paper_trade_id=? AND COALESCE(live_mark_time_ms, 0) <= ?
                """,
                (price, quote_time_ms, source, trade_id, quote_time_ms),
            )

            # 1. Xử lý khớp lệnh vào (ENTRY FILL) cho lệnh đang chờ
            if status in ("WAIT_ENTRY", "WAIT_CONFIRMATION"):
                entry_low = float(trade["entry_low"])
                entry_high = float(trade["entry_high"])
                planned_entry = float(trade["planned_entry"])
                stop_loss = float(trade["stop_loss"])

                touches_zone = entry_low <= price <= entry_high
                can_fill = False
                if side == "LONG":
                    can_fill = (touches_zone or price <= planned_entry) and price > stop_loss
                elif side == "SHORT":
                    can_fill = (touches_zone or price >= planned_entry) and price < stop_loss

                if can_fill:
                    touch_time = int(trade["entry_touch_time_ms"] or quote_time_ms)
                    fill_time = quote_time_ms
                    actual_entry = price

                    if trade["entry_touch_time_ms"] is None:
                        tracker._insert_event(
                            conn,
                            trade_id,
                            "ENTRY_TOUCHED",
                            touch_time,
                            price=planned_entry,
                            metadata={
                                "entry_low": entry_low,
                                "entry_high": entry_high,
                                "source": source,
                            },
                        )

                    tracker._insert_event(
                        conn,
                        trade_id,
                        "ENTRY_FILLED",
                        fill_time,
                        price=actual_entry,
                        metadata={
                            "confirmation_time_ms": fill_time,
                            "source": source,
                            "fill_type": "live_price",
                        },
                    )

                    conn.execute(
                        """
                        UPDATE paper_trades
                        SET status='OPEN', entry_touch_time_ms=?, confirmation_time_ms=?,
                            fill_time_ms=?, actual_entry_price=?, active_stop=?,
                            last_mark_price=?, last_evaluated_ms=?, updated_at_ms=?
                        WHERE paper_trade_id=?
                        """,
                        (
                            touch_time,
                            fill_time,
                            fill_time,
                            actual_entry,
                            stop_loss,
                            actual_entry,
                            fill_time,
                            now,
                            trade_id,
                        ),
                    )
                    filled_count += 1
                    transitions.append({
                        "paper_trade_id": trade_id,
                        "symbol": trade["symbol"],
                        "event_type": "ENTRY_FILLED",
                        "event_time_ms": fill_time,
                        "price": actual_entry,
                        "source": source,
                        "side": side,
                    })
                continue

            # 2. Xử lý Chốt Lời / Cắt Lỗ theo giá live cho vị thế đang mở
            if status in ("OPEN", "PARTIAL_OPEN") and trade["fill_time_ms"] is not None:
                entry = float(trade["actual_entry_price"] or trade["planned_entry"])
                stop_loss = float(trade["stop_loss"])
                active_stop = float(
                    trade["active_stop"] if trade["active_stop"] is not None else stop_loss
                )
                risk = abs(entry - stop_loss)
                if risk <= 0:
                    continue

                target_1 = float(trade["take_profit_1"])
                target_2 = (
                    float(trade["take_profit_2"])
                    if trade["take_profit_2"] is not None
                    else None
                )

                # Kiểm tra và tự động kích hoạt DCA nếu sóng ổn
                try:
                    from config import SCALP
                    from scalp_engine import evaluate_dca_eligibility
                    strat = str(trade["strategy_type"] or "WAVE").upper() if "strategy_type" in trade.keys() else "WAVE"
                    if getattr(SCALP, "dca_enabled", True) and strat == "SCALP":
                        dca_eval = evaluate_dca_eligibility(
                            dict(trade), price, max_dca_steps=int(getattr(SCALP, "dca_max_steps", 2))
                        )
                        if dca_eval.get("eligible"):
                            next_step = int(dca_eval["next_dca_step"])
                            new_avg = float(dca_eval["new_avg_entry"])
                            new_stop = float(dca_eval["new_stop_loss"])
                            vol_mult = float(dca_eval.get("volume_multiplier", 0.5))

                            conn.execute(
                                """
                                UPDATE paper_trades
                                SET dca_count=?, dca_last_time_ms=?, dca_last_price=?,
                                    dca_avg_entry_price=?, actual_entry_price=?, active_stop=?,
                                    dca_total_risk_multiplier=COALESCE(dca_total_risk_multiplier, 1.0) + ?,
                                    updated_at_ms=?
                                WHERE paper_trade_id=?
                                """,
                                (
                                    next_step,
                                    quote_time_ms,
                                    price,
                                    new_avg,
                                    new_avg,
                                    new_stop,
                                    vol_mult,
                                    now,
                                    trade_id,
                                ),
                            )
                            tracker._insert_event(
                                conn,
                                trade_id,
                                "DCA_SCALE_IN",
                                quote_time_ms,
                                price=price,
                                metadata={
                                    "dca_step": next_step,
                                    "reason": dca_eval.get("reason"),
                                    "new_avg_entry": new_avg,
                                    "new_stop": new_stop,
                                    "source": source,
                                },
                            )
                            transitions.append({
                                "paper_trade_id": trade_id,
                                "symbol": trade["symbol"],
                                "event_type": "DCA_SCALE_IN",
                                "event_time_ms": quote_time_ms,
                                "price": price,
                                "dca_step": next_step,
                                "new_avg_entry": new_avg,
                                "reason": dca_eval.get("reason"),
                            })
                            dca_count += 1
                            entry = new_avg
                            active_stop = new_stop
                            risk = abs(entry - active_stop)
                except Exception:
                    pass

                # Cập nhật MFE / MAE theo giá live
                cur_pnl_pct = (price - entry) / entry * 100.0 * direction
                cur_r = (price - entry) / risk * direction
                mfe_pct = max(float(trade["mfe_pct"] or 0.0), max(0.0, cur_pnl_pct))
                mae_pct = max(float(trade["mae_pct"] or 0.0), max(0.0, -cur_pnl_pct))
                mfe_r = max(float(trade["mfe_r"] or 0.0), max(0.0, cur_r))
                mae_r = max(float(trade["mae_r"] or 0.0), max(0.0, -cur_r))

                # Chi phí trượt giá & phí sàn ước tính (round-trip)
                cost_pct = (
                    2.0
                    * (float(LEARNING.fee_bps_per_side) + float(LEARNING.slippage_bps_per_side))
                    / 10000.0
                    * 100.0
                )
                cost_r = (cost_pct / (risk / entry * 100.0)) if risk > 0 else 0.0

                new_status: Optional[str] = None
                exit_price: Optional[float] = None
                partial_taken = (status == "PARTIAL_OPEN") or (trade["partial_time_ms"] is not None)

                # A. Kiểm tra Take Profit 2
                if target_2 is not None and (
                    (side == "LONG" and price >= target_2)
                    or (side == "SHORT" and price <= target_2)
                ):
                    new_status = "TP1"
                    exit_price = price

                # B. Kiểm tra Take Profit 1
                elif (side == "LONG" and price >= target_1) or (
                    side == "SHORT" and price <= target_1
                ):
                    if (
                        status == "OPEN"
                        and float(policy.partial_tp_fraction) > 0
                        and target_2 is not None
                    ):
                        # Chốt lời từng phần (Partial TP) và dời SL về hòa vốn
                        conn.execute(
                            """
                            UPDATE paper_trades
                            SET status='PARTIAL_OPEN', partial_time_ms=?, active_stop=?,
                                break_even_armed=1, mfe_pct=?, mae_pct=?, mfe_r=?, mae_r=?,
                                last_evaluated_ms=?, updated_at_ms=?
                            WHERE paper_trade_id=?
                            """,
                            (
                                quote_time_ms,
                                entry,
                                mfe_pct,
                                mae_pct,
                                mfe_r,
                                mae_r,
                                quote_time_ms,
                                now,
                                trade_id,
                            ),
                        )
                        tracker._insert_event(
                            conn,
                            trade_id,
                            "PARTIAL_TP",
                            quote_time_ms,
                            price=price,
                            r_multiple=float(policy.partial_tp_r),
                            metadata={"source": source, "fill_type": "live_price"},
                        )
                        transitions.append({
                            "paper_trade_id": trade_id,
                            "symbol": trade["symbol"],
                            "event_type": "PARTIAL_TP",
                            "event_time_ms": quote_time_ms,
                            "price": price,
                            "source": source,
                        })
                        continue
                    else:
                        new_status = "TP1"
                        exit_price = price

                # C. Kiểm tra Stop Loss / Break Even
                elif (side == "LONG" and price <= active_stop) or (
                    side == "SHORT" and price >= active_stop
                ):
                    is_be = bool(trade["break_even_armed"]) and (
                        abs(active_stop - entry) / entry < 0.002
                    )
                    if is_be:
                        new_status = "BREAKEVEN_AFTER_PARTIAL" if partial_taken else "BREAKEVEN"
                    else:
                        new_status = "SL_AFTER_PARTIAL" if partial_taken else "SL"
                    exit_price = price

                if new_status and exit_price is not None:
                    exit_time = quote_time_ms
                    cur_exit_r = (exit_price - entry) / risk * direction
                    if partial_taken:
                        p_frac = max(0.0, min(1.0, float(policy.partial_tp_fraction or 0.5)))
                        p_r = float(policy.partial_tp_r or 1.0)
                        gross_r = (p_frac * p_r) + ((1.0 - p_frac) * cur_exit_r)
                    else:
                        gross_r = cur_exit_r
                    net_r = gross_r - cost_r

                    conn.execute(
                        """
                        UPDATE paper_trades
                        SET status=?, exit_time_ms=?, exit_price=?, gross_r=?, cost_r=?,
                            net_r=?, mfe_pct=?, mae_pct=?, mfe_r=?, mae_r=?,
                            last_mark_price=?, last_evaluated_ms=?, updated_at_ms=?
                        WHERE paper_trade_id=?
                        """,
                        (
                            new_status,
                            exit_time,
                            exit_price,
                            gross_r,
                            cost_r,
                            net_r,
                            mfe_pct,
                            mae_pct,
                            mfe_r,
                            mae_r,
                            exit_price,
                            exit_time,
                            now,
                            trade_id,
                        ),
                    )
                    tracker._insert_event(
                        conn,
                        trade_id,
                        new_status,
                        exit_time,
                        price=exit_price,
                        r_multiple=net_r,
                        metadata={
                            "gross_r": gross_r,
                            "cost_r": cost_r,
                            "source": source,
                            "exit_type": "live_price",
                        },
                    )
                    exited_count += 1
                    transitions.append({
                        "paper_trade_id": trade_id,
                        "symbol": trade["symbol"],
                        "event_type": new_status,
                        "event_time_ms": exit_time,
                        "price": exit_price,
                        "r_multiple": net_r,
                        "source": source,
                    })
                else:
                    # Chỉ cập nhật MFE/MAE
                    conn.execute(
                        """
                        UPDATE paper_trades
                        SET mfe_pct=?, mae_pct=?, mfe_r=?, mae_r=?, updated_at_ms=?
                        WHERE paper_trade_id=?
                        """,
                        (mfe_pct, mae_pct, mfe_r, mae_r, now, trade_id),
                    )

    # Đồng bộ portfolio nếu có lệnh fill hoặc exit
    portfolio_update = None
    if filled_count > 0 or exited_count > 0:
        portfolio_update = tracker.portfolio.sync()
        transitions = tracker.portfolio.enrich_events(transitions)

    return {
        "evaluated": len(trades),
        "filled": filled_count,
        "exited": exited_count,
        "dca_count": dca_count,
        "dca_scale_ins": dca_count,
        "transitions": transitions,
        "portfolio": portfolio_update,
    }
