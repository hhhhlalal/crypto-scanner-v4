"""Reporting, board views, and trade querying for PaperTradeTracker.

This module isolates:
  - recent_events (lifecycle history)
  - active_board (live snapshot for UI / dashboard)
  - status & direction_summary (metrics aggregation)
  - list_trades & events (raw query endpoints)
"""

from __future__ import annotations

from learning.partial_exit import applied_fraction
from learning import reward_risk_shadow
from learning._portfolio_helpers import realized_partial_r

import json
from collections import Counter
from typing import Any, Dict, List, Optional, Sequence

from config import LIVE_PRICES
from live_prices import price_snapshot, contract_id
from learning._tracker_helpers import (
    DATA_REPAIR_STATUS,
    ACTIVE_STATUSES,
    WAITING_STATUSES,
    OPEN_STATUSES,
    OPEN_LIKE_STATUSES,
    NO_FILL_STATUSES,
    TP_STATUSES,
    SL_STATUSES,
    BREAKEVEN_STATUSES,
    TIME_EXIT_STATUSES,
    RESOLVED_EXIT_STATUSES,
    _now_ms,
    _number,
    _iso_ms,
    _canonical_symbol,
    _json_dict,
)


def recent_events(tracker: Any, limit: int = 10) -> List[Dict[str, Any]]:
    """Các mốc lifecycle gần nhất của mọi paper trade, mới nhất trước."""
    safe_limit = max(1, min(100, int(limit)))
    with tracker.store._connect() as conn:
        rows = conn.execute(
            """
            SELECT e.event_type, e.event_time_ms, e.price, e.r_multiple,
                   t.paper_trade_id, t.symbol, t.side, t.status,
                   t.entry_low, t.entry_high,
                   t.planned_entry, t.actual_entry_price,
                   t.stop_loss, t.take_profit_1
            FROM paper_trade_events AS e
            JOIN paper_trades AS t
              ON t.paper_trade_id=e.paper_trade_id
            ORDER BY e.event_time_ms DESC, e.event_id DESC
            LIMIT ?
            """,
            (safe_limit,),
        ).fetchall()
    lifecycle = [
        {**dict(row), "event_time_utc": _iso_ms(row["event_time_ms"])}
        for row in rows
    ]
    combined = [*lifecycle, *tracker.intrabar_alerts(limit=safe_limit)]
    combined.sort(key=lambda item: int(item.get("event_time_ms") or 0), reverse=True)
    return combined[:safe_limit]


