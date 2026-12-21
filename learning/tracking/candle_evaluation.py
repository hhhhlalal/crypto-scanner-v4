"""Closed-candle causal evaluation, lifecycle state machine, and cost accounting for PaperTradeTracker.

This module isolates:
  - load_future_bars & sync_active_bars (fetching and storing contiguous bar series)
  - cost_r & realized_funding_sum (execution fees, slippage, and funding rate costs)
  - write_evaluation & transition_record (idempotent DB state updates and event logging)
  - update_active (full replay evaluation loop across all active setups)
"""

from __future__ import annotations

from collections import Counter
from typing import Any, Dict, List, Optional, Sequence

from config import DATA_QUALITY
from config.execution import EXECUTION
from learning.backtest import CostModel
from learning.storage.data_quality import timeframe_to_milliseconds
from learning.execution.simulator import effective_slippage_bps
from learning.tracking.trade_lifecycle import simulate_retest_plan
from learning.execution.partial_exit import (
    REMAINDER_COST_VERSION,
    candle_partial_sizing,
    remainder_costs_enabled,
    split_funding_pct,
)
from types import SimpleNamespace
from learning.tracking.helpers import (
    DATA_REPAIR_STATUS,
    ACTIVE_STATUSES,
    _now_ms,
    _number,
    _policy_for_trade,
)


def load_future_bars(tracker: Any, trade: Any, now_ms: Optional[int] = None) -> List[Any]:
    interval = timeframe_to_milliseconds(str(trade["timeframe"]))
    cutoff = int(now_ms if now_ms is not None else _now_ms()) - DATA_QUALITY.candle_close_grace_ms
    with tracker.store._connect() as conn:
        return conn.execute(
            """
            SELECT event_time_ms, open, high, low, close, volume
            FROM bars
            WHERE exchange=? AND symbol=? AND timeframe=? AND event_time_ms>=?
              AND event_time_ms<? AND event_time_ms+?<=?
            ORDER BY event_time_ms ASC LIMIT ?
            """,
            (
                trade["exchange"],
                trade["symbol"],
                trade["timeframe"],
                int(trade["signal_time_ms"]),
                int(trade["signal_time_ms"]) + int(trade["tracking_horizon_bars"]) * interval,
                interval,
                cutoff,
                int(trade["tracking_horizon_bars"]),
            ),
        ).fetchall()


def sync_active_bars(
    tracker: Any, *, exchange: str, universe: Dict[str, Any]
) -> Dict[str, int]:
    """Lưu path đủ dài cho setup active từ frame đã fetch sẵn."""
    if not bool(tracker.config.enabled):
        return {"active_series": 0, "new_bars": 0}
    placeholders = ",".join("?" for _ in ACTIVE_STATUSES)
    with tracker.store._connect() as conn:
        rows = conn.execute(
            f"""
            SELECT symbol, timeframe, MAX(tracking_horizon_bars) AS horizon
            FROM paper_trades
            WHERE exchange=? AND status IN ({placeholders})
            GROUP BY symbol, timeframe
            """,
            (exchange, *sorted(ACTIVE_STATUSES)),
        ).fetchall()

    inserted = 0
    synced = 0
    for row in rows:
        bundle = tracker._universe_bundle(universe, row["symbol"])
        frame = (
            getattr(bundle, "ohlcv", {}).get(row["timeframe"])
            if bundle is not None else None
        )
        if frame is None or frame.empty:
            continue
        inserted += tracker.store.append_bars(
            exchange,
            row["symbol"],
            row["timeframe"],
            frame,
            tail=int(getattr(tracker.config, "backfill_tail_bars", 0)) or None,
        )
        synced += 1
    return {"active_series": synced, "new_bars": inserted}


