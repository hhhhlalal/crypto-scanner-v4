"""Intrabar monitoring and post-confirmation execution audits for PaperTradeTracker.

This module isolates:
  - pending_fill_execution_audits & record_fill_execution_audits (execution quality proxy)
  - intrabar_watchlist, record_intrabar_extremes, reconcile_intrabar_alerts, intrabar_alerts
"""

from __future__ import annotations

import json
from collections import Counter
from typing import Any, Dict, List, Optional, Sequence

from config.execution import EXECUTION
from learning.execution.book_fill import walk_book
from learning.execution.quotes import executable_quote
from learning.execution.simulator import simulate_order_size
from learning.tracking.helpers import (
    OPEN_LIKE_STATUSES,
    TP_STATUSES,
    SL_STATUSES,
    BREAKEVEN_STATUSES,
    _now_ms,
    _number,
    _iso_ms,
    _canonical_symbol,
    _json_dict,
)


def intrabar_key(symbol: Any, timeframe: Any) -> tuple[str, str]:
    return str(symbol or "").strip().upper(), str(timeframe or "").lower()


def wave_quote_observation(request: Dict[str, Any], liquidity: Any, now_ms: int) -> Dict[str, Any]:
    """Diagnose one post-confirmation book, never replace a candle fill or its PnL.

    The public book may carry the local analysis timestamp if no exchange time
    was supplied. This is a snapshot, not proof of the first tradable quote.
    """
    stamp = _number(getattr(liquidity, "observed_at_ms", None))
    result = dict(version="wave-quote-v1", audit_only=True, checked_at_ms=now_ms,
                  observed_at_ms=stamp, clock_source="book_or_local_analysis")
    side = request.get("side")
    entry = _number(request.get("actual_entry_price"))
    low, high = _number(request.get("entry_low")), _number(request.get("entry_high"))
    if (side not in ("LONG", "SHORT") or not entry or entry <= 0 or low is None
            or high is None or not 0 < low <= high):
        return dict(result, status="invalid_plan")
    clocks = [_number(request.get(k)) for k in ("signal_decided_at_ms", "confirmation_time_ms", "fill_time_ms")]
    if not stamp or any(not t or t <= 0 for t in clocks):
        return dict(result, status="missing_clock")
    decision, confirmation, fill = clocks
    if decision > confirmation or confirmation > fill or stamp < fill or stamp > now_ms:
        return dict(result, status="invalid_clock_order")
    result.update(delay_after_confirmation_ms=stamp-confirmation, book_age_ms=now_ms-stamp)
    quote = executable_quote(dict(bid=getattr(liquidity, "best_bid", None),
                                  ask=getattr(liquidity, "best_ask", None), event_ms=stamp), now_ms)
    if quote is None or quote["bid"] >= quote["ask"]:
        return dict(result, status="stale_or_invalid_quote")
    direction = 1 if side == "LONG" else -1
    price = quote["ask"] if direction == 1 else quote["bid"]
    result.update(touch_price=price, spread_bps=quote["spread_bps"],
                  adverse_move_bps=direction*(price-entry)/entry*10_000)
    if not low <= price <= high:
        return dict(result, status="outside_zone")
    size = _number(request.get("allocated_quantity"))
    if not size or size <= 0:
        return dict(result, status="no_allocated_size")
    rules = _json_dict(request.get("exchange_rules_json"))
    if _number(rules.get("contract_size")) != 1.0:
        return dict(result, status="unverified_depth_units")
    ladder = getattr(liquidity, "depth_ladder", None)
    levels = ladder.get("ask_levels" if side == "LONG" else "bid_levels") if isinstance(ladder, dict) else None
    if not isinstance(levels, (list, tuple)) or not levels:
        return dict(result, status="missing_depth")
    # Only volume displayed inside the entry zone and the slippage cap counts.
    edge = high if side == "LONG" else low
    cap = min(EXECUTION.book_walk_max_slippage_bps, abs(edge-price)/price*10_000)
    walk = walk_book(levels, side, quantity=size, max_slippage_bps=cap)
    if walk.touch_price != price:
        return dict(result, status="inconsistent_depth")
    return dict(result, status="full_visible" if walk.status == "FULL" else "insufficient_depth",
                visible_fraction=walk.fill_ratio, average_price=walk.average_price,
                worst_price=walk.worst_price, levels_used=walk.levels_used)