def active_board(
    tracker: Any,
    *,
    universe: Optional[Dict[str, Any]] = None,
    waiting_limit: Optional[int] = None,
    position_limit: Optional[int] = None,
    now_ms: Optional[int] = None,
    lightweight: bool = False,
) -> Dict[str, Any]:
    """Snapshot thân thiện với UI cho setup chờ và vị thế đang mở."""
    if not bool(tracker.config.enabled):
        return {"enabled": False, "waiting": [], "long_positions": [], "short_positions": []}

    waiting_cap = max(1, int(waiting_limit if waiting_limit is not None else getattr(tracker.config, "board_waiting_limit", 15)))
    position_cap = max(1, int(position_limit if position_limit is not None else getattr(tracker.config, "board_position_limit", 20)))
    stale_seconds = max(30, int(getattr(tracker.config, "board_mark_stale_seconds", 900)))
    generated_ms = int(now_ms if now_ms is not None else _now_ms())
    current_marks = tracker._universe_mark_map(universe)
    quotes, feed_health = price_snapshot(tracker.store)
    placeholders = ",".join("?" for _ in ACTIVE_STATUSES)
    with tracker.store._connect() as conn:
        rows = conn.execute(
            f"""
            SELECT t.*, p.filled_contracts AS rr_contracts, p.execution_json AS rr_execution
            FROM paper_trades AS t
            LEFT JOIN paper_portfolio_positions AS p
              ON p.paper_trade_id=t.paper_trade_id AND p.account_id=?
            WHERE t.status IN ({placeholders})
            ORDER BY t.signal_time_ms DESC, t.paper_trade_id
            """,
            (tracker.portfolio.account_id, *sorted(ACTIVE_STATUSES)),
        ).fetchall()
        latest_alert_rows = conn.execute(
            f"""
            SELECT a.*
            FROM paper_trades AS t JOIN paper_intrabar_alerts AS a
            ON a.alert_id=(SELECT MAX(alert_id) FROM paper_intrabar_alerts
                          WHERE paper_trade_id=t.paper_trade_id)
            WHERE t.status IN ({placeholders})
            """,
            tuple(sorted(ACTIVE_STATUSES)),
        ).fetchall()

    latest_alert_by_trade: Dict[str, Dict[str, Any]] = {}
    for alert_row in latest_alert_rows:
        alert = dict(alert_row)
        alert["event_type"] = {
            "TP1_TOUCH": "INTRABAR_TP1_TOUCH",
            "STOP_TOUCH": "INTRABAR_STOP_TOUCH",
            "BOTH_TOUCH": "INTRABAR_BOTH_TOUCH",
        }.get(str(alert.get("alert_type")), "INTRABAR_TOUCH")
        alert["event_time_ms"] = alert["observed_at_ms"]
        alert["event_time_utc"] = _iso_ms(alert["observed_at_ms"])
        alert["provisional"] = alert.get("state") == "PROVISIONAL"
        try:
            alert["metadata"] = json.loads(alert.pop("metadata_json"))
        except (TypeError, json.JSONDecodeError):
            alert["metadata"] = {}
        latest_alert_by_trade[str(alert["paper_trade_id"])] = alert

    waiting: List[Dict[str, Any]] = []
    positions: List[Dict[str, Any]] = []
    rr_costs = reward_risk_shadow.assumptions(tracker.cost_model)
    for row in rows:
        exact = str(row["symbol"]).strip().upper()
        live = current_marks.get(exact) or current_marks.get(_canonical_symbol(exact))
        persisted_live = _number(row["live_mark_price"])
        if (persisted_live is not None and persisted_live > 0 and
                (live is None or int(row["live_mark_time_ms"] or 0) > int(live.get("time_ms") or 0))):
            live = {"price": persisted_live, "time_ms": row["live_mark_time_ms"],
                    "source": row["live_mark_source"] or "ticker_last"}
        closed_mark = _number(row["last_mark_price"])
        quote = quotes.get((row['exchange'], contract_id(row['exchange'], exact)))
        if quote and (live is None or quote['event_ms'] >= int(live.get('time_ms') or 0)
                      or generated_ms - quote['event_ms'] <= LIVE_PRICES.stale_seconds * 1000):
            live = {'price': quote['price'], 'time_ms': quote['event_ms'], 'source': quote['source']}
        if live is None and closed_mark is not None and closed_mark > 0:
            live = {"price": closed_mark, "time_ms": row["last_evaluated_ms"], "source": "last_closed_candle"}
        signal_price = _number(row["current_price_at_signal"])
        if live is None and signal_price is not None and signal_price > 0:
            live = {"price": signal_price, "time_ms": row["signal_time_ms"], "source": "signal_price"}
        if live is None:
            live = {"price": float(row["planned_entry"]), "time_ms": row["signal_time_ms"], "source": "planned_entry"}

        mark = float(live["price"])
        mark_time_ms = _number(live.get("time_ms"))
        age_seconds = (
            max(0.0, (generated_ms - int(mark_time_ms)) / 1000.0) if mark_time_ms is not None else None
        )
        common = {
            "paper_trade_id": str(row["paper_trade_id"]),
            "exchange": str(row["exchange"]),
            "symbol": exact,
            "side": str(row["side"]),
            "status": str(row["status"]),
            "timeframe": str(row["timeframe"]),
            "signal_time_ms": int(row["signal_time_ms"]),
            "signal_time_utc": _iso_ms(row["signal_time_ms"]),
            "mark_price": mark,
            "mark_time_ms": int(mark_time_ms) if mark_time_ms is not None else None,
            "mark_time_utc": _iso_ms(mark_time_ms),
            "mark_source": str(live.get("source") or "unknown"),
            "mark_age_seconds": round(age_seconds, 1) if age_seconds is not None else None,
            "mark_stale": bool(age_seconds is None or age_seconds > (
                LIVE_PRICES.stale_seconds if quote else stale_seconds)),
            "mark_live": bool(quote and live.get('source') in ('mark_ws', 'mark_rest')
                              and age_seconds is not None and age_seconds <= LIVE_PRICES.stale_seconds),
            "mark_stale_after_seconds": LIVE_PRICES.stale_seconds if quote else stale_seconds,
            "setup_grade": row["setup_grade"],
            "setup_score": _number(row["setup_score"]),
            "reward_risk_shadow": reward_risk_shadow.board_view(
                dict(zip(row.keys(), row)),
                {"filled_contracts": row["rr_contracts"], "execution_json": row["rr_execution"]},
                rr_costs,
            ),
            "funding_rate": _number(row["funding_rate"]),
            "economic_target_version": row["economic_target_version"],
            "economic_model_run_id": row["economic_model_run_id"],
            "economic_fill_probability": _number(row["economic_fill_probability"]),
            "economic_profit_probability": _number(row["economic_profit_probability"]),
            "economic_expected_net_r": _number(row["economic_expected_net_r"]),
            "economic_prediction_mode": row["economic_prediction_mode"],
            "fill_audit_status": row["fill_audit_status"],
            "fill_audit_observed_at_ms": row["fill_audit_observed_at_ms"],
            "fill_audit_latency_ms": row["fill_audit_latency_ms"],
            "fill_audit_spread_bps": _number(row["fill_audit_spread_bps"]),
            "fill_audit_execution": _json_dict(row["fill_audit_execution_json"]),
            "data_integrity_status": (DATA_REPAIR_STATUS if row["status"] == DATA_REPAIR_STATUS else "OK"),
            "data_gap_expected_ms": row["data_gap_expected_ms"],
            "data_gap_repair_attempts": int(row["data_gap_repair_attempts"] or 0),
        }

        repair_pending = row["status"] == DATA_REPAIR_STATUS
        if row["status"] in WAITING_STATUSES or (repair_pending and row["fill_time_ms"] is None):
            entry_low = float(row["entry_low"])
            entry_high = float(row["entry_high"])
            if entry_low <= mark <= entry_high:
                distance_pct = 0.0
                zone_position = "IN_ZONE"
            elif mark < entry_low:
                distance_pct = (entry_low - mark) / mark * 100.0
                zone_position = "BELOW_ZONE"
            else:
                distance_pct = (mark - entry_high) / mark * 100.0
                zone_position = "ABOVE_ZONE"
            mark_stale = bool(common["mark_stale"])
            persisted_status = str(row["status"])
            if repair_pending:
                entry_stage = DATA_REPAIR_STATUS
                entry_stage_label = "THIẾU NẾN · CHỜ BÙ DỮ LIỆU"
                entry_stage_detail = "Tracker giữ nguyên setup và sẽ tự chạy lại sau khi nến thiếu được backfill."
            elif persisted_status == "WAIT_CONFIRMATION":
                entry_stage = "WAIT_CONFIRMATION"
                entry_stage_label = "ĐÃ CHẠM · CHỜ XÁC NHẬN"
                entry_stage_detail = "Nến đóng đã chạm vùng; chưa khớp, đang chờ nến xác nhận."
            elif zone_position == "IN_ZONE" and mark_stale:
                entry_stage = "STALE_MARK_IN_ZONE"
                entry_stage_label = "GIÁ CŨ TRONG VÙNG"
                entry_stage_detail = "Giá quan sát đã cũ; cần scanner cập nhật, chưa thể xác nhận khớp."
            elif zone_position == "IN_ZONE":
                entry_stage = "LIVE_TOUCH_PENDING_CLOSE"
                entry_stage_label = "LIVE CHẠM · CHỜ NẾN ĐÓNG"
                entry_stage_detail = "Giá live đang trong vùng; chưa khớp cho tới khi nến đóng xác nhận."
            else:
                entry_stage = "WAIT_ENTRY"
                entry_stage_label = "CHỜ ENTRY"
                entry_stage_detail = "Giá chưa vào vùng entry; chưa có fill paper."
            wait_bars = int(row["wait_bars"] or 0)
            waiting.append({
                **common,
                "entry_low": entry_low, "entry_high": entry_high,
                "planned_entry": float(row["planned_entry"]),
                "stop_loss": float(row["stop_loss"]),
                "take_profit_1": float(row["take_profit_1"]),
                "take_profit_2": _number(row["take_profit_2"]),
                "wait_bars": wait_bars,
                "entry_bars_remaining": max(0, int(row["entry_expiry_bars"]) - wait_bars),
                "entry_distance_pct": round(distance_pct, 4),
                "entry_zone_position": zone_position,
                "entry_stage": entry_stage, "entry_stage_label": entry_stage_label,
                "entry_stage_detail": entry_stage_detail,
                "live_in_entry_zone": zone_position == "IN_ZONE",
                "entry_touch_confirmed": persisted_status == "WAIT_CONFIRMATION",
                "entry_fill_confirmed": False,
            })
            continue

        if row["status"] not in OPEN_STATUSES and not (repair_pending and row["fill_time_ms"] is not None):
            continue
        entry = _number(row["actual_entry_price"])
        if entry is None or entry <= 0:
            continue
        direction = 1.0 if row["side"] == "LONG" else -1.0
        risk = abs(entry - float(row["stop_loss"]))
        pnl_pct = direction * (mark - entry) / entry * 100.0
        current_r = direction * (mark - entry) / risk if risk > 0 else None
        gross_r_live = current_r
        if current_r is not None and row["status"] == "PARTIAL_OPEN":
            partial_fraction = applied_fraction(row)
            gross_r_live = realized_partial_r({**dict(row), "entry_price": entry}) * partial_fraction + current_r * (1.0 - partial_fraction)
        cost_r = _number(row["cost_r"])
        net_r_estimate = gross_r_live - cost_r if gross_r_live is not None and cost_r is not None else None
        active_stop = _number(row["active_stop"], float(row["stop_loss"]))
        target = float(row["take_profit_1"])
        funding_rate = _number(row["funding_rate"])
        positions.append({
            **common,
            "latest_intrabar_alert": latest_alert_by_trade.get(str(row["paper_trade_id"])),
            "entry_price": entry,
            "stop_loss": float(row["stop_loss"]),
            "active_stop": active_stop,
            "take_profit_1": target,
            "take_profit_2": _number(row["take_profit_2"]),
            "holding_bars": int(row["holding_bars"] or 0),
            "pnl_pct": round(pnl_pct, 4),
            "gross_r_live": round(gross_r_live, 4) if gross_r_live is not None else None,
            "cost_r_through_last_close": round(cost_r, 4) if cost_r is not None else None,
            "net_r_estimate": round(net_r_estimate, 4) if net_r_estimate is not None else None,
            "distance_to_tp1_pct": round(direction * (target - mark) / mark * 100.0, 4),
            "distance_to_stop_pct": round(direction * (mark - active_stop) / mark * 100.0, 4),
            "funding_cashflow_next_pct": (round(-direction * funding_rate * 100.0, 6) if funding_rate is not None else None),
            "mfe_r": _number(row["mfe_r"]),
            "mae_r": _number(row["mae_r"]),
        })

    waiting.sort(key=lambda item: (
        {"WAIT_CONFIRMATION": 0, "LIVE_TOUCH_PENDING_CLOSE": 1, "STALE_MARK_IN_ZONE": 2, "WAIT_ENTRY": 3}.get(str(item.get("entry_stage")), 4),
        item["entry_distance_pct"], -item["signal_time_ms"],
    ))
    positions.sort(key=lambda item: (item["distance_to_stop_pct"], item["pnl_pct"], -item["signal_time_ms"]))
    longs = [item for item in positions if item["side"] == "LONG"]
    shorts = [item for item in positions if item["side"] == "SHORT"]
    pnl_values = [float(item["pnl_pct"]) for item in positions]
    net_values = [float(item["net_r_estimate"]) for item in positions if item["net_r_estimate"] is not None]
    recent_limit = max(1, int(getattr(tracker.config, "board_recent_events_limit", 10)))
    recents = [] if lightweight else recent_events(tracker, recent_limit)
    for event in recents:
        event["event_age_seconds"] = round(max(0.0, (generated_ms - int(event["event_time_ms"])) / 1000.0), 1)
    board = {
        "enabled": True,
        "generated_at_ms": generated_ms,
        "price_feed": feed_health,
        "generated_at_utc": _iso_ms(generated_ms),
        "waiting_total": len(waiting),
        "waiting_confirmation_total": sum(item["entry_stage"] == "WAIT_CONFIRMATION" for item in waiting),
        "waiting_live_touch_total": sum(item["entry_stage"] == "LIVE_TOUCH_PENDING_CLOSE" for item in waiting),
        "waiting_stale_in_zone_total": sum(item["entry_stage"] == "STALE_MARK_IN_ZONE" for item in waiting),
        "data_repair_waiting_total": sum(item["data_integrity_status"] == DATA_REPAIR_STATUS for item in waiting),
        "data_repair_open_total": sum(item["data_integrity_status"] == DATA_REPAIR_STATUS for item in positions),
        "long_open_total": len(longs), "short_open_total": len(shorts),
        "profitable_open": sum(value > 0 for value in pnl_values),
        "losing_open": sum(value < 0 for value in pnl_values),
        "flat_open": sum(value == 0 for value in pnl_values),
        "average_pnl_pct": round(sum(pnl_values) / len(pnl_values), 4) if pnl_values else None,
        "average_net_r_estimate": round(sum(net_values) / len(net_values), 4) if net_values else None,
        "recent_events": recents,
        "waiting": waiting[:waiting_cap],
        "long_positions": longs[:position_cap],
        "short_positions": shorts[:position_cap],
        "waiting_omitted": max(0, len(waiting) - waiting_cap),
        "long_open_omitted": max(0, len(longs) - position_cap),
        "short_open_omitted": max(0, len(shorts) - position_cap),
    }
    return tracker.portfolio.enrich_board(board, display_quotes=quotes)