def cost_r(
    tracker: Any,
    trade: Any,
    result: Dict[str, Any],
    bars: Sequence[Any],
    interval_ms: int,
) -> Dict[str, Optional[float]]:
    entry = _number(result.get("actual_entry_price"))
    fill_time_ms = _number(result.get("fill_time_ms"))
    if entry is None or fill_time_ms is None:
        return {
            "gross_r": None,
            "cost_r": None,
            "net_r": None,
            "realized_funding_rate_sum_long": None,
        }

    risk_pct = abs(entry - float(trade["stop_loss"])) / entry * 100.0
    if risk_pct <= 0:
        return {
            "gross_r": _number(result.get("plan_r_multiple")),
            "cost_r": None,
            "net_r": None,
            "realized_funding_rate_sum_long": None,
        }

    event_end_ms = result.get("outcome_time_ms")
    if event_end_ms is None and bars:
        event_end_ms = int(bars[-1]["event_time_ms"])
    funding_exit_ms = int(event_end_ms) + interval_ms if event_end_ms is not None else int(fill_time_ms)
    if isinstance(trade, dict) and trade.get("_research_horizon_ms") and result.get("known_at_ms"):
        funding_exit_ms = int(result["known_at_ms"])
    holding_hours = max(0.0, (funding_exit_ms - int(fill_time_ms)) / 3_600_000.0)

    realized_funding = realized_funding_sum(
        tracker,
        trade,
        int(fill_time_ms),
        funding_exit_ms,
    )
    dynamic_cost_model = CostModel(
        tracker.cost_model.fee_bps_per_side,
        effective_slippage_bps(
            tracker.cost_model.slippage_bps_per_side,
            trade["spread_bps_at_signal"],
        ),
        tracker.cost_model.funding_bps_per_8h,
    )
    funding_context = dict(
        side=trade["side"],
        funding_rate=trade["funding_rate"],
        funding_rate_mean=trade["funding_rate_mean"],
        funding_interval_hours=trade["funding_interval_hours"],
        next_funding_time_ms=trade["next_funding_time_ms"],
    )
    fraction = _number(result.get("partial_fraction_used"), 0.0) or 0.0
    partial_ms = result.get("partial_time_ms")
    if remainder_costs_enabled() and partial_ms is not None and 0 < fraction < 1:
        # partial-remainder-v1: settlements after the partial bar closes are
        # charged on the remainder only. Measured settlements are used for both
        # spans when the whole hold has them, otherwise the schedule estimate.
        partial_close_ms = int(partial_ms) + interval_ms

        def funding_pct(start_ms: int, end_ms: int) -> float:
            realized = None
            if realized_funding is not None:
                realized = (
                    realized_funding
                    if end_ms >= funding_exit_ms
                    else funding_rate_sum(tracker, trade, start_ms, end_ms)
                )
            return dynamic_cost_model.funding_cost_pct(
                max(0.0, (end_ms - start_ms) / 3_600_000.0),
                entry_time_ms=start_ms,
                exit_time_ms=end_ms,
                realized_funding_rate_sum_long=realized,
                **funding_context,
            )

        trading_pct = 2.0 * (
            dynamic_cost_model.fee_bps_per_side + dynamic_cost_model.slippage_bps_per_side
        ) / 100.0
        funding_part = split_funding_pct(
            funding_pct, fraction, int(fill_time_ms), partial_close_ms, funding_exit_ms
        )
        cost_pct = trading_pct + funding_part
    else:
        cost_pct = dynamic_cost_model.round_trip_cost_pct(
            holding_hours,
            entry_time_ms=int(fill_time_ms),
            exit_time_ms=funding_exit_ms,
            realized_funding_rate_sum_long=realized_funding,
            **funding_context,
        )
        funding_part = dynamic_cost_model.funding_cost_pct(
            holding_hours,
            entry_time_ms=int(fill_time_ms),
            exit_time_ms=funding_exit_ms,
            realized_funding_rate_sum_long=realized_funding,
            **funding_context,
        )
    gross_r = _number(result.get("plan_r_multiple"), 0.0) or 0.0
    computed_cost_r = cost_pct / risk_pct
    return {
        "gross_r": gross_r,
        "cost_r": computed_cost_r,
        "net_r": gross_r - computed_cost_r,
        "realized_funding_rate_sum_long": _number(realized_funding),
        "funding_cost_pct": funding_part,
    }


