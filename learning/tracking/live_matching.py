"""Live price matching — extracted from PaperTradeTracker.

Handles real-time live price matching for entry fills, take-profit/stop-loss
exits and live mark price updates.
"""

from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional

from config import LEARNING
from learning.execution import scalp_prices
from learning.tracking.book_walk_entry import (
    BOOK_WALK_MODEL,
    apply_book_walk_entry,
    fresh_ladder,
    walkable_depth_notional,
)
from learning.execution.fill_quality import exit_label, open_base_quantity, record_touch_entry
from learning.execution.partial_exit import (
    FULL_AT_TP2,
    PARTIAL,
    applied_fraction,
    remainder_costs_enabled,
    split_funding_pct,
    exit_mode,
    plan_partial,
    position_quantity,
)
from learning.tracking.helpers import (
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
        if hasattr(bundle, 'mark_price_source_ms') and getattr(bundle, 'mark_price_source_ms', None) is None:
            mark = None
        if mark is None or mark <= 0:
            mark = _number(getattr(bundle, "last_price", None))
            source = "ticker_last"
        if mark is None or mark <= 0:
            continue

        source_field = 'mark_price_source_ms' if source == 'futures_mark' else 'last_price_source_ms'
        explicit_provenance = hasattr(bundle, source_field)
        mark_time_ms = _number(getattr(bundle, source_field, None)) if explicit_provenance else _number(getattr(bundle, "as_of_ms", None))
        if mark_time_ms is None and not explicit_provenance:
            fetched_at = _number(getattr(bundle, "fetched_at", None))
            mark_time_ms = fetched_at * 1000.0 if fetched_at is not None else None
        if mark_time_ms is None:
            continue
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
    tracker: Any, quotes: Dict[str, Dict[str, Any]], *,
    now_ms: Optional[int] = None, allow_entries: bool = True, execution_config=None,
    replay_policy=None, stream_current=None,
) -> Dict[str, Any]:
    """Apply fresh executable quotes in order; marks never trigger fills."""
    from config.execution import EXECUTION
    from learning.execution.quotes import executable_quote
    from learning.data_quality import timeframe_to_milliseconds
    from market.live_prices import contract_id
    EXECUTION = execution_config or EXECUTION

    now = int(now_ms if now_ms is not None else _now_ms())
    result = {"evaluated": 0, "filled": 0, "exited": 0, "rejected_quotes": 0,
              "transitions": [], "portfolio": None, "blocked_entries": 0, "entry_blocks": []}
    if not bool(tracker.config.enabled) or not quotes:
        return result
    transitions = result["transitions"]
    live_allocations = []
    partials = 0
    placeholders = ",".join("?" for _ in ACTIVE_STATUSES)
    db_started = time.perf_counter()
    with tracker.store._connect() as conn:
        # Serialize state changes from stream, CLI, replay and candle workers.
        conn.execute("BEGIN IMMEDIATE")
        result['db_wait_ms'] = (time.perf_counter() - db_started) * 1000
        # A live quote may expire while waiting for another SQLite writer.
        # Explicit replay clocks remain deterministic and never use wall time.
        if now_ms is None:
            now = _now_ms()
        # A disconnect can occur after dequeue while BEGIN IMMEDIATE waits.
        # Bind acceptance to the transaction, before tape, marks or orders.
        if stream_current is not None and not stream_current():
            result.update(rejected_quotes=len(quotes), obsolete_stream=True)
            return result
        trades = conn.execute(
            f"SELECT * FROM paper_trades WHERE status IN ({placeholders}) ORDER BY signal_time_ms, paper_trade_id",
            tuple(sorted(ACTIVE_STATUSES)),
        ).fetchall()
        audit = getattr(tracker, 'execution_audit', None)
        if audit is not None:
            allow_entries = audit.before_match(conn, trades, quotes, now, allow_entries)
        from learning.portfolio.execution import allocate
        from learning.tracking.execution_guard import entry_data_gate
        # Publish validated marks first so portfolio valuation is independent of SQL row order.
        # Execution cursors are only consumed in the lifecycle loop below.
        for pending in trades:
            symbol = _canonical_symbol(pending["symbol"])
            raw = quotes.get(str(pending["symbol"])) or quotes.get(symbol) or quotes.get(contract_id(pending["exchange"], symbol))
            if not raw:
                continue
            venue = lambda value: "binance" if value == "binanceusdm" else value
            if raw.get("exchange") and venue(raw["exchange"]) != venue(pending["exchange"]):
                continue
            q = executable_quote(raw, now, EXECUTION)
            if q is None or q["event_ms"] < max(int(pending["created_at_ms"]), int(pending["signal_time_ms"]),
                                                  int(pending["live_execution_time_ms"] or 0)):
                continue
            previous_id = int(pending["live_execution_sequence"] or 0)
            if (previous_id and q["update_id"] <= previous_id) or (
                    q["event_ms"] == int(pending["live_execution_time_ms"] or 0) and not q["update_id"]):
                continue
            conn.execute("""UPDATE paper_trades SET live_mark_price=?, live_mark_time_ms=?, live_mark_source=?
                WHERE paper_trade_id=? AND COALESCE(live_mark_time_ms,0)<=?""",
                ((q["bid"]+q["ask"])/2, q["event_ms"], q.get("source") or "book_quote",
                 pending["paper_trade_id"], q["event_ms"]))
        for trade in trades:
            sym = _canonical_symbol(trade["symbol"])
            raw = quotes.get(str(trade["symbol"])) or quotes.get(sym) or quotes.get(contract_id(trade["exchange"], sym))
            if not raw:
                continue
            result["evaluated"] += 1
            # A shared database can contain trades from multiple venues.
            venue = lambda value: "binance" if value == "binanceusdm" else value
            if raw.get("exchange") and venue(raw["exchange"]) != venue(trade["exchange"]):
                result["rejected_quotes"] += 1
                continue
            quote = executable_quote(raw, now, EXECUTION, for_exit=trade["fill_time_ms"] is not None)
            if quote is None:
                result["rejected_quotes"] += 1
                continue
            stamp, sequence = quote["event_ms"], quote["update_id"]
            previous = int(trade["live_execution_time_ms"] or 0)
            previous_sequence = int(trade["live_execution_sequence"] or 0)
            floor = max(int(trade["signal_time_ms"]), int(trade["created_at_ms"]), int(trade["fill_time_ms"] or 0))
            if (stamp < floor or stamp < previous or
                    (previous_sequence and (not sequence or sequence <= previous_sequence)) or
                    (stamp == previous and (not sequence or sequence <= previous_sequence))):
                result["rejected_quotes"] += 1
                continue
            side, status = str(trade["side"]), str(trade["status"])
            trade_id = trade["paper_trade_id"]
            direction = 1 if side == "LONG" else -1
            policy = _policy_for_trade(trade)
            if policy.require_retest_confirmation and trade["execution_model"] != "bid-ask-single-entry-v1":
                continue
            source = str(quote.get("source") or "book_quote")
            midpoint = (quote["bid"] + quote["ask"]) / 2
            conn.execute(
                """UPDATE paper_trades SET live_execution_time_ms=?, live_execution_sequence=?,
                   live_mark_price=?, live_mark_time_ms=?, live_mark_source=? WHERE paper_trade_id=?""",
                (stamp, sequence, midpoint, stamp, source, trade_id),
            )

            def event(kind, price, r=None, **metadata):
                # markout-v1: the clock of each fill (exchange event, arrival, match).
                clock = {"matched_at_ms": now}
                if _number(quote.get("received_ms")) is not None:
                    clock["quote_received_ms"] = int(quote["received_ms"])
                tracker._insert_event(conn, trade_id, kind, stamp, price=price,
                                      r_multiple=r, metadata={"source": source, "execution_model": "bid-ask-single-entry-v1",
                                                              **clock, **metadata})
                if kind == "ENTRY_TOUCHED":
                    return
                transitions.append({"paper_trade_id": trade_id, "symbol": trade["symbol"],
                                    "event_type": kind, "event_time_ms": stamp, "price": price, "r_multiple": r,
                                    "side": side, **clock})

            if status in ("WAIT_ENTRY", "WAIT_CONFIRMATION"):
                if not allow_entries:
                    continue
                if not EXECUTION.allows_entry(trade["strategy_type"]):
                    continue
                # Confirmed candle policies retain their own causal entry engine.
                if policy.require_retest_confirmation:
                    continue
                deadline = int(trade["signal_time_ms"]) + policy.entry_expiry_bars * timeframe_to_milliseconds(trade["timeframe"])
                guarded = trade["decision_snapshot_version"] == 2 and trade["strategy_type"] == "SCALP"
                executable_exit = quote["bid"] if side == "LONG" else quote["ask"]
                stop_first = direction * (executable_exit - float(trade["stop_loss"])) <= 0
                target_first = direction * (executable_exit - float(trade["take_profit_1"])) >= 0
                invalidated = (guarded and (stop_first or target_first)) or (
                    replay_policy and replay_policy.get("entry_filter") == "cancel_on_stop" and stop_first)
                if stamp >= deadline or invalidated:
                    conn.execute("""UPDATE paper_trades SET status='NO_FILL_EXPIRED',
                                 terminal_at_ms=?, terminal_known_at_ms=?, last_evaluated_ms=?,
                                 updated_at_ms=? WHERE paper_trade_id=?""",
                                 (stamp, max(stamp, now), stamp, now, trade_id))
                    if invalidated and stamp < deadline:
                        result["blocked_entries"] += 1
                        reason = "stop_before_fill" if stop_first else "target_before_fill"
                        result["entry_blocks"].append({"paper_trade_id": trade_id, "reason": reason})
                        event("NO_FILL_EXPIRED", midpoint, reason=reason)
                    else:
                        event("NO_FILL_EXPIRED", midpoint)
                    continue
                # Exchange time, not a delayed processing clock, decides whether
                # this quote can be used. Exits on existing positions stay live.
                if stamp < int(trade["fill_eligible_at_ms"] or 0):
                    result["blocked_entries"] += 1
                    result["entry_blocks"].append({"paper_trade_id": trade_id, "reason": "order_not_effective"})
                    continue
                price = quote["ask"] if side == "LONG" else quote["bid"]
                stop = float(trade["stop_loss"])
                if (quote["spread_bps"] > EXECUTION.max_entry_spread_bps or
                        not float(trade["entry_low"]) <= price <= float(trade["entry_high"]) or
                        direction * (price - stop) <= 0):
                    continue
                # Never use depth beyond the last price admitted by the net R:R guard.
                # Older quote policies retain their original execution assumptions.
                walk_limit = float(EXECUTION.book_walk_max_slippage_bps)
                check_depth = False
                if guarded:
                    try:
                        features = json.loads(trade["feature_json"])
                        evidence = features["entry_evidence"]
                        preview = features.get("capital_preview")
                        check_depth = (isinstance(preview, dict) and preview.get("status") == "pending_quote"
                                       and tracker.portfolio.enabled)
                        minimum = _number(evidence["minimum"])
                    except (KeyError, TypeError, ValueError):
                        minimum = None
                    funding = scalp_prices.funding_budget(tracker.learning_config, side, dict(trade), stamp)
                    edge = scalp_prices.fill_edge(
                        side, float(trade["entry_low"]), float(trade["entry_high"]), stop,
                        float(trade["take_profit_1"]), minimum, tracker.learning_config,
                        quote["spread_bps"], max(funding, _number(trade["decision_funding_cost_pct"], 0.)))
                    if edge is None or direction * (edge - price) < 0:
                        result["blocked_entries"] += 1
                        result["entry_blocks"].append({"paper_trade_id": trade_id, "reason": "net_rr_at_quote"})
                        continue
                    walk_limit = min(walk_limit, max(0., direction * (edge - price) / price * 10_000))
                if replay_policy and replay_policy.get("cost_filter"):
                    from learning.research.replay_policy import exit_scenarios
                    net = exit_scenarios(trade, price, stamp, tracker.cost_model)
                    if net is None or net[replay_policy["cost_filter"]] <= 0:
                        result["blocked_entries"] += 1
                        result["entry_blocks"].append({"paper_trade_id": trade_id,
                            "reason": "nonpositive_" + replay_policy["cost_filter"], "net_r": net})
                        continue
                gate = entry_data_gate(tracker.portfolio, conn, now, EXECUTION.quote_max_age_ms)
                if not gate["allowed"]:
                    result["blocked_entries"] += 1
                    result["entry_blocks"].append({"paper_trade_id": trade_id, **gate})
                    continue
                bid_qty, ask_qty = _number(quote.get("bid_qty")), _number(quote.get("ask_qty"))
                if bid_qty is not None and ask_qty is not None:
                    bid_depth, ask_depth = max(0, bid_qty)*quote["bid"], max(0, ask_qty)*quote["ask"]
                    # capital-eligibility-v3: when an order book was observed at the signal
                    # and it showed no depth on the fill side (no notional and
                    # no ladder levels), the fill quote may not
                    # supply one; the capital gate then sees the gap. Without any signal
                    # observation (the live scalp path) the executable quote stays the source.
                    observed = trade["order_book_observed_at_ms"] if "order_book_observed_at_ms" in trade.keys() else None
                    signal_key = "ask_depth_notional_at_signal" if side == "LONG" else "bid_depth_notional_at_signal"
                    signal_depth = _number(trade[signal_key]) if signal_key in trade.keys() else None
                    ladder_side = []
                    if "depth_ladder_json" in trade.keys() and trade["depth_ladder_json"]:
                        try:
                            ladder_side = (json.loads(trade["depth_ladder_json"]) or {}).get(
                                "ask_levels" if side == "LONG" else "bid_levels") or []
                        except (TypeError, ValueError, AttributeError):
                            ladder_side = []
                    if (observed is not None and (signal_depth is None or signal_depth <= 0)
                            and not ladder_side):
                        if side == "LONG":
                            ask_depth = None
                        else:
                            bid_depth = None
                    if getattr(EXECUTION, "book_walk_enabled", False):
                        # Với book walk, trần tham gia độ sâu tính trên phần sổ lệnh
                        # tới giá xấu nhất cho phép, không chỉ mức giá tốt nhất.
                        ladder = fresh_ladder(trade, stamp, int(EXECUTION.book_walk_max_ladder_age_ms))
                        if ladder and (ask_depth if side == "LONG" else bid_depth) is not None:
                            walkable = walkable_depth_notional(
                                ladder, side, price, ask_qty if side == "LONG" else bid_qty,
                                walk_limit)
                            if walkable is not None:
                                if side == "LONG":
                                    ask_depth = walkable
                                else:
                                    bid_depth = walkable
                if check_depth:
                    from learning.portfolio.scalp_preflight import thin_quote
                    depth = None
                    if bid_qty is not None and ask_qty is not None:
                        depth = ask_depth if side == "LONG" else bid_depth
                    reason = thin_quote(trade, price, depth, tracker.portfolio.config.max_depth_participation_pct)
                    if reason:
                        result["blocked_entries"] += 1
                        result["entry_blocks"].append({"paper_trade_id": trade_id, "reason": reason})
                        # Record once, leave the clock and entry deadline intact.
                        if not conn.execute("""SELECT 1 FROM paper_trade_events
                                WHERE paper_trade_id=? AND event_type='ENTRY_DEPTH_WAIT' LIMIT 1""",
                                            (trade_id,)).fetchone():
                            tracker._insert_event(conn, trade_id, "ENTRY_DEPTH_WAIT", stamp, price=price,
                                                  metadata={"reason": reason, "depth": depth})
                        continue
                event("ENTRY_TOUCHED", price)
                event("ENTRY_FILLED", price, fill_type="executable_quote")
                conn.execute(
                    """UPDATE paper_trades SET status='OPEN', entry_touch_time_ms=?, confirmation_time_ms=?,
                       fill_time_ms=?, actual_entry_price=?, active_stop=?, last_mark_price=?,
                       last_evaluated_ms=?, updated_at_ms=?, execution_model='bid-ask-single-entry-v1'
                       WHERE paper_trade_id=?""",
                    (stamp, stamp, stamp, price, stop, midpoint, stamp, now, trade_id),
                )
                if bid_qty is not None and ask_qty is not None:
                    conn.execute("""UPDATE paper_trades SET best_bid_at_signal=?, best_ask_at_signal=?,
                        bid_depth_notional_at_signal=?, ask_depth_notional_at_signal=?, spread_bps_at_signal=?,
                        order_book_observed_at_ms=? WHERE paper_trade_id=?""",
                        (quote["bid"], quote["ask"], bid_depth,
                         ask_depth, quote["spread_bps"], stamp, trade_id))
                if tracker.portfolio.enabled:
                    filled_trade = conn.execute("SELECT * FROM paper_trades WHERE paper_trade_id=?", (trade_id,)).fetchone()
                    allocation = allocate(tracker.portfolio, conn, filled_trade, now, prefer_live=True)
                    if getattr(EXECUTION, "book_walk_enabled", False) and allocation.get("status") == "opened":
                        # ``trade`` là dòng đọc trước khi fill, nên vẫn giữ thời điểm
                        # sổ lệnh lúc tín hiệu để kiểm tra độ cũ của depth ladder.
                        walk = apply_book_walk_entry(
                            conn, tracker.portfolio, trade, quote,
                            max_slippage_bps=walk_limit,
                            max_ladder_age_ms=int(EXECUTION.book_walk_max_ladder_age_ms),
                            now_ms=stamp,
                            fresh_ladder_age_ms=int(getattr(EXECUTION, "book_walk_fresh_ladder_age_ms", 2000)),
                        )
                        allocation = {**allocation, "book_walk": walk}
                    elif allocation.get("status") == "opened":
                        # fill-quality-v1: lần vào không đi sổ vẫn ghi khối lượng có vừa touch hay không.
                        record_touch_entry(conn, tracker.portfolio.account_id, trade_id,
                                           ask_qty if side == "LONG" else bid_qty)
                    live_allocations.append(allocation)
                result["filled"] += 1
                continue

            if status not in OPEN_LIKE_STATUSES or trade["fill_time_ms"] is None:
                continue
            price = quote["bid"] if side == "LONG" else quote["ask"]
            exit_touch_qty = _number(quote.get("bid_qty" if side == "LONG" else "ask_qty"))
            entry = float(trade["actual_entry_price"])
            risk = abs(entry - float(trade["stop_loss"]))
            if risk <= 0:
                continue
            active_stop = float(trade["active_stop"] if trade["active_stop"] is not None else trade["stop_loss"])
            pnl_pct = direction * (price - entry) / entry * 100
            cur_r = direction * (price - entry) / risk
            mfe = max(float(trade["mfe_pct"] or 0), pnl_pct, 0)
            mae = max(float(trade["mae_pct"] or 0), -pnl_pct, 0)
            mfe_r = max(float(trade["mfe_r"] or 0), cur_r, 0)
            mae_r = max(float(trade["mae_r"] or 0), -cur_r, 0)
            partial = status == "PARTIAL_OPEN" or trade["partial_time_ms"] is not None
            target1 = float(trade["take_profit_1"])
            target2 = _number(trade["take_profit_2"])
            terminal = None
            target_level = None
            keys = trade.keys()
            version = trade["exit_policy_version"] if "exit_policy_version" in keys else None
            mode = exit_mode(policy.partial_tp_fraction, target2 is not None, version)
            # Risk exits take precedence over profit exits.
            if direction * (price - active_stop) <= 0:
                at_be = bool(trade["break_even_armed"]) and abs(active_stop - entry) < entry * 1e-9
                terminal = ("BREAKEVEN_AFTER_PARTIAL" if partial else "BREAKEVEN") if at_be else ("SL_AFTER_PARTIAL" if partial else "SL")
            elif target2 is not None and direction * (price - target2) >= 0:
                # The status enum keeps "TP1" for any profit target; the level
                # actually reached is stored in exit_target_level.
                terminal, target_level = "TP1", 2
            elif not partial and mode != FULL_AT_TP2 and direction * (price - target1) >= 0:
                if mode == PARTIAL:
                    quantity, rules = position_quantity(conn, tracker.portfolio.account_id, trade_id)
                    sized = plan_partial(policy.partial_tp_fraction, quantity, rules)
                    if sized["mode"] == PARTIAL:
                        conn.execute(
                            """UPDATE paper_trades SET status='PARTIAL_OPEN', partial_time_ms=?,
                               partial_exit_price=?, partial_realized_r=?, active_stop=?, break_even_armed=1,
                               partial_fraction_applied=?, entry_quantity=?, partial_exit_quantity=?,
                               remaining_quantity=?, partial_rounding_reason=?,
                               mfe_pct=?, mae_pct=?, mfe_r=?, mae_r=?, last_evaluated_ms=?, updated_at_ms=?,
                               last_mark_price=? WHERE paper_trade_id=?""",
                            (stamp, price, cur_r, entry, sized["applied_fraction"], sized["entry_quantity"],
                             sized["exit_quantity"], sized["remaining_quantity"], sized["reason"],
                             mfe, mae, mfe_r, mae_r, stamp, now, midpoint, trade_id),
                        )
                        base_qty = open_base_quantity(conn, tracker.portfolio.account_id, trade_id)
                        event("PARTIAL_TP", price, cur_r, **exit_label(
                                  None if base_qty is None else base_qty * sized["applied_fraction"],
                                  exit_touch_qty),
                              exit_quantity=sized["exit_quantity"],
                              remaining_quantity=sized["remaining_quantity"],
                              applied_fraction=sized["applied_fraction"], rounding=sized["reason"])
                        partials += 1
                        continue
                    conn.execute(
                        "UPDATE paper_trades SET entry_quantity=?, partial_rounding_reason=? WHERE paper_trade_id=?",
                        (sized["entry_quantity"], sized["reason"], trade_id),
                    )
                terminal, target_level = "TP1", 1

            if terminal is None:
                holding = (stamp - int(trade["fill_time_ms"])) / timeframe_to_milliseconds(trade["timeframe"])
                if holding >= int(trade["tracking_horizon_bars"]):
                    terminal = "OPEN_EXPIRED_PARTIAL" if partial else "OPEN_EXPIRED"
                elif holding >= policy.time_stop_bars and mfe_r < policy.time_stop_min_mfe_r:
                    terminal = "TIME_STOP_AFTER_PARTIAL" if partial else "TIME_STOP"
            if terminal:
                fraction = applied_fraction(trade) if partial else 0.0
                partial_r = _number(trade["partial_realized_r"])
                if partial_r is None:
                    # Legacy partial fills were recorded in the event log.
                    row = conn.execute("SELECT price FROM paper_trade_events WHERE paper_trade_id=? AND event_type='PARTIAL_TP' ORDER BY event_time_ms LIMIT 1", (trade_id,)).fetchone()
                    partial_r = direction * (float(row["price"]) - entry) / risk if row and row["price"] else float(policy.partial_tp_r)
                gross_r = fraction * partial_r + (1 - fraction) * cur_r
                hours = max(0, stamp - int(trade["fill_time_ms"])) / 3600000
                cfg = tracker.learning_config
                # Bid/ask includes spread; fee/slippage remain explicit costs.
                # Khi giá vào đã đi qua sổ lệnh, trượt giá phía vào đã nằm trong
                # giá trung bình, nên chỉ tính phí cho phía vào.
                partial_price = _number(trade["partial_exit_price"], entry)
                exit_notional_ratio = (fraction * partial_price + (1 - fraction) * price) / entry
                fee_bps, slip_bps = float(cfg.fee_bps_per_side), float(cfg.slippage_bps_per_side)
                entry_walked = ("entry_fill_model" in trade.keys()
                                and trade["entry_fill_model"] == BOOK_WALK_MODEL)
                entry_cost_bps = fee_bps if entry_walked else fee_bps + slip_bps
                cost_pct = (entry_cost_bps + exit_notional_ratio * (fee_bps + slip_bps)) / 100
                def funding_pct(start_ms: int, end_ms: int, trade=trade, side=side) -> float:
                    return tracker.cost_model.funding_cost_pct(max(0, end_ms - start_ms) / 3600000, side=side,
                        funding_rate=trade["funding_rate"], funding_rate_mean=trade["funding_rate_mean"],
                        funding_interval_hours=trade["funding_interval_hours"],
                        next_funding_time_ms=trade["next_funding_time_ms"],
                        entry_time_ms=start_ms, exit_time_ms=end_ms)
                fill_ms = int(trade["fill_time_ms"])
                if remainder_costs_enabled() and fraction > 0:
                    # partial-remainder-v1: after the partial only the remainder pays funding.
                    funding_part = split_funding_pct(funding_pct, fraction, fill_ms,
                                                     _number(trade["partial_time_ms"]), stamp)
                else:
                    funding_part = funding_pct(fill_ms, stamp)
                cost_pct += funding_part
                cost_r = cost_pct / (risk / entry * 100)
                net_r = gross_r - cost_r
                conn.execute(
                    """UPDATE paper_trades SET status=?, exit_time_ms=?, exit_price=?, gross_r=?, cost_r=?, net_r=?,
                       mfe_pct=?, mae_pct=?, mfe_r=?, mae_r=?, last_mark_price=?, last_evaluated_ms=?, updated_at_ms=?,
                       exit_target_level=?, funding_cost_pct=?, terminal_at_ms=?, terminal_known_at_ms=?
                       WHERE paper_trade_id=?""",
                    (terminal, stamp, price, gross_r, cost_r, net_r, mfe, mae, mfe_r, mae_r, midpoint, stamp, now,
                     target_level, funding_part, stamp, max(stamp, now), trade_id),
                )
                base_qty = open_base_quantity(conn, tracker.portfolio.account_id, trade_id)
                event(terminal, price, net_r, gross_r=gross_r, cost_r=cost_r, target_level=target_level,
                      **exit_label(None if base_qty is None else base_qty * (1 - fraction), exit_touch_qty))
                result["exited"] += 1
            else:
                if partial and replay_policy and replay_policy.get("exit_rule") == "trail_after_tp1":
                    # Move only for the next quote and never loosen the active stop.
                    new_stop = price - direction * risk
                    if direction * (new_stop - active_stop) > 0:
                        conn.execute("UPDATE paper_trades SET active_stop=? WHERE paper_trade_id=?",
                                     (new_stop, trade_id))
                conn.execute(
                    """UPDATE paper_trades SET mfe_pct=?, mae_pct=?, mfe_r=?, mae_r=?, last_mark_price=?,
                       last_evaluated_ms=?, updated_at_ms=? WHERE paper_trade_id=?""",
                    (mfe, mae, mfe_r, mae_r, midpoint, stamp, now, trade_id),
                )
        if not (result["filled"] or result["exited"] or partials):
            # R4a/R4c: the step records the equity peak at its clock in its own write
            # transaction; a failed peak write is kept as evidence there, never lost.
            from learning.portfolio.equity import observe_step_equity
            result["equity_peak"] = observe_step_equity(tracker.portfolio, conn, now)
    # R2b: a partial frees margin and pays its fee at its own step, so it syncs too.
    if result["filled"] or result["exited"] or partials:
        # With a fill, exit or partial, the step's last write transaction is sync;
        # the peak goes there (R4c), once.
        result["portfolio"] = tracker.portfolio.sync(observe_at_ms=now)
        result["equity_peak"] = result["portfolio"].pop("equity_peak", None) or {
            "recorded": False, "reason": "portfolio_disabled", "as_of_ms": now}
        report = result["portfolio"]
        if live_allocations and report.get("enabled"):
            report["allocations"].extend(live_allocations)
            for allocation in live_allocations:
                key = allocation["status"]
                if key in report and isinstance(report[key], int):
                    report[key] += 1
        result["transitions"] = tracker.portfolio.enrich_events(transitions)
    if audit is not None:
        audit.after_match(result)
    return result