def direction_summary(rows: Sequence[Any], side: str) -> Dict[str, Any]:
    selected = [row for row in rows if row["side"] == side]
    filled = [row for row in selected if row["fill_time_ms"] is not None]
    resolved_entries = [row for row in selected if row["fill_time_ms"] is not None or row["status"] in NO_FILL_STATUSES]
    tp = sum(row["status"] in TP_STATUSES for row in selected)
    sl = sum(row["status"] in SL_STATUSES for row in selected)
    closed_filled = [row for row in filled if row["status"] in RESOLVED_EXIT_STATUSES]
    return {
        "total": len(selected), "active": sum(row["status"] in ACTIVE_STATUSES for row in selected),
        "filled": len(filled), "no_fill": sum(row["status"] in NO_FILL_STATUSES for row in selected),
        "tp": int(tp), "sl": int(sl),
        "fill_rate_pct": round(100.0 * len(filled) / len(resolved_entries), 2) if resolved_entries else 0.0,
        "tp_rate_after_fill_pct": round(100.0 * tp / len(closed_filled), 2) if closed_filled else 0.0,
    }


def status(tracker: Any) -> Dict[str, Any]:
    with tracker.store._connect() as conn:
        rows = conn.execute(
            """
            SELECT side, status, policy_version, strategy_version,
                   fill_time_ms, net_r, wait_bars, holding_bars
            FROM paper_trades ORDER BY signal_time_ms
            """
        ).fetchall()
        event_count = int(conn.execute("SELECT COUNT(*) AS n FROM paper_trade_events").fetchone()["n"])
        intrabar_states = {
            str(row["state"]): int(row["n"])
            for row in conn.execute("SELECT state, COUNT(*) AS n FROM paper_intrabar_alerts GROUP BY state").fetchall()
        }
        fill_audit_states = {
            str(row["fill_audit_status"] or "PENDING"): int(row["n"])
            for row in conn.execute(
                "SELECT fill_audit_status, COUNT(*) AS n FROM paper_trades WHERE fill_time_ms IS NOT NULL GROUP BY fill_audit_status"
            ).fetchall()
        }
        economic_prediction_count = int(conn.execute(
            """
            SELECT COUNT(*) AS n FROM paper_trades
            WHERE economic_prediction_mode='shadow'
              AND economic_fill_probability IS NOT NULL
              AND economic_profit_probability IS NOT NULL
            """
        ).fetchone()["n"])

    statuses = Counter(str(row["status"]) for row in rows)
    filled = [row for row in rows if row["fill_time_ms"] is not None]
    no_fill = [row for row in rows if row["status"] in NO_FILL_STATUSES]
    resolved_entries = filled + no_fill
    tp_count = sum(row["status"] in TP_STATUSES for row in rows)
    sl_count = sum(row["status"] in SL_STATUSES for row in rows)
    closed_filled = [row for row in filled if row["status"] in RESOLVED_EXIT_STATUSES]
    net_values = [float(row["net_r"]) for row in closed_filled if row["net_r"] is not None]
    positive_r = sum(value for value in net_values if value > 0)
    negative_r = -sum(value for value in net_values if value < 0)
    return {
        "enabled": bool(tracker.config.enabled),
        "timeframe": tracker.config.timeframe,
        "horizon_bars": int(tracker.config.horizon_bars),
        "policy_version": str(tracker.policy.policy_version),
        "plans_total": len(rows),
        "events_total": event_count,
        "intrabar_alerts": intrabar_states,
        "fill_execution_audit": fill_audit_states,
        "economic_shadow_predictions": economic_prediction_count,
        "active": sum(row["status"] in ACTIVE_STATUSES for row in rows),
        "waiting_entry": statuses["WAIT_ENTRY"] + statuses["WAIT_CONFIRMATION"],
        "open": statuses["OPEN"] + statuses["PARTIAL_OPEN"],
        "filled_total": len(filled), "no_fill_total": len(no_fill),
        "tp_total": int(tp_count), "sl_total": int(sl_count),
        "breakeven_total": sum(row["status"] in BREAKEVEN_STATUSES for row in rows),
        "time_exit_total": sum(row["status"] in TIME_EXIT_STATUSES for row in rows),
        "fill_rate_pct": round(100.0 * len(filled) / len(resolved_entries), 2) if resolved_entries else 0.0,
        "tp_rate_after_fill_pct": round(100.0 * tp_count / len(closed_filled), 2) if closed_filled else 0.0,
        "sl_rate_after_fill_pct": round(100.0 * sl_count / len(closed_filled), 2) if closed_filled else 0.0,
        "average_net_r_closed": round(sum(net_values) / len(net_values), 4) if net_values else 0.0,
        "profit_factor_net_r": round(positive_r / negative_r, 4) if negative_r > 0 else ("inf" if positive_r > 0 else 0.0),
        "realized_payoff_net_r": reward_risk_shadow.payoff(row["net_r"] for row in closed_filled),
        "status_counts": dict(sorted(statuses.items())),
        "policy_versions": dict(sorted(Counter(str(row["policy_version"]) for row in rows).items())),
        "strategy_versions": dict(sorted(Counter(str(row["strategy_version"]) for row in rows).items())),
        "by_side": {side: direction_summary(rows, side) for side in ("LONG", "SHORT")},
        "portfolio": tracker.portfolio.snapshot(),
    }