def realized_funding_sum(
    tracker: Any, trade: Any, entry_time_ms: int, exit_time_ms: int
) -> Optional[float]:
    """Tính funding settlement thật bằng range query có index."""
    canonical_symbol = str(trade["symbol"]).split(":", 1)[0].upper()
    with tracker.store._connect() as conn:
        first = conn.execute(
            """
            SELECT funding_time_ms FROM funding_rates
            WHERE exchange=? AND symbol=? AND funding_time_ms>?
            ORDER BY funding_time_ms LIMIT 1
            """,
            (trade["exchange"], canonical_symbol, int(entry_time_ms)),
        ).fetchone()
        if first is None:
            return None
        # Offline replay may have a sealed horizon. A later observation cannot
        # supply funding coverage to a completed training sample.
        horizon = trade.get("_research_horizon_ms") if isinstance(trade, dict) else None
        if horizon is not None:
            if int(first["funding_time_ms"]) > horizon or int(exit_time_ms) > horizon:
                return None
            # The full hold must be covered before splitting it at the
            # rounded partial. Never backfill a sealed period with later rates.
            if conn.execute(
                """SELECT 1 FROM funding_rates WHERE exchange=? AND symbol=?
                   AND funding_time_ms>? AND funding_time_ms<=?
                   AND (ingested_at_ms IS NULL OR ingested_at_ms<funding_time_ms
                        OR ingested_at_ms>?) LIMIT 1""",
                (trade["exchange"], canonical_symbol, int(entry_time_ms),
                 max(int(first["funding_time_ms"]), int(exit_time_ms)), horizon),
            ).fetchone():
                return None
        interval_hours = _number(trade["funding_interval_hours"], 8.0) or 8.0
        max_gap_ms = max(2.0, interval_hours * 1.5) * 3_600_000
        if int(first["funding_time_ms"]) - int(entry_time_ms) > max_gap_ms:
            return None
        if int(exit_time_ms) - int(entry_time_ms) > max_gap_ms:
            # Lịch sử dừng giữa chừng thì tổng sẽ thiếu kỳ: cần settlement
            # gần lúc thoát.
            last = conn.execute(
                """
                SELECT MAX(funding_time_ms) AS last_time FROM funding_rates
                WHERE exchange=? AND symbol=? AND funding_time_ms>? AND funding_time_ms<=?
                """,
                (trade["exchange"], canonical_symbol, int(entry_time_ms), int(exit_time_ms)),
            ).fetchone()
            if last is None or last["last_time"] is None or (
                int(exit_time_ms) - int(last["last_time"]) > max_gap_ms
            ):
                return None
        row = conn.execute(
            """
            SELECT COALESCE(SUM(funding_rate), 0.0) AS total
            FROM funding_rates
            WHERE exchange=? AND symbol=?
              AND funding_time_ms>? AND funding_time_ms<=?
            """,
            (
                trade["exchange"],
                canonical_symbol,
                int(entry_time_ms),
                int(exit_time_ms),
            ),
        ).fetchone()
    return float(row["total"])


def funding_rate_sum(tracker: Any, trade: Any, start_ms: int, end_ms: int) -> float:
    """Sum of stored funding rates in (start, end], with no coverage check.

    Used only for a span inside a hold whose full coverage was already checked.
    """
    canonical_symbol = str(trade["symbol"]).split(":", 1)[0].upper()
    with tracker.store._connect() as conn:
        row = conn.execute(
            """
            SELECT COALESCE(SUM(funding_rate), 0.0) AS total FROM funding_rates
            WHERE exchange=? AND symbol=? AND funding_time_ms>? AND funding_time_ms<=?
            """,
            (trade["exchange"], canonical_symbol, int(start_ms), int(end_ms)),
        ).fetchone()
    return float(row["total"])