def pending_fill_execution_audits(
    tracker: Any, *, limit: Optional[int] = None, now_ms: Optional[int] = None
) -> List[Dict[str, Any]]:
    """Lấy vị thế vừa fill nhưng chưa có snapshot depth hậu xác nhận."""
    if not bool(getattr(tracker.config, "fill_execution_audit_enabled", True)):
        return []
    current_ms = int(now_ms if now_ms is not None else _now_ms())
    cap = max(1, int(limit if limit is not None else getattr(tracker.config, "fill_execution_audit_max_symbols", 30)))
    max_age_ms = max(60_000, int(getattr(tracker.config, "fill_execution_audit_max_age_seconds", 21_600)) * 1000)
    max_attempts = max(1, int(getattr(tracker.config, "fill_execution_audit_max_attempts", 3)))
    auditable_statuses = tuple(sorted(OPEN_LIKE_STATUSES))
    placeholders = ",".join("?" for _ in auditable_statuses)
    with tracker.store._connect() as conn:
        conn.execute(
            f"""
            UPDATE paper_trades
            SET fill_audit_status='MISSED_TERMINAL',
                fill_audit_last_attempt_ms=?, updated_at_ms=?
            WHERE fill_time_ms IS NOT NULL AND fill_audit_status IS NULL
              AND status NOT IN ({placeholders})
            """,
            (current_ms, current_ms, *auditable_statuses),
        )
        conn.execute(
            f"""
            UPDATE paper_trades
            SET fill_audit_status='MISSED_MAX_AGE',
                fill_audit_last_attempt_ms=?, updated_at_ms=?
            WHERE fill_time_ms IS NOT NULL AND fill_audit_status IS NULL
              AND status IN ({placeholders}) AND fill_time_ms<?
            """,
            (current_ms, current_ms, *auditable_statuses, current_ms - max_age_ms),
        )
        rows = conn.execute(
            f"""
            SELECT t.paper_trade_id, t.exchange, t.symbol, t.side,
                   t.fill_time_ms, t.actual_entry_price, t.strategy_type,
                   t.signal_decided_at_ms, t.confirmation_time_ms, t.entry_low, t.entry_high,
                   t.exchange_rules_json, t.fill_audit_attempts,
                   p.requested_notional_usdt,
                   p.notional_usdt AS allocated_notional_usdt,
                   p.quantity AS allocated_quantity,
                   p.allocation_status
            FROM paper_trades AS t
            LEFT JOIN paper_portfolio_positions AS p
              ON p.paper_trade_id=t.paper_trade_id
             AND p.account_id=?
            WHERE t.fill_time_ms IS NOT NULL
              AND t.fill_audit_status IS NULL
              AND t.status IN ({placeholders})
              AND COALESCE(t.fill_audit_attempts, 0)<?
            ORDER BY t.fill_time_ms, t.paper_trade_id
            LIMIT ?
            """,
            (tracker.portfolio.account_id, *auditable_statuses, max_attempts, cap),
        ).fetchall()
    return [dict(row) for row in rows]