def list_trades(
    tracker: Any, *, status: Optional[str] = None, side: Optional[str] = None, limit: int = 50
) -> List[Dict[str, Any]]:
    clauses: List[str] = []
    params: List[Any] = []
    if status:
        clauses.append("status=?")
        params.append(status.upper())
    if side:
        clauses.append("side=?")
        params.append(side.upper())
    where = "WHERE " + " AND ".join(clauses) if clauses else ""
    params.append(max(1, min(500, int(limit))))
    with tracker.store._connect() as conn:
        rows = conn.execute(
            f"""
            SELECT * FROM paper_trades {where}
            ORDER BY signal_time_ms DESC LIMIT ?
            """,
            params,
        ).fetchall()

    output = []
    for row in rows:
        record = dict(row)
        record.pop("feature_json", None)
        for field in (
            "signal_time_ms", "entry_touch_time_ms", "confirmation_time_ms",
            "fill_time_ms", "partial_time_ms", "exit_time_ms", "last_evaluated_ms",
        ):
            record[field.replace("_ms", "_utc")] = _iso_ms(record.get(field))
        output.append(record)
    return output


def events(tracker: Any, paper_trade_id: str) -> List[Dict[str, Any]]:
    with tracker.store._connect() as conn:
        rows = conn.execute(
            """
            SELECT event_type, event_time_ms, price, r_multiple, metadata_json
            FROM paper_trade_events WHERE paper_trade_id=?
            ORDER BY event_time_ms, event_id
            """,
            (paper_trade_id,),
        ).fetchall()
    output = []
    for row in rows:
        record = dict(row)
        record["event_time_utc"] = _iso_ms(record["event_time_ms"])
        try:
            record["metadata"] = json.loads(record.pop("metadata_json"))
        except (TypeError, json.JSONDecodeError):
            record["metadata"] = {}
        output.append(record)
    output.extend(tracker.intrabar_alerts(limit=200, paper_trade_id=paper_trade_id))
    output.sort(key=lambda item: int(item.get("event_time_ms") or 0))
    return output