def write_evaluation(
    tracker: Any,
    trade: Any,
    result: Dict[str, Any],
    bars: Sequence[Any],
    interval_ms: int,
    policy: Any,
) -> bool:
    trade_id = str(trade["paper_trade_id"])
    status = str(result.get("plan_status") or "INVALID_PLAN")
    costs = cost_r(tracker, trade, result, bars, interval_ms)
    evaluated_ms = (
        int(bars[-1]["event_time_ms"]) + interval_ms
        if bars
        else int(trade["signal_time_ms"])
    )
    now_ms = _now_ms()
    changed = any(
        (
            trade["status"] != status,
            trade["entry_touch_time_ms"] != result.get("entry_touch_time_ms"),
            trade["fill_time_ms"] != result.get("fill_time_ms"),
            trade["partial_time_ms"] != result.get("partial_time_ms"),
            trade["exit_time_ms"] != result.get("outcome_time_ms"),
        )
    )

    with tracker.store._connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        current = conn.execute("SELECT execution_model, strategy_type, fill_time_ms FROM paper_trades WHERE paper_trade_id=?", (trade_id,)).fetchone()
        if current and current["execution_model"] == "bid-ask-single-entry-v1":
            return False
        if current and current["fill_time_ms"] is None and not EXECUTION.allows_entry(current["strategy_type"]):
            return False
        if status == DATA_REPAIR_STATUS:
            expected_ms = result.get("data_gap_expected_ms")
            conn.execute(
                """
                UPDATE paper_trades SET
                    data_gap_expected_ms=?,
                    data_gap_detected_at_ms=COALESCE(data_gap_detected_at_ms, ?),
                    data_gap_repair_attempts=COALESCE(data_gap_repair_attempts, 0) + 1
                WHERE paper_trade_id=?
                """,
                (expected_ms, now_ms, trade_id),
            )
            if trade["status"] != DATA_REPAIR_STATUS:
                tracker._insert_event(
                    conn,
                    trade_id,
                    DATA_REPAIR_STATUS,
                    int(expected_ms or evaluated_ms),
                    price=result.get("current_price"),
                    metadata={
                        "expected_ms": expected_ms,
                        "actual_ms": result.get("data_gap_actual_ms"),
                        "missing_bars": result.get("data_gap_missing_bars"),
                        "retryable": True,
                    },
                )
        elif trade["status"] == DATA_REPAIR_STATUS:
            conn.execute(
                """
                UPDATE paper_trades SET data_gap_expected_ms=NULL,
                    data_gap_recovered_at_ms=?
                WHERE paper_trade_id=?
                """,
                (now_ms, trade_id),
            )
            tracker._insert_event(
                conn,
                trade_id,
                "DATA_REPAIR_RECOVERED",
                evaluated_ms,
                price=result.get("current_price"),
                metadata={"resumed_status": status},
            )
        if trade["entry_touch_time_ms"] is None and result.get("entry_touch_time_ms") is not None:
            tracker._insert_event(
                conn,
                trade_id,
                "ENTRY_TOUCHED",
                int(result["entry_touch_time_ms"]),
                price=float(trade["planned_entry"]),
                metadata={
                    "entry_low": trade["entry_low"],
                    "entry_high": trade["entry_high"],
                },
            )
        if trade["fill_time_ms"] is None and result.get("fill_time_ms") is not None:
            tracker._insert_event(
                conn,
                trade_id,
                "ENTRY_FILLED",
                int(result["fill_time_ms"]),
                price=result.get("actual_entry_price"),
                metadata={"confirmation_time_ms": result.get("confirmation_time_ms")},
            )
        sizing = result.get("partial_sizing")
        if sizing is not None and not sizing.get("locked"):
            # Lock the contract sizing once the position is known, so every
            # later replay and restart uses the same partial.
            conn.execute(
                """UPDATE paper_trades SET partial_fraction_applied=?, entry_quantity=?,
                   partial_exit_quantity=?, remaining_quantity=?, partial_rounding_reason=?
                   WHERE paper_trade_id=? AND partial_fraction_applied IS NULL""",
                (sizing["applied_fraction"], sizing["entry_quantity"], sizing["exit_quantity"],
                 sizing["remaining_quantity"], sizing["reason"], trade_id),
            )
        elif (sizing is None and remainder_costs_enabled()
              and trade["partial_time_ms"] is None and result.get("partial_time_ms") is not None
              and "exit_policy_version" in trade.keys() and trade["exit_policy_version"] is not None):
            conn.execute(
                """UPDATE paper_trades SET partial_rounding_reason=COALESCE(partial_rounding_reason, ?)
                   WHERE paper_trade_id=?""",
                ("filled_quantity_unknown", trade_id),
            )
        partial_price = partial_realized_r = None
        if trade["partial_time_ms"] is None and result.get("partial_time_ms") is not None:
            entry = _number(result.get("actual_entry_price"), float(trade["planned_entry"]))
            risk = abs(float(entry) - float(trade["stop_loss"]))
            direction = 1.0 if trade["side"] == "LONG" else -1.0
            # Same unweighted fill R as PARTIAL_TP and bid/ask matching.
            # The applied fraction is accounted for separately in gross_r.
            partial_realized_r = float(policy.partial_tp_r)
            partial_price = float(entry) + direction * risk * partial_realized_r
            tracker._insert_event(
                conn,
                trade_id,
                "PARTIAL_TP",
                int(result["partial_time_ms"]),
                price=partial_price,
                r_multiple=partial_realized_r,
                metadata={
                    "applied_fraction": float(policy.partial_tp_fraction),
                    "exit_quantity": (sizing or {}).get("exit_quantity"),
                    "remaining_quantity": (sizing or {}).get("remaining_quantity"),
                    "rounding": (sizing or {}).get("reason", "filled_quantity_unknown"),
                    "version": REMAINDER_COST_VERSION,
                } if remainder_costs_enabled() else None,
            )
        if trade["status"] in ACTIVE_STATUSES and status not in ACTIVE_STATUSES:
            tracker._insert_event(
                conn,
                trade_id,
                status,
                int(result.get("outcome_time_ms") or evaluated_ms),
                price=result.get("exit_price"),
                r_multiple=costs["net_r"],
                metadata={
                    "gross_r": costs["gross_r"],
                    "cost_r": costs["cost_r"],
                },
            )

        conn.execute(
            """
            UPDATE paper_trades SET
                status=?, entry_touch_time_ms=?, confirmation_time_ms=?,
                fill_time_ms=?, actual_entry_price=?, partial_time_ms=?,
                partial_exit_price=COALESCE(partial_exit_price, ?),
                partial_realized_r=COALESCE(partial_realized_r, ?),
                exit_time_ms=?, exit_price=?, wait_bars=?, holding_bars=?,
                mfe_pct=?, mae_pct=?, mfe_r=?, mae_r=?, gross_r=?, cost_r=?,
                net_r=?, realized_funding_rate_sum_long=?, funding_cost_pct=?,
                last_mark_price=COALESCE(?, last_mark_price),
                active_stop=COALESCE(?, active_stop), break_even_armed=?, last_evaluated_ms=?,
                updated_at_ms=?
            WHERE paper_trade_id=?
            """,
            (
                status,
                result.get("entry_touch_time_ms"),
                result.get("confirmation_time_ms"),
                result.get("fill_time_ms"),
                result.get("actual_entry_price"),
                result.get("partial_time_ms"),
                partial_price,
                partial_realized_r,
                result.get("outcome_time_ms") if status not in ACTIVE_STATUSES else None,
                result.get("exit_price") if status not in ACTIVE_STATUSES else None,
                result.get("wait_bars"),
                result.get("holding_bars"),
                result.get("mfe_pct"),
                result.get("mae_pct"),
                result.get("mfe_r"),
                result.get("mae_r"),
                costs["gross_r"],
                costs["cost_r"],
                costs["net_r"],
                costs["realized_funding_rate_sum_long"],
                costs.get("funding_cost_pct"),
                result.get("current_price"),
                result.get("active_stop"),
                int(bool(result.get("break_even_armed"))),
                evaluated_ms,
                now_ms,
                trade_id,
            ),
        )
    return changed