def record_fill_execution_audits(
    tracker: Any,
    requests: Sequence[Dict[str, Any]],
    liquidity_by_symbol: Any,
    *,
    observed_at_ms: Optional[int] = None,
) -> Dict[str, Any]:
    """Lưu execution proxy hậu xác nhận; không gọi ``portfolio.sync``."""
    fallback_observed_ms = int(observed_at_ms if observed_at_ms is not None else _now_ms())
    lookup: Dict[str, Any] = {}
    for symbol, liquidity in dict(liquidity_by_symbol or {}).items():
        lookup[str(symbol).strip().upper()] = liquidity
        lookup[_canonical_symbol(symbol)] = liquidity

    counters = Counter()
    audited: List[Dict[str, Any]] = []
    participation = float(getattr(tracker.portfolio.config, "max_depth_participation_pct", 1.0))
    for request in requests:
        trade_id = str(request.get("paper_trade_id") or "")
        symbol = str(request.get("symbol") or "").strip().upper()
        liquidity = lookup.get(symbol) or lookup.get(_canonical_symbol(symbol))
        attempt_ms = fallback_observed_ms
        if not trade_id:
            counters["invalid"] += 1
            continue
        if liquidity is None:
            with tracker.store._connect() as conn:
                conn.execute(
                    """
                    UPDATE paper_trades
                    SET fill_audit_attempts=COALESCE(fill_audit_attempts, 0)+1,
                        fill_audit_last_attempt_ms=?, updated_at_ms=?
                    WHERE paper_trade_id=? AND fill_audit_status IS NULL
                    """,
                    (attempt_ms, attempt_ms, trade_id),
                )
            counters["missing_book"] += 1
            continue

        observed_ms = int(_number(getattr(liquidity, "observed_at_ms", None), attempt_ms) or attempt_ms)
        fill_ms = int(_number(request.get("fill_time_ms"), observed_ms) or observed_ms)
        side = str(request.get("side") or "").upper()
        requested_notional = _number(request.get("requested_notional_usdt"))
        if requested_notional is None or requested_notional <= 0:
            requested_notional = _number(request.get("allocated_notional_usdt"))
        execution: Dict[str, Any]
        if requested_notional is not None and requested_notional > 0:
            visible_depth = (
                getattr(liquidity, "ask_notional", None)
                if side == "LONG"
                else getattr(liquidity, "bid_notional", None)
            )
            decision = simulate_order_size(
                requested_notional_usdt=requested_notional,
                reference_price=float(request.get("actual_entry_price") or 0.0),
                rules=_json_dict(request.get("exchange_rules_json")),
                visible_depth_notional_usdt=visible_depth,
                max_depth_participation_pct=participation,
            )
            execution = decision.to_dict()
        else:
            execution = {
                "status": "OBSERVED_NO_ALLOCATION",
                "reason": "paper_position_not_funded",
                "requested_notional_usdt": 0.0,
            }
        if request.get("strategy_type") == "WAVE":
            execution["wave_quote"] = wave_quote_observation(request, liquidity, attempt_ms)
        latency_ms = max(0, observed_ms - fill_ms)
        metadata = {
            "audit_role": "post_confirmation_execution_proxy",
            "audit_only": True,
            "portfolio_rewritten": False,
            "latency_ms": latency_ms,
            "spread_bps": _number(getattr(liquidity, "spread_bps", None)),
            "execution": execution,
        }
        with tracker.store._connect() as conn:
            cursor = conn.execute(
                """
                UPDATE paper_trades SET
                    fill_audit_status='POST_CONFIRMATION_OBSERVED',
                    fill_audit_observed_at_ms=?, fill_audit_latency_ms=?,
                    fill_audit_best_bid=?, fill_audit_best_ask=?,
                    fill_audit_spread_bps=?,
                    fill_audit_bid_depth_notional=?,
                    fill_audit_ask_depth_notional=?, fill_audit_imbalance=?,
                    fill_audit_execution_json=?,
                    fill_audit_attempts=COALESCE(fill_audit_attempts, 0)+1,
                    fill_audit_last_attempt_ms=?, updated_at_ms=?
                WHERE paper_trade_id=? AND fill_audit_status IS NULL
                """,
                (
                    observed_ms,
                    latency_ms,
                    _number(getattr(liquidity, "best_bid", None)),
                    _number(getattr(liquidity, "best_ask", None)),
                    _number(getattr(liquidity, "spread_bps", None)),
                    _number(getattr(liquidity, "bid_notional", None)),
                    _number(getattr(liquidity, "ask_notional", None)),
                    _number(getattr(liquidity, "imbalance", None)),
                    json.dumps(execution, sort_keys=True, separators=(",", ":")),
                    attempt_ms,
                    attempt_ms,
                    trade_id,
                ),
            )
            if cursor.rowcount:
                tracker._insert_event(
                    conn,
                    trade_id,
                    "FILL_EXECUTION_AUDITED",
                    observed_ms,
                    price=request.get("actual_entry_price"),
                    metadata=metadata,
                )
                counters["audited"] += 1
                audited.append({
                    "paper_trade_id": trade_id,
                    "symbol": symbol,
                    "side": side,
                    "status": "POST_CONFIRMATION_OBSERVED",
                    "latency_ms": latency_ms,
                    "execution": execution,
                })
            else:
                counters["duplicate"] += 1
    return {
        "requested": len(requests),
        "audited": int(counters["audited"]),
        "missing_book": int(counters["missing_book"]),
        "duplicate": int(counters["duplicate"]),
        "invalid": int(counters["invalid"]),
        "audit_only": True,
        "portfolio_rewritten": False,
        "items": audited,
    }


def intrabar_watchlist(tracker: Any, limit: Optional[int] = None) -> List[Dict[str, Any]]:
    """Danh sách duy nhất các symbol/timeframe đã fill cần poll nhẹ."""
    cap = max(1, int(limit if limit is not None else getattr(tracker.config, "intrabar_alert_max_symbols", 100)))
    placeholders = ",".join("?" for _ in OPEN_LIKE_STATUSES)
    with tracker.store._connect() as conn:
        rows = conn.execute(
            f"""
            SELECT exchange, symbol, timeframe, MIN(fill_time_ms) AS first_fill_ms
            FROM paper_trades
            WHERE status IN ({placeholders}) AND fill_time_ms IS NOT NULL
            GROUP BY exchange, symbol, timeframe
            ORDER BY first_fill_ms, symbol
            LIMIT ?
            """,
            (*sorted(OPEN_LIKE_STATUSES), cap),
        ).fetchall()
    return [dict(row) for row in rows]


