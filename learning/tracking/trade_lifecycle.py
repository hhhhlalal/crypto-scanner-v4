"""Mô phỏng causal vòng đời setup retest cho paper/backtest.

Không đặt lệnh thật. Confirmation chỉ được biết ở lúc nến đóng; mọi TP/SL
sau confirmation bắt đầu được xét từ nến kế tiếp để tránh nhìn xuyên nến.
"""

from __future__ import annotations

from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from typing import Any, Dict, Optional, Sequence


def _value(row: Any, key: str, default: Any = None) -> Any:
    try:
        value = row[key]
    except (KeyError, TypeError, IndexError):
        value = getattr(row, key, default)
    return default if value is None else value


def _result(
    status: str,
    *,
    plan_r_multiple: float = 0.0,
    fill_time_ms: Optional[int] = None,
    outcome_time_ms: Optional[int] = None,
    touch_time_ms: Optional[int] = None,
    confirmation_time_ms: Optional[int] = None,
    partial_time_ms: Optional[int] = None,
    actual_entry_price: Optional[float] = None,
    wait_bars: Optional[int] = None,
    holding_bars: Optional[int] = None,
    mfe_pct: float = 0.0,
    mae_pct: float = 0.0,
    mfe_r: float = 0.0,
    mae_r: float = 0.0,
    exit_price: Optional[float] = None,
    current_price: Optional[float] = None,
    active_stop: Optional[float] = None,
    break_even_armed: bool = False,
) -> Dict[str, Any]:
    return {
        "plan_status": status,
        "plan_r_multiple": float(plan_r_multiple),
        "fill_time_ms": fill_time_ms,
        "outcome_time_ms": outcome_time_ms,
        "entry_touch_time_ms": touch_time_ms,
        "confirmation_time_ms": confirmation_time_ms,
        "partial_time_ms": partial_time_ms,
        "actual_entry_price": actual_entry_price,
        "wait_bars": wait_bars,
        "holding_bars": holding_bars,
        "mfe_pct": float(mfe_pct),
        "mae_pct": float(mae_pct),
        "mfe_r": float(mfe_r),
        "mae_r": float(mae_r),
        "exit_price": exit_price,
        "current_price": current_price,
        "active_stop": active_stop,
        "break_even_armed": bool(break_even_armed),
    }


def rejected_break(side, previous, bar, stop):
    """A second closed bar sweeps and recovers the prior extreme without violating the stop."""
    opened, high, low, close = (float(_value(bar, k)) for k in ("open", "high", "low", "close"))
    prior_high, prior_low, prior = (float(_value(previous, k)) for k in ("high", "low", "close"))
    if not (0 < low < high and low <= opened <= high and low <= close <= high
            and 0 < prior_low <= prior <= prior_high):
        return False
    if side == "LONG":
        return (stop < low <= prior_low and close > max(opened, prior)
                and high - close <= (high - low) / 4)
    return (stop > high >= prior_high and close < min(opened, prior)
            and close - low <= (high - low) / 4)


def confirmation_close_ms(bar, interval_ms):
    """The confirmation close is observable one interval after the stored bar open."""
    return int(_value(bar, "event_time_ms")) + interval_ms