def transition_record(
    tracker: Any,
    trade: Any,
    result: Dict[str, Any],
    bars: Sequence[Any],
    interval_ms: int,
) -> Optional[Dict[str, Any]]:
    """Tạo một thông báo duy nhất cho thay đổi quan trọng nhất của lượt replay."""
    previous_status = str(trade["status"])
    status = str(result.get("plan_status") or "INVALID_PLAN")
    if status == DATA_REPAIR_STATUS:
        event_type = DATA_REPAIR_STATUS
        event_time_ms = result.get("data_gap_expected_ms")
        price = result.get("current_price")
    elif previous_status == DATA_REPAIR_STATUS and status in ACTIVE_STATUSES:
        event_type = "DATA_REPAIR_RECOVERED"
        event_time_ms = (
            int(bars[-1]["event_time_ms"]) + interval_ms
            if bars else trade["signal_time_ms"]
        )
        price = result.get("current_price")
    elif status not in ACTIVE_STATUSES:
        event_type = status
        event_time_ms = result.get("outcome_time_ms")
        price = result.get("exit_price") or result.get("current_price")
    elif trade["fill_time_ms"] is None and result.get("fill_time_ms") is not None:
        event_type = "ENTRY_FILLED"
        event_time_ms = result.get("fill_time_ms")
        price = result.get("actual_entry_price")
    elif trade["partial_time_ms"] is None and result.get("partial_time_ms") is not None:
        event_type = "PARTIAL_TP"
        event_time_ms = result.get("partial_time_ms")
        price = result.get("current_price")
    elif (
        trade["entry_touch_time_ms"] is None
        and result.get("entry_touch_time_ms") is not None
    ):
        event_type = "ENTRY_TOUCHED"
        event_time_ms = result.get("entry_touch_time_ms")
        price = trade["planned_entry"]
    elif status != previous_status:
        event_type = "STATUS_CHANGED"
        event_time_ms = (
            int(bars[-1]["event_time_ms"]) + interval_ms
            if bars else trade["signal_time_ms"]
        )
        price = result.get("current_price")
    else:
        return None

    costs = cost_r(tracker, trade, result, bars, interval_ms)
    return {
        "event_type": event_type,
        "paper_trade_id": str(trade["paper_trade_id"]),
        "event_time_ms": int(event_time_ms or trade["signal_time_ms"]),
        "symbol": str(trade["symbol"]),
        "side": str(trade["side"]),
        "previous_status": previous_status,
        "status": status,
        "price": _number(price),
        "current_price": _number(result.get("current_price")),
        "planned_entry": _number(trade["planned_entry"]),
        "entry_low": _number(trade["entry_low"]),
        "entry_high": _number(trade["entry_high"]),
        "actual_entry_price": _number(result.get("actual_entry_price")),
        "stop_loss": _number(trade["stop_loss"]),
        "take_profit_1": _number(trade["take_profit_1"]),
        "gross_r": costs["gross_r"],
        "net_r": costs["net_r"],
    }