def record_intrabar_extremes(
    tracker: Any, candles: Any, *, observed_at_ms: Optional[int] = None
) -> Dict[str, Any]:
    """Ghi cảnh báo TP/SL sớm mà tuyệt đối không đổi lifecycle."""
    if not bool(getattr(tracker.config, "intrabar_alert_enabled", True)):
        return {"enabled": False, "watched": 0, "alerts": []}
    observed_ms = int(observed_at_ms if observed_at_ms is not None else _now_ms())
    normalized: Dict[tuple[str, str], Dict[str, Any]] = {}
    for key, candle in dict(candles or {}).items():
        if isinstance(key, tuple) and len(key) == 2:
            symbol, timeframe = key
        else:
            symbol = candle.get("symbol", key)
            timeframe = candle.get("timeframe", tracker.config.timeframe)
        payload = dict(candle or {})
        normalized[intrabar_key(symbol, timeframe)] = payload
        normalized[intrabar_key(_canonical_symbol(symbol), timeframe)] = payload

    placeholders = ",".join("?" for _ in OPEN_LIKE_STATUSES)
    alerts: List[Dict[str, Any]] = []
    watched = 0
    marks_updated = 0
    with tracker.store._connect() as conn:
        trades = conn.execute(
            f"""
            SELECT * FROM paper_trades
            WHERE status IN ({placeholders}) AND fill_time_ms IS NOT NULL
            ORDER BY fill_time_ms, paper_trade_id
            """,
            tuple(sorted(OPEN_LIKE_STATUSES)),
        ).fetchall()
        for trade in trades:
            exact_key = intrabar_key(trade["symbol"], trade["timeframe"])
            canonical_key = intrabar_key(_canonical_symbol(trade["symbol"]), trade["timeframe"])
            candle = normalized.get(exact_key) or normalized.get(canonical_key)
            if not candle:
                continue
            candle_open_ms = int(_number(candle.get("open_time_ms"), -1) or -1)
            high = _number(candle.get("high"))
            low = _number(candle.get("low"))
            mark = _number(candle.get("close"))
            candle_observed_ms = int(_number(candle.get("observed_at_ms"), observed_ms) or observed_ms)
            if (candle_open_ms < 0 or candle_open_ms < int(trade["fill_time_ms"])
                    or high is None or low is None or high < low):
                continue
            watched += 1
            if mark is not None and mark > 0:
                conn.execute(
                    """
                    UPDATE paper_trades
                    SET live_mark_price=?, live_mark_time_ms=?,
                        live_mark_source='intrabar_kline'
                    WHERE paper_trade_id=? AND COALESCE(live_mark_time_ms,0)<=?
                    """,
                    (mark, candle_observed_ms, trade["paper_trade_id"], candle_observed_ms),
                )
                marks_updated += 1

            target = float(trade["take_profit_1"])
            stop = float(_number(trade["active_stop"], float(trade["stop_loss"])))
            if trade["side"] == "LONG":
                target_touched, stop_touched = high >= target, low <= stop
            else:
                target_touched, stop_touched = low <= target, high >= stop
            if not target_touched and not stop_touched:
                continue
            alert_type = (
                "BOTH_TOUCH" if target_touched and stop_touched
                else "TP1_TOUCH" if target_touched
                else "STOP_TOUCH"
            )
            metadata = {
                "provisional": True,
                "source": "current_intrabar_kline",
                "timeframe": str(trade["timeframe"]),
                "target": target,
                "active_stop": stop,
                "message": (
                    "Cả TP1 và stop cùng nằm trong biên nến; chưa biết thứ tự."
                    if alert_type == "BOTH_TOUCH"
                    else "Chờ nến đóng để xác nhận outcome chính thức."
                ),
            }
            before = conn.total_changes
            conn.execute(
                """
                INSERT OR IGNORE INTO paper_intrabar_alerts(
                    paper_trade_id, alert_type, candle_open_ms,
                    observed_at_ms, high, low, mark_price, state,
                    metadata_json, created_at_ms, updated_at_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'PROVISIONAL', ?, ?, ?)
                """,
                (
                    trade["paper_trade_id"], alert_type, candle_open_ms,
                    candle_observed_ms, high, low, mark,
                    json.dumps(metadata, sort_keys=True, separators=(",", ":")),
                    observed_ms, observed_ms,
                ),
            )
            if conn.total_changes == before:
                continue
            event_type = {
                "TP1_TOUCH": "INTRABAR_TP1_TOUCH",
                "STOP_TOUCH": "INTRABAR_STOP_TOUCH",
                "BOTH_TOUCH": "INTRABAR_BOTH_TOUCH",
            }[alert_type]
            alerts.append({
                "paper_trade_id": str(trade["paper_trade_id"]),
                "symbol": str(trade["symbol"]),
                "side": str(trade["side"]),
                "status": str(trade["status"]),
                "event_type": event_type,
                "alert_type": alert_type,
                "event_time_ms": candle_observed_ms,
                "candle_open_ms": candle_open_ms,
                "price": mark,
                "high": high,
                "low": low,
                "take_profit_1": target,
                "active_stop": stop,
                "state": "PROVISIONAL",
                "provisional": True,
                "metadata": metadata,
            })
    return {"enabled": True, "watched": watched, "marks_updated": marks_updated,
            "alerts_created": len(alerts), "alerts": alerts}