def simulate_retest_plan(
    row: Any,
    future: Sequence[Any],
    *,
    interval_ms: int,
    policy: Any,
    observation_complete: bool = True,
    execution: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Đánh giá một plan với confirmation, partial TP, BE và time-stop.

    ``observation_complete=False`` dành cho paper tracker đang chạy: nếu
    chưa đủ số nến để entry/horizon hết hạn, hàm trả trạng thái sống
    ``WAIT_ENTRY``/``WAIT_CONFIRMATION``/``OPEN`` thay vì kết luận sớm. Mặc
    định ``True`` giữ nguyên semantics của backtest/replay lịch sử.
    """
    if not _value(row, "side"):
        return {"plan_status": "NOT_APPLICABLE"}
    if not future:
        return _result("PENDING" if observation_complete else "WAIT_ENTRY")

    side = str(_value(row, "side")).upper()
    direction = 1.0 if side == "LONG" else -1.0 if side == "SHORT" else 0.0
    if not direction:
        return _result("INVALID_PLAN")

    # Field này chỉ được Entry Policy Lab truyền vào. Policy live hiện tại
    # không có field nên mặc định giữ nguyên tuyệt đối quy tắc cũ: nến phải
    # đóng đúng hướng và reclaim/reject qua planned entry (midpoint).
    confirmation_mode = str(
        getattr(policy, "entry_confirmation_mode", "directional_midpoint")
    ).strip().lower()
    if bool(policy.require_retest_confirmation) and confirmation_mode not in {
        "directional_midpoint",
        "directional_zone",
    }:
        return _result("INVALID_PLAN")

    entry_low = float(_value(row, "entry_low"))
    entry_high = float(_value(row, "entry_high"))
    planned_entry = float(
        _value(row, "entry_price", _value(row, "planned_entry"))
    )
    stop = float(_value(row, "stop_loss"))
    target = float(_value(row, "take_profit_1"))
    if entry_low > entry_high:
        entry_low, entry_high = entry_high, entry_low

    expiry = min(len(future), max(1, int(policy.entry_expiry_bars)))
    touch_index: Optional[int] = None
    touch_time_ms: Optional[int] = None
    first_touch_time_ms: Optional[int] = None
    ever_touched = False
    confirmation_index: Optional[int] = None
    confirmation_time_ms: Optional[int] = None
    fill_index: Optional[int] = None
    fill_time_ms: Optional[int] = None
    actual_entry: Optional[float] = None

    # A candle overlapping the decision cannot prove that its high/low
    # occurred AFTER the decision. Count it towards expiry, not as a touch.
    # Legacy records have no eligibility floor. Scalp uses a quote clock.
    eligible_at = int(_value(row, "fill_eligible_at_ms", 0)) if (
        _value(row, "strategy_type") == "WAVE") else 0
    for index in range(expiry):
        bar = future[index]
        open_price = float(_value(bar, "open"))
        high = float(_value(bar, "high"))
        low = float(_value(bar, "low"))
        close = float(_value(bar, "close"))
        bar_time_ms = int(_value(bar, "event_time_ms"))
        if bar_time_ms < eligible_at:
            continue
        if getattr(policy, "cancel_on_break", False) and direction * (close - stop) <= 0:
            return _result("INVALIDATED", outcome_time_ms=bar_time_ms, wait_bars=index+1,
                           touch_time_ms=first_touch_time_ms)
        touches_zone = low <= entry_high and high >= entry_low

        if not bool(policy.require_retest_confirmation):
            if touches_zone and low <= planned_entry <= high:
                touch_index = fill_index = index
                touch_time_ms = fill_time_ms = bar_time_ms
                first_touch_time_ms = bar_time_ms
                ever_touched = True
                actual_entry = planned_entry
                break
            continue

        if touch_index is not None and index - touch_index > int(policy.confirmation_max_bars):
            touch_index = None
            touch_time_ms = None
        if touch_index is None and touches_zone:
            touch_index = index
            touch_time_ms = bar_time_ms
            if first_touch_time_ms is None:
                first_touch_time_ms = bar_time_ms
            ever_touched = True

        if touch_index is None:
            continue
        closes_inside_zone = entry_low <= close <= entry_high
        directional_close = close > open_price if side == "LONG" else close < open_price
        midpoint_reclaimed = (
            close >= planned_entry if side == "LONG" else close <= planned_entry
        )
        # Only the opt-in policy can confirm at a better price after a
        # second, strong rejection. Never use the candle overlapping the decision.
        recovery = (getattr(policy, "policy_version", "") == "rr-adaptive-v1"
                    and not midpoint_reclaimed and closes_inside_zone and touch_index < index
                    and int(_value(future[index-1], "event_time_ms")) == bar_time_ms - interval_ms
                    and rejected_break(side, future[index-1], bar, stop))
        confirms = closes_inside_zone and directional_close and (
            confirmation_mode == "directional_zone" or midpoint_reclaimed or recovery
        )
        if confirms:
            confirmation_index = fill_index = index
            # Confirmation chỉ tồn tại khi nến này đóng.
            confirmation_time_ms = confirmation_close_ms(bar, interval_ms)
            fill_time_ms = confirmation_time_ms
            actual_entry = close
            break

    final_time_ms = int(_value(future[-1], "event_time_ms"))
    if actual_entry is None or fill_index is None:
        entry_window_complete = len(future) >= max(1, int(policy.entry_expiry_bars))
        if not observation_complete and not entry_window_complete:
            return _result(
                "WAIT_CONFIRMATION" if touch_index is not None else "WAIT_ENTRY",
                touch_time_ms=first_touch_time_ms,
                wait_bars=len(future),
                current_price=float(_value(future[-1], "close")),
            )
        status = (
            "NO_CONFIRMATION_EXPIRED"
            if bool(policy.require_retest_confirmation) and ever_touched
            else "NO_FILL_EXPIRED"
        )
        return _result(
            status,
            outcome_time_ms=int(_value(future[expiry - 1], "event_time_ms")),
            touch_time_ms=first_touch_time_ms,
            wait_bars=expiry,
            current_price=float(_value(future[expiry - 1], "close")),
        )

    # Alpha.11 opt-in research path. A confirmation close is observable only
    # at the next bar open. Latency is an additional whole-bar delay; it is
    # never described as a measured millisecond fill. Default paper semantics
    # are unchanged when execution is absent.
    if execution is not None:
        fill_index += 1 + int(execution["latency_bars"])
        if fill_index >= len(future):
            return _result(
                "NO_EXECUTION_EXPIRED" if observation_complete else "WAIT_EXECUTION",
                outcome_time_ms=final_time_ms if observation_complete else None,
                confirmation_time_ms=confirmation_time_ms,
                touch_time_ms=first_touch_time_ms,
            )
        fill_time_ms = int(_value(future[fill_index], "event_time_ms"))
        actual_entry = float(_value(future[fill_index], "open")) * (
            1.0 + direction * float(execution["entry_slippage_bps"]) / 10_000.0
        )
        tick = execution.get("price_tick")
        if tick:
            unit = Decimal(str(tick))
            rounding = ROUND_CEILING if side == "LONG" else ROUND_FLOOR
            actual_entry = float(
                (Decimal(str(actual_entry)) / unit).to_integral_value(rounding=rounding) * unit
            )

    return simulate_position(
        future,
        side=side,
        stop=stop,
        target=target,
        actual_entry=actual_entry,
        fill_index=fill_index,
        fill_time_ms=fill_time_ms,
        first_touch_time_ms=first_touch_time_ms,
        confirmation_time_ms=confirmation_time_ms,
        policy=policy,
        observation_complete=observation_complete,
        execution=execution,
    )


def simulate_position(
    future,
    *,
    side,
    stop,
    target,
    actual_entry,
    fill_index,
    fill_time_ms,
    first_touch_time_ms,
    confirmation_time_ms,
    policy,
    observation_complete=True,
    execution=None,
    open_fill=False,
    management=None,
):
    """Shared single-entry exit engine. Only offline research supplies open_fill or management."""
    direction = 1.0 if side == "LONG" else -1.0
    final_time_ms = int(_value(future[-1], "event_time_ms"))
    risk = abs(actual_entry - stop)
    geometry_ok = (
        stop < actual_entry < target if side == "LONG" else target < actual_entry < stop
    )
    if risk <= 0 or not geometry_ok:
        return _result(
            "EXECUTION_REJECTED" if execution is not None else "INVALID_PLAN",
            fill_time_ms=None if execution is not None else fill_time_ms,
            outcome_time_ms=int(_value(future[fill_index], "event_time_ms")),
            touch_time_ms=first_touch_time_ms,
            confirmation_time_ms=confirmation_time_ms,
            actual_entry_price=actual_entry,
            wait_bars=fill_index + 1,
            current_price=float(_value(future[fill_index], "close")),
        )

    # Research-only policies có thể kiểm định một TP gần hơn theo R. Cấu hình
    # live hiện tại không đặt field này nên target gốc hoàn toàn không đổi.
    target_r_cap = max(0.0, float(getattr(policy, "take_profit_r_cap", 0.0)))
    original_target_r = abs(target - actual_entry) / risk
    if 0 < target_r_cap < original_target_r:
        target = actual_entry + direction * risk * target_r_cap

    target_r = abs(target - actual_entry) / risk
    partial_r = min(float(policy.partial_tp_r), target_r)
    partial_fraction = (
        float(policy.partial_tp_fraction)
        if 0 < float(policy.partial_tp_r) < target_r
        else 0.0
    )
    partial_price = actual_entry + direction * risk * partial_r
    be_trigger_r = float(policy.break_even_trigger_r)
    be_trigger_price = actual_entry + direction * risk * be_trigger_r
    # Only disposable WAVE research policies supply these values.
    be_offset = float(getattr(policy, "be_offset_r", 0.))
    trail = float(getattr(policy, "trail_distance", 0.))
    active_stop = stop
    remaining = 1.0
    realized_r = 0.0
    partial_taken = False
    partial_time_ms: Optional[int] = None
    break_even_armed = False
    mfe_pct = mae_pct = 0.0

    # Confirmed entry nằm ở close nên chỉ kiểm tra path từ nến kế tiếp.
    start_index = fill_index + 1 if bool(policy.require_retest_confirmation) else fill_index
    if execution is not None or open_fill:
        start_index = fill_index
    for index in range(start_index, len(future)):
        bar = future[index]
        high = float(_value(bar, "high"))
        low = float(_value(bar, "low"))
        close = float(_value(bar, "close"))
        bar_time_ms = int(_value(bar, "event_time_ms"))
        holding_bars = max(1, index - fill_index + int(open_fill))

        # A touch fill happens somewhere inside its own bar, so that bar's
        # high/low may predate the fill. On the fill bar only the close is a
        # price known to come after the entry; favourable levels count only
        # when the close is beyond them. Adverse touches still count (worse
        # for us), so the stop stays conservative.
        same_bar_fill = index == fill_index and execution is None and not open_fill
        favorable_price = close if same_bar_fill else (high if side == "LONG" else low)
        adverse_price = low if side == "LONG" else high
        hit_stop = low <= active_stop if side == "LONG" else high >= active_stop
        # In the open-fill experiment a standing TP already executable at
        # the open precedes any later adverse wick on that candle.
        if open_fill and direction * (float(_value(bar, "open")) - target) >= 0:
            hit_stop = False
        if hit_stop:
            stop_fill = active_stop
            if execution is not None or open_fill or index > fill_index:
                # A bar that opens beyond the stop fills there, not at the stop.
                # (The fill bar's open predates the entry, so it is skipped.)
                open_price = float(_value(bar, "open"))
                stop_fill = min(active_stop, open_price) if side == "LONG" else max(active_stop, open_price)
            # The rest of the wick is outside the simulated holding period.
            # Use the fill, not a hard 1R cap: gap losses are observable.
            adverse_price = stop_fill
        # Excursions are diagnostic. Keep the full high/low for the existing
        # stop-first conflict label, but never credit an unobserved post-stop wick.
        hit_target = favorable_price >= target if side == "LONG" else favorable_price <= target
        measured_best = favorable_price
        if hit_stop:
            measured_best = actual_entry if same_bar_fill else open_price
        elif hit_target:
            measured_best = target
            if not same_bar_fill and direction * (float(_value(bar, "open")) - target) >= 0:
                # Already at/past TP on open. The opposite wick occurs after exit.
                adverse_price = target
        favorable_pct = direction * (measured_best - actual_entry) / actual_entry * 100.0
        adverse_pct = direction * (adverse_price - actual_entry) / actual_entry * 100.0
        mfe_pct = max(mfe_pct, favorable_pct)
        mae_pct = min(mae_pct, adverse_pct)
        mfe_r = max(0.0, mfe_pct / 100.0 * actual_entry / risk)
        mae_r = max(0.0, -mae_pct / 100.0 * actual_entry / risk)

        hit_partial = (
            not partial_taken
            and partial_fraction > 0
            and (favorable_price >= partial_price if side == "LONG" else favorable_price <= partial_price)
        )
        hit_be_trigger = (
            not break_even_armed
            and be_trigger_r > 0
            and (favorable_price >= be_trigger_price if side == "LONG" else favorable_price <= be_trigger_price)
        )

        # Không có tick path: nếu cùng nến vừa chạm stop vừa chạm mức lời,
        # luôn xử lý stop trước để không tự tặng backtest một đường giá đẹp.
        if hit_stop:
            stop_r = direction * (stop_fill - actual_entry) / risk
            total_r = realized_r + remaining * stop_r
            if break_even_armed:
                status = "BREAKEVEN_AFTER_PARTIAL" if partial_taken else "BREAKEVEN"
            else:
                status = "SL_AFTER_PARTIAL" if partial_taken else (
                    "SL_CONSERVATIVE" if hit_target else "SL"
                )
            if stop_fill != active_stop and execution is not None:
                status = "SL_GAP_AFTER_PARTIAL" if partial_taken else "SL_GAP"
            return _result(
                status,
                plan_r_multiple=total_r,
                fill_time_ms=fill_time_ms,
                outcome_time_ms=bar_time_ms,
                touch_time_ms=first_touch_time_ms,
                confirmation_time_ms=confirmation_time_ms,
                partial_time_ms=partial_time_ms,
                actual_entry_price=actual_entry,
                wait_bars=fill_index + 1,
                holding_bars=holding_bars,
                mfe_pct=mfe_pct,
                mae_pct=mae_pct,
                mfe_r=mfe_r,
                mae_r=mae_r,
                exit_price=stop_fill,
                current_price=close,
                active_stop=active_stop,
                break_even_armed=break_even_armed,
            )

        if hit_target:
            if not partial_taken and partial_fraction > 0:
                realized_r += partial_fraction * partial_r
                remaining -= partial_fraction
                partial_taken = True
                partial_time_ms = bar_time_ms
            total_r = realized_r + remaining * target_r
            return _result(
                "TP1",
                plan_r_multiple=total_r,
                fill_time_ms=fill_time_ms,
                outcome_time_ms=bar_time_ms,
                touch_time_ms=first_touch_time_ms,
                confirmation_time_ms=confirmation_time_ms,
                partial_time_ms=partial_time_ms,
                actual_entry_price=actual_entry,
                wait_bars=fill_index + 1,
                holding_bars=holding_bars,
                mfe_pct=mfe_pct,
                mae_pct=mae_pct,
                mfe_r=mfe_r,
                mae_r=mae_r,
                exit_price=target,
                current_price=close,
                active_stop=active_stop,
                break_even_armed=break_even_armed,
            )

        if hit_partial:
            realized_r += partial_fraction * partial_r
            remaining -= partial_fraction
            partial_taken = True
            partial_time_ms = bar_time_ms
        # Break-even chỉ có hiệu lực từ nến kế tiếp.
        if getattr(policy, "be_after_partial", False) and not partial_taken:
            hit_be_trigger = False
        if hit_be_trigger and (not be_offset or direction * (close - actual_entry) >= risk * be_offset):
            break_even_armed = True
            active_stop = actual_entry + direction * risk * be_offset
            trace = getattr(policy, "research_stop_trace", None)
            if trace is not None:
                trace["be_bar_ms"] = bar_time_ms
        # Frozen entry ATR. The just-completed bar cannot hit its own new stop.
        if trail > 0 and mfe_r >= 1.2:
            candidate = min(mfe_r * risk - trail, direction * (close - actual_entry))
            if candidate > direction * (active_stop - actual_entry):
                active_stop = actual_entry + direction * candidate
                break_even_armed = candidate >= 0.

        if management is not None:
            active_stop, exit_early = management.step(
                bar,
                active_stop,
                actual_entry,
                direction,
                partial_taken,
                mfe_r,
            )
            break_even_armed = break_even_armed or direction * (active_stop - actual_entry) >= 0
            # A closed-bar invalidation cannot execute retroactively at that close.
            time_exit = holding_bars >= int(policy.time_stop_bars) and mfe_r < float(
                policy.time_stop_min_mfe_r
            )
            if exit_early and not time_exit and index + 1 < len(future):
                following = future[index + 1]
                price = float(_value(following, "open"))
                if direction * (price - target) >= 0:
                    continue  # Standing TP fills at the following open.
                gap = direction * (price - active_stop) <= 0
                exit_status = "SL" if gap else "TIME_STOP"
                if partial_taken:
                    exit_status += "_AFTER_PARTIAL"
                move = direction * (price - actual_entry) / risk
                change_pct = move * risk / actual_entry * 100
                mfe_pct, mae_pct = max(mfe_pct, change_pct), min(mae_pct, change_pct)
                result = _result(
                    exit_status,
                    plan_r_multiple=realized_r + remaining * move,
                    fill_time_ms=fill_time_ms,
                    outcome_time_ms=int(_value(following, "event_time_ms")),
                    touch_time_ms=first_touch_time_ms,
                    confirmation_time_ms=confirmation_time_ms,
                    partial_time_ms=partial_time_ms,
                    actual_entry_price=actual_entry,
                    wait_bars=fill_index + 1,
                    holding_bars=holding_bars,
                    mfe_pct=mfe_pct,
                    mae_pct=mae_pct,
                    mfe_r=max(mfe_r, move),
                    mae_r=max(mae_r, -move),
                    exit_price=price,
                    current_price=price,
                    active_stop=active_stop,
                    break_even_armed=break_even_armed,
                )
                result["exit_reason"] = "gap_through_stop" if gap else "structure_failed"
                return result

        if (
            holding_bars >= int(policy.time_stop_bars)
            and mfe_r < float(policy.time_stop_min_mfe_r)
        ):
            close_r = direction * (close - actual_entry) / risk
            total_r = realized_r + remaining * close_r
            return _result(
                "TIME_STOP_AFTER_PARTIAL" if partial_taken else "TIME_STOP",
                plan_r_multiple=total_r,
                fill_time_ms=fill_time_ms,
                outcome_time_ms=bar_time_ms,
                touch_time_ms=first_touch_time_ms,
                confirmation_time_ms=confirmation_time_ms,
                partial_time_ms=partial_time_ms,
                actual_entry_price=actual_entry,
                wait_bars=fill_index + 1,
                holding_bars=holding_bars,
                mfe_pct=mfe_pct,
                mae_pct=mae_pct,
                mfe_r=mfe_r,
                mae_r=mae_r,
                exit_price=close,
                current_price=close,
                active_stop=active_stop,
                break_even_armed=break_even_armed,
            )

    final_close = float(_value(future[-1], "close"))
    close_r = direction * (final_close - actual_entry) / risk
    total_r = realized_r + remaining * close_r
    if not observation_complete:
        return _result(
            "PARTIAL_OPEN" if partial_taken else "OPEN",
            plan_r_multiple=total_r,
            fill_time_ms=fill_time_ms,
            touch_time_ms=first_touch_time_ms,
            confirmation_time_ms=confirmation_time_ms,
            partial_time_ms=partial_time_ms,
            actual_entry_price=actual_entry,
            wait_bars=fill_index + 1,
            holding_bars=max(0, len(future) - fill_index - 1),
            mfe_pct=mfe_pct,
            mae_pct=mae_pct,
            mfe_r=(mfe_pct / 100.0 * actual_entry / risk) if risk > 0 else 0.0,
            mae_r=(-mae_pct / 100.0 * actual_entry / risk) if risk > 0 else 0.0,
            current_price=final_close,
            active_stop=active_stop,
            break_even_armed=break_even_armed,
        )
    return _result(
        "OPEN_EXPIRED_PARTIAL" if partial_taken else "OPEN_EXPIRED",
        plan_r_multiple=total_r,
        fill_time_ms=fill_time_ms,
        outcome_time_ms=final_time_ms,
        touch_time_ms=first_touch_time_ms,
        confirmation_time_ms=confirmation_time_ms,
        partial_time_ms=partial_time_ms,
        actual_entry_price=actual_entry,
        wait_bars=fill_index + 1,
        holding_bars=max(1, len(future) - fill_index - 1 + int(open_fill)),
        mfe_pct=mfe_pct,
        mae_pct=mae_pct,
        mfe_r=(mfe_pct / 100.0 * actual_entry / risk) if risk > 0 else 0.0,
        mae_r=(-mae_pct / 100.0 * actual_entry / risk) if risk > 0 else 0.0,
        exit_price=final_close,
        current_price=final_close,
        active_stop=active_stop,
        break_even_armed=break_even_armed,
    )