def update_active(tracker: Any, *, now_ms: Optional[int] = None,
                  collection_cutoff_ms: Optional[int] = None) -> Dict[str, Any]:
    """Replay causal toàn bộ path đang có; an toàn khi gọi lặp/restart."""
    if not bool(tracker.config.enabled):
        return {"disabled": True, "evaluated": 0, "transitions": []}
    now = int(now_ms if now_ms is not None else _now_ms())
    portfolio = getattr(tracker, "portfolio", None)
    replayed: List[Dict[str, Any]] = []
    if portfolio is not None:
        from learning.portfolio.equity import open_step_mark, open_step_marks, replaying_step
        # R4d: a step that stopped after writing and before its sync is finished first, at
        # its own clock (bars it could evaluate, the marks it wrote), never with this step's
        # prices.
        for stopped_ms in open_step_marks(portfolio, before_ms=now):
            with replaying_step(stopped_ms, DATA_QUALITY.candle_close_grace_ms):
                replayed.append(_step(tracker, stopped_ms))
        open_step_mark(portfolio, now)
    result = _step(tracker, now, collection_cutoff_ms)
    if replayed:
        result["replayed_steps"] = [{"as_of_ms": item["equity_peak"].get("as_of_ms"),
                                     "equity_peak": item["equity_peak"],
                                     "transitions": item["transitions"]} for item in replayed]
    return result