def reconcile_intrabar_alerts(tracker: Any) -> Dict[str, int]:
    """Đóng nhãn cảnh báo tạm thời sau outcome nến đóng của tracker."""
    placeholders = ",".join("?" for _ in OPEN_LIKE_STATUSES)
    confirmed = 0
    invalidated = 0
    now_ms = _now_ms()
    with tracker.store._connect() as conn:
        rows = conn.execute(
            f"""
            SELECT a.alert_id, a.alert_type, t.status, t.exit_time_ms
            FROM paper_intrabar_alerts AS a
            JOIN paper_trades AS t ON t.paper_trade_id=a.paper_trade_id
            WHERE a.state='PROVISIONAL' AND t.status NOT IN ({placeholders})
            """,
            tuple(sorted(OPEN_LIKE_STATUSES)),
        ).fetchall()
        for row in rows:
            status = str(row["status"])
            alert_type = str(row["alert_type"])
            is_target = status in TP_STATUSES
            is_stop = status in (SL_STATUSES | BREAKEVEN_STATUSES)
            matches = (
                (alert_type == "TP1_TOUCH" and is_target)
                or (alert_type == "STOP_TOUCH" and is_stop)
                or (alert_type == "BOTH_TOUCH" and (is_target or is_stop))
            )
            state = "CONFIRMED" if matches else "INVALIDATED"
            conn.execute(
                """
                UPDATE paper_intrabar_alerts
                SET state=?, resolved_at_ms=?, resolution_event_type=?,
                    updated_at_ms=?
                WHERE alert_id=? AND state='PROVISIONAL'
                """,
                (state, int(row["exit_time_ms"] or now_ms), status, now_ms, int(row["alert_id"])),
            )
            if matches:
                confirmed += 1
            else:
                invalidated += 1
    return {"confirmed": confirmed, "invalidated": invalidated}


def intrabar_alerts(
    tracker: Any, *, limit: int = 20, paper_trade_id: Optional[str] = None
) -> List[Dict[str, Any]]:
    where = "WHERE a.paper_trade_id=?" if paper_trade_id else ""
    params: List[Any] = [paper_trade_id] if paper_trade_id else []
    params.append(max(1, min(200, int(limit))))
    with tracker.store._connect() as conn:
        rows = conn.execute(
            f"""
            SELECT a.*, t.symbol, t.side, t.status
            FROM paper_intrabar_alerts AS a
            JOIN paper_trades AS t ON t.paper_trade_id=a.paper_trade_id
            {where}
            ORDER BY a.observed_at_ms DESC, a.alert_id DESC LIMIT ?
            """,
            params,
        ).fetchall()
    output: List[Dict[str, Any]] = []
    for row in rows:
        record = dict(row)
        record["event_type"] = {
            "TP1_TOUCH": "INTRABAR_TP1_TOUCH",
            "STOP_TOUCH": "INTRABAR_STOP_TOUCH",
            "BOTH_TOUCH": "INTRABAR_BOTH_TOUCH",
        }.get(str(record.get("alert_type")), "INTRABAR_TOUCH")
        record["event_time_ms"] = record["observed_at_ms"]
        record["event_time_utc"] = _iso_ms(record["observed_at_ms"])
        record["price"] = record.get("mark_price")
        record["provisional"] = record.get("state") == "PROVISIONAL"
        try:
            record["metadata"] = json.loads(record.pop("metadata_json"))
        except (TypeError, json.JSONDecodeError):
            record["metadata"] = {}
        output.append(record)
    return output