def _step(tracker: Any, now: int, collection_cutoff_ms: Optional[int] = None) -> Dict[str, Any]:
    """One candle step at ``now``; its sync observes the peak and closes its R4d mark."""

    placeholders = ",".join("?" for _ in ACTIVE_STATUSES)
    with tracker.store._connect() as conn:
        trades = conn.execute(
            f"""
            SELECT * FROM paper_trades WHERE status IN ({placeholders})
            ORDER BY signal_time_ms, paper_trade_id
            """,
            tuple(sorted(ACTIVE_STATUSES)),
        ).fetchall()
    counters = Counter()
    transitions: List[Dict[str, Any]] = []
    for trade in trades:
        if trade["execution_model"] == "bid-ask-single-entry-v1":
            continue
        if trade["fill_time_ms"] is None and not EXECUTION.allows_entry(trade["strategy_type"]):
            continue
        bars = load_future_bars(tracker, trade, now)
        interval_ms = timeframe_to_milliseconds(str(trade["timeframe"]))
        policy = tracker._policy_for_trade(trade)
        sizing = None
        if remainder_costs_enabled() and getattr(tracker, "portfolio", None) is not None:
            with tracker.store._connect() as conn:
                sizing = candle_partial_sizing(
                    conn, getattr(tracker.portfolio, "account_id", None), trade,
                    float(policy.partial_tp_fraction),
                )
            if sizing is not None:
                policy = SimpleNamespace(**{**vars(policy),
                                            "partial_tp_fraction": sizing["applied_fraction"]})
        contiguous = []
        for bar in bars:
            if int(bar["event_time_ms"]) != int(trade["signal_time_ms"]) + len(contiguous) * interval_ms:
                break
            contiguous.append(bar)
        result = simulate_retest_plan(
            trade, contiguous, interval_ms=interval_ms, policy=policy,
            observation_complete=len(contiguous) >= int(trade["tracking_horizon_bars"]),
        )
        due_bars = min(int(trade["tracking_horizon_bars"]), max(0,
            (now - DATA_QUALITY.candle_close_grace_ms - int(trade["signal_time_ms"])) // interval_ms))
        # The scan can cross a candle boundary after its data was frozen.
        # Defer only a new, missing tail not yet due at collection time. Never
        # synthesize a bar, clear an existing gap or hide an internal hole.
        # Valuation and crash-replay clocks remain unchanged.
        if (collection_cutoff_ms is not None and trade["status"] != DATA_REPAIR_STATUS
                and len(contiguous) == len(bars) < due_bars
                and result.get("plan_status") in ACTIVE_STATUSES):
            next_due = (int(trade["signal_time_ms"]) + (len(contiguous)+1) * interval_ms
                        + DATA_QUALITY.candle_close_grace_ms)
            if int(collection_cutoff_ms) < next_due:
                counters["deferred_tail"] += 1
                due_bars = len(contiguous)
        if len(contiguous) < due_bars and result.get("plan_status") in ACTIVE_STATUSES:
            expected_ms = int(trade["signal_time_ms"]) + len(contiguous) * interval_ms
            actual_ms = int(bars[len(contiguous)]["event_time_ms"]) if len(contiguous) < len(bars) else None
            result.update(plan_status=DATA_REPAIR_STATUS, data_gap_expected_ms=expected_ms,
                data_gap_actual_ms=actual_ms,
                data_gap_missing_bars=max(1, (actual_ms - expected_ms) // interval_ms) if actual_ms else 1)
            for key in ("entry_touch_time_ms", "confirmation_time_ms", "fill_time_ms",
                        "actual_entry_price", "partial_time_ms", "active_stop"):
                if result.get(key) is None:
                    result[key] = trade[key]
            if trade["break_even_armed"]:
                result["break_even_armed"] = True
            counters["data_gap"] += 1
            counters["internal" if actual_ms is not None else "tail"] += 1
        result["partial_fraction_used"] = float(policy.partial_tp_fraction)
        result["partial_sizing"] = sizing
        bars = contiguous
        if write_evaluation(tracker, trade, result, bars, interval_ms, policy):
            counters["changed"] += 1
            if trade["status"] != DATA_REPAIR_STATUS and result["plan_status"] == DATA_REPAIR_STATUS:
                counters["new"] += 1
            elif trade["status"] == DATA_REPAIR_STATUS and result["plan_status"] != DATA_REPAIR_STATUS:
                counters["recovered"] += 1
            transition = transition_record(tracker, trade, result, bars, interval_ms)
            if transition is not None:
                transitions.append(transition)
        counters["evaluated"] += 1
        counters[f"status:{result.get('plan_status', 'UNKNOWN')}"] += 1

    # R4a review: the candle step records the equity peak at its own clock, as the
    # live step does. R4c: inside the sync transaction, so a failed peak write is kept
    # as evidence in that same transaction and survives a restart.
    portfolio_update = tracker.portfolio.sync(observe_at_ms=now, closes_step=True)
    equity_peak = portfolio_update.pop("equity_peak", None) or {
        "recorded": False, "reason": "portfolio_disabled", "as_of_ms": now}
    intrabar_reconciliation = tracker._reconcile_intrabar_alerts()
    transitions = tracker.portfolio.enrich_events(transitions)
    return {
        "evaluated": int(counters["evaluated"]),
        "changed": int(counters["changed"]),
        "data_gap": int(counters["data_gap"]),
        "deferred_tail": int(counters["deferred_tail"]),
        "gap_detail": {k: counters[k] for k in ("internal", "tail", "new", "recovered")},
        "current_status": {
            key.split(":", 1)[1]: int(value)
            for key, value in sorted(counters.items())
            if key.startswith("status:")
        },
        "transitions": transitions,
        "portfolio": portfolio_update,
        "intrabar_reconciliation": intrabar_reconciliation,
        "equity_peak": equity_peak,
    }
