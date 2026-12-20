"""Setup registration logic — extracted from PaperTradeTracker.

Registers new swing and scalp setups into paper_trades, with deduplication,
active-position limits and idempotent event emission.
"""

from __future__ import annotations

import json
from collections import Counter
from typing import Any, Dict, Iterable, List, Optional

from config.base import ADAPTIVE_EXIT_POLICIES
from config import LEARNING, PAPER_TRACKER, TRADE_LIFECYCLE
from learning.tracking.helpers import (
    ACTIVE_STATUSES,
    _now_ms,
    _number,
)
from learning.regime import classify_regime
from learning.capture import paper_observer
from learning.execution.partial_exit import PARTIAL_EXIT_POLICY_VERSION, stored_fraction
from learning.tracking import rr_capture, signal_clock
from learning.wave import entry as wave_entry, health as wave_health


def register_setups(
    tracker: Any,
    *,
    exchange: str,
    setups: Iterable[Any],
    scan_ms: Optional[int] = None,
    rr_candidates: Optional[Iterable[Any]] = None,
    ta_by_symbol: Dict[str, Any],
    strategy_version: str,
    timeframe: Optional[str] = None,
    universe: Optional[Dict[str, Any]] = None,
    server_clock: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Đăng ký setup mới; lặp scan/restart không tạo bản ghi trùng."""
    counters = Counter()
    new_setups: List[Dict[str, Any]] = []
    if not bool(tracker.config.enabled):
        return {"disabled": 1, "registered": 0, "new_setups": []}

    selected_timeframe = str(timeframe or tracker.config.timeframe).lower()
    now_ms = _now_ms()
    active_placeholders = ",".join("?" for _ in ACTIVE_STATUSES)
    # P0.7 decision-funnel-v1: every swing setup handed over gets one row.
    from config.execution import EXECUTION
    trading_mode = str(getattr(EXECUTION, "trading_mode", "UNKNOWN"))
    policy_version = str(tracker.policy.policy_version)
    decisions: List[Dict[str, Any]] = []
    health = None
    warnings = Counter()

    def decide(index: int, symbol: str, side: Optional[str], feature_ms: Any, outcome: str,
               reason: Optional[str], trade_id: Optional[str] = None) -> None:
        feature = int(feature_ms) if feature_ms is not None else None
        clock_status, age = signal_clock.classify(feature, now_ms)
        decisions.append(dict(
            intent_id=trade_id or f"unusable_swing_{exchange}_{symbol.replace('/', '_')}_{now_ms}_{index}",
            signal_decided_at_ms=now_ms, exchange=exchange, symbol=symbol, side=side,
            strategy_version=str(strategy_version), policy_version=policy_version,
            trading_mode=trading_mode, feature_available_at_ms=feature, signal_age_ms=age,
            clock_status=clock_status, outcome=outcome, reason=reason,
            paper_trade_id=trade_id if outcome in ("registered", "duplicate") else None,
            strategy_type="SWING", source="scanner",
            **signal_clock.swing_clock(ta_result, bundle, selected_timeframe, now_ms)))

    setups = list(setups)
    for index, score in enumerate(setups):
        plan = getattr(score, "trade_plan", None)
        symbol = str(getattr(score, "symbol", "")).upper()
        ta_result = ta_by_symbol.get(getattr(score, "symbol", symbol))
        bundle = tracker._universe_bundle(universe, symbol) if symbol else None
        if plan is None or not symbol or ta_result is None:
            counters["invalid"] += 1
            decide(index, symbol, None, None, "invalid", "missing_plan_symbol_or_ta")
            continue

        side = str(getattr(plan, "side", "")).upper()
        signal_time_ms = _number(getattr(ta_result, "as_of_ms", None))
        entry_low = _number(getattr(plan, "entry_low", None))
        entry_high = _number(getattr(plan, "entry_high", None))
        planned_entry = _number(getattr(plan, "entry", None))
        stop = _number(getattr(plan, "stop_loss", None))
        target_1 = _number(getattr(plan, "take_profit_1", None))
        target_2 = _number(getattr(plan, "take_profit_2", None))
        required = (signal_time_ms, entry_low, entry_high, planned_entry, stop, target_1)
        if side not in {"LONG", "SHORT"} or any(value is None for value in required):
            counters["invalid"] += 1
            decide(index, symbol, side or None, signal_time_ms, "invalid", "missing_side_or_prices")
            continue

        if entry_low > entry_high:
            entry_low, entry_high = entry_high, entry_low
        if not (
            entry_low <= planned_entry <= entry_high
            and tracker._valid_geometry(side, planned_entry, stop, target_1)
        ):
            counters["invalid"] += 1
            decide(index, symbol, side, signal_time_ms, "invalid", "invalid_geometry")
            continue

        trade_id = tracker._trade_id(
            exchange,
            symbol,
            selected_timeframe,
            int(signal_time_ms),
            strategy_version,
            str(tracker.policy.policy_version),
            side,
        )
        partial_r = float(tracker.policy.partial_tp_r)
        atr = _number(getattr(plan, "atr", None))
        if atr is None:
            atr = _number(getattr(ta_result, "atr_primary", None))
        if getattr(tracker.policy, "min_net_risk_reward", 0.) > 0:
            from learning.execution.rr_guard import wave_width_rejection
            rejection = wave_width_rejection(entry_low, entry_high, atr, getattr(tracker.policy, "wave_min_zone_atr", 0.))
            if rejection:
                outcome = "rejected_width" if rejection == "zone_too_narrow" else "invalid_atr"
                counters[outcome] += 1
                decide(index, symbol, side, signal_time_ms, outcome, rejection, trade_id)
                continue
        if tracker.policy.policy_version in ADAPTIVE_EXIT_POLICIES:
            trigger = _number(getattr(plan, "effective_partial_r", None))
            if trigger is None or trigger < partial_r:
                counters["invalid"] += 1
                decide(index, symbol, side, signal_time_ms, "invalid", "missing_adaptive_threshold")
                continue
            partial_r = trigger
        safe_features = {
            key: value
            for key, raw in dict(getattr(score, "setup_features", {}) or getattr(score, "ml_features", {}) or {}).items()
            if (value := _number(raw)) is not None
        }
        regime = classify_regime(safe_features, side=side).storage_values()
        # Scanner bundles have a frozen cutoff. Untimed historical inputs keep
        # their original lifecycle; never retrofit existing positions.
        decided_ms = now_ms if getattr(bundle, "as_of_ms", None) is not None else None
        max_leverage = _number(getattr(score, "max_leverage", None))
        if max_leverage is None and bundle is not None:
            max_leverage = _number(getattr(bundle, "max_leverage", None))
        liquidity = getattr(score, "liquidity", None)
        execution_rules = dict(
            getattr(bundle, "execution_rules", {}) or {}
        ) if bundle is not None else {}

        with tracker.store._connect() as conn:
            if conn.execute(
                "SELECT 1 FROM paper_trades WHERE paper_trade_id=?", (trade_id,)
            ).fetchone():
                counters["duplicate"] += 1
                decide(index, symbol, side, signal_time_ms, "duplicate", "same_intent", trade_id)
                continue

            active_count = conn.execute(
                f"""
                SELECT COUNT(*) AS n FROM paper_trades
                WHERE exchange=? AND symbol=? AND status IN ({active_placeholders})
                """,
                (exchange, symbol, *sorted(ACTIVE_STATUSES)),
            ).fetchone()["n"]
            if int(active_count) >= int(tracker.config.max_active_per_symbol):
                counters["blocked_active"] += 1
                decide(index, symbol, side, signal_time_ms, "blocked_active",
                       "max_active_per_symbol", trade_id)
                if paper_observer.enabled():
                    try:
                        decisions[-1]["blocking_ids"] = [r[0] for r in conn.execute(
                            f"SELECT paper_trade_id FROM paper_trades WHERE exchange=? AND symbol=? "
                            f"AND status IN ({active_placeholders}) ORDER BY paper_trade_id",
                            (exchange, symbol, *sorted(ACTIVE_STATUSES)))]
                    except Exception:
                        paper_observer.losses["blocking_ids"] += 1
                continue

            context_json = None
            if decided_ms is not None:
                if health is None:
                    health = wave_health.account_state(conn, tracker)
                checks = wave_health.evidence(
                    health, server_clock, bundle, selected_timeframe, int(signal_time_ms), decided_ms
                )
                warnings.update(checks["shadow_blocks"])
                from learning.wave.optimizer.entry import freeze_levels
                from scoring.direction_shadow import observe_direction
                context_json = json.dumps({
                    "grade_experiment_v1": wave_entry.cohort_choices(
                        getattr(score, "setup_grade", None), regime.get("market_regime")),
                    "direction_shadow": observe_direction(score, ta_result),
                    "optimizer": freeze_levels(ta_result, bundle, plan, int(signal_time_ms), selected_timeframe),
                    **wave_entry.context(ta_result, ta_by_symbol, selected_timeframe, int(signal_time_ms)),
                    **checks,
                }, sort_keys=True)
            conn.execute(
                """
                INSERT INTO paper_trades(
                    paper_trade_id, exchange, symbol, timeframe, signal_time_ms,
                    strategy_version, policy_version, tracking_horizon_bars,
                    require_retest_confirmation, entry_expiry_bars,
                    confirmation_max_bars, partial_tp_r, partial_tp_fraction,
                    break_even_trigger_r, time_stop_bars, time_stop_min_mfe_r,
                    side, entry_low, entry_high, planned_entry, stop_loss,
                    take_profit_1, take_profit_2, current_price_at_signal,
                    atr_at_signal, setup_score, setup_grade, total_score, verdict,
                    feature_json, regime_version, market_regime,
                    trend_regime, volatility_regime, regime_quality,
                    funding_rate, funding_rate_mean,
                    funding_interval_hours, next_funding_time_ms,
                    mark_index_basis_pct, funding_cost_pct, funding_adjusted_rr1,
                    decision_snapshot_version, decision_funding_cost_pct, decision_spread_bps,
                    decision_bid_depth, decision_ask_depth,
                    max_leverage_at_signal, best_bid_at_signal,
                    best_ask_at_signal, spread_bps_at_signal,
                    order_book_observed_at_ms, bid_depth_notional_at_signal,
                    ask_depth_notional_at_signal,
                    order_book_imbalance_at_signal,
                    order_book_imbalance_common_at_signal, depth_ladder_json,
                    liquidity_persistence_json, exchange_rules_json,
                    economic_target_version, economic_model_run_id,
                    economic_fill_probability, economic_profit_probability,
                    economic_expected_net_r, economic_prediction_mode,
                    status, active_stop, exit_policy_version,
                    created_at_ms, updated_at_ms, feature_available_at_ms,
                    signal_decided_at_ms, fill_eligible_at_ms, wave_context_json
                ) VALUES (
                    :paper_trade_id, :exchange, :symbol, :timeframe,
                    :signal_time_ms, :strategy_version, :policy_version,
                    :tracking_horizon_bars, :require_retest_confirmation,
                    :entry_expiry_bars, :confirmation_max_bars, :partial_tp_r,
                    :partial_tp_fraction, :break_even_trigger_r,
                    :time_stop_bars, :time_stop_min_mfe_r, :side, :entry_low,
                    :entry_high, :planned_entry, :stop_loss, :take_profit_1,
                    :take_profit_2, :current_price_at_signal, :atr_at_signal,
                    :setup_score, :setup_grade, :total_score, :verdict,
                    :feature_json, :regime_version, :market_regime,
                    :trend_regime, :volatility_regime, :regime_quality,
                    :funding_rate, :funding_rate_mean,
                    :funding_interval_hours, :next_funding_time_ms,
                    :mark_index_basis_pct, :funding_cost_pct,
                    :funding_adjusted_rr1, 1, :funding_cost_pct, :spread_bps_at_signal,
                    :bid_depth_notional_at_signal, :ask_depth_notional_at_signal,
                    :max_leverage_at_signal,
                    :best_bid_at_signal, :best_ask_at_signal,
                    :spread_bps_at_signal, :order_book_observed_at_ms,
                    :bid_depth_notional_at_signal,
                    :ask_depth_notional_at_signal,
                    :order_book_imbalance_at_signal,
                    :order_book_imbalance_common_at_signal, :depth_ladder_json,
                    :liquidity_persistence_json, :exchange_rules_json,
                    :economic_target_version, :economic_model_run_id,
                    :economic_fill_probability, :economic_profit_probability,
                    :economic_expected_net_r, :economic_prediction_mode,
                    'WAIT_ENTRY', :active_stop, :exit_policy_version,
                    :created_at_ms, :updated_at_ms, :signal_time_ms,
                    :decided_ms, :decided_ms, :wave_context_json
                )
                """,
                {
                    "paper_trade_id": trade_id,
                    "exchange": exchange,
                    "symbol": symbol,
                    "timeframe": selected_timeframe,
                    "signal_time_ms": int(signal_time_ms),
                    "strategy_version": strategy_version,
                    "policy_version": str(tracker.policy.policy_version),
                    "tracking_horizon_bars": int(tracker.config.horizon_bars),
                    "require_retest_confirmation": int(
                        bool(tracker.policy.require_retest_confirmation)
                    ),
                    "entry_expiry_bars": int(tracker.policy.entry_expiry_bars),
                    "confirmation_max_bars": int(tracker.policy.confirmation_max_bars),
                    "partial_tp_r": partial_r,
                    "partial_tp_fraction": stored_fraction(tracker.policy.partial_tp_fraction),
                    "exit_policy_version": PARTIAL_EXIT_POLICY_VERSION,
                    "break_even_trigger_r": float(tracker.policy.break_even_trigger_r),
                    "time_stop_bars": int(tracker.policy.time_stop_bars),
                    "time_stop_min_mfe_r": float(tracker.policy.time_stop_min_mfe_r),
                    "side": side,
                    "entry_low": entry_low,
                    "entry_high": entry_high,
                    "planned_entry": planned_entry,
                    "stop_loss": stop,
                    "take_profit_1": target_1,
                    "take_profit_2": target_2,
                    "current_price_at_signal": _number(
                        getattr(plan, "current_price", None),
                        _number(getattr(ta_result, "last_close", None)),
                    ),
                    "atr_at_signal": atr,
                    "setup_score": _number(getattr(score, "setup_score", None)),
                    "setup_grade": str(getattr(score, "setup_grade", "") or ""),
                    "total_score": _number(getattr(score, "total_score", None)),
                    "verdict": str(getattr(score, "verdict", "") or ""),
                    "feature_json": json.dumps(
                        safe_features, sort_keys=True, separators=(",", ":")
                    ),
                    **regime,
                    "funding_rate": _number(getattr(score, "funding_rate", None)),
                    "funding_rate_mean": _number(
                        getattr(score, "funding_rate_mean", None)
                    ),
                    "funding_interval_hours": _number(
                        getattr(score, "funding_interval_hours", None)
                    ),
                    "next_funding_time_ms": _number(
                        getattr(score, "next_funding_time_ms", None)
                    ),
                    "mark_index_basis_pct": _number(
                        getattr(score, "mark_index_basis_pct", None)
                    ),
                    "funding_cost_pct": _number(
                        getattr(plan, "funding_cost_pct", None)
                    ),
                    "funding_adjusted_rr1": _number(
                        getattr(plan, "funding_adjusted_rr1", None)
                    ),
                    "max_leverage_at_signal": max_leverage,
                    "best_bid_at_signal": _number(
                        getattr(liquidity, "best_bid", None)
                    ),
                    "best_ask_at_signal": _number(
                        getattr(liquidity, "best_ask", None)
                    ),
                    "spread_bps_at_signal": _number(
                        getattr(liquidity, "spread_bps", None)
                    ),
                    "order_book_observed_at_ms": _number(
                        getattr(liquidity, "observed_at_ms", None)
                    ),
                    "bid_depth_notional_at_signal": _number(
                        getattr(liquidity, "bid_notional", None)
                    ),
                    "ask_depth_notional_at_signal": _number(
                        getattr(liquidity, "ask_notional", None)
                    ),
                    "order_book_imbalance_at_signal": _number(
                        getattr(liquidity, "imbalance", None)
                    ),
                    "order_book_imbalance_common_at_signal": _number(
                        getattr(liquidity, "imbalance_common_range", None)
                    ),
                    "depth_ladder_json": json.dumps(
                        dict(getattr(liquidity, "depth_ladder", {}) or {}),
                        sort_keys=True,
                        separators=(",", ":"),
                    ),
                    "liquidity_persistence_json": json.dumps(
                        dict(getattr(liquidity, "persistence", {}) or {}),
                        sort_keys=True,
                        separators=(",", ":"),
                    ),
                    "exchange_rules_json": json.dumps(
                        execution_rules, sort_keys=True, separators=(",", ":")
                    ),
                    "economic_target_version": str(
                        getattr(score, "economic_target_version", "") or ""
                    ) or None,
                    "economic_model_run_id": str(
                        getattr(score, "economic_model_run_id", "") or ""
                    ) or None,
                    "economic_fill_probability": _number(
                        getattr(score, "economic_fill_probability", None)
                    ),
                    "economic_profit_probability": _number(
                        getattr(score, "economic_profit_probability", None)
                    ),
                    "economic_expected_net_r": _number(
                        getattr(score, "economic_expected_net_r", None)
                    ),
                    "economic_prediction_mode": str(
                        getattr(score, "economic_prediction_mode", "") or ""
                    ) or None,
                    "active_stop": stop,
                    "decided_ms": decided_ms,
                    "wave_context_json": context_json,
                    "created_at_ms": now_ms,
                    "updated_at_ms": now_ms,
                },
            )
            tracker._insert_event(
                conn,
                trade_id,
                "SIGNAL_CREATED",
                int(signal_time_ms),
                price=planned_entry,
                metadata={
                    "side": side,
                    "entry_low": entry_low,
                    "entry_high": entry_high,
                    "stop_loss": stop,
                    "take_profit_1": target_1,
                    "take_profit_2": target_2,
                    "max_leverage_at_signal": max_leverage,
                    "spread_bps_at_signal": _number(
                        getattr(liquidity, "spread_bps", None)
                    ),
                    "economic_shadow": {
                        "fill_probability": _number(
                            getattr(score, "economic_fill_probability", None)
                        ),
                        "profit_probability": _number(
                            getattr(score, "economic_profit_probability", None)
                        ),
                        "expected_net_r": _number(
                            getattr(score, "economic_expected_net_r", None)
                        ),
                        "model_run_id": getattr(
                            score, "economic_model_run_id", None
                        ),
                    },
                    "regime_snapshot": regime,
                    "exchange_rules": execution_rules,
                },
            )
            counters["registered"] += 1
            decide(index, symbol, side, signal_time_ms, "registered", None, trade_id)
            new_setups.append({
                "event_type": "SIGNAL_CREATED",
                "paper_trade_id": trade_id,
                "event_time_ms": int(signal_time_ms),
                "symbol": symbol,
                "side": side,
                "previous_status": None,
                "status": "WAIT_ENTRY",
                "price": planned_entry,
                "current_price": _number(getattr(plan, "current_price", None)),
                "planned_entry": planned_entry,
                "entry_low": entry_low,
                "entry_high": entry_high,
                "actual_entry_price": None,
                "stop_loss": stop,
                "take_profit_1": target_1,
                "max_leverage_at_signal": max_leverage,
                "market_regime": regime["market_regime"],
                "trend_regime": regime["trend_regime"],
                "volatility_regime": regime["volatility_regime"],
                "gross_r": None,
                "net_r": None,
            })

    candidates = setups if rr_candidates is None else list(rr_candidates)
    with tracker.store._connect() as conn:
        for row in decisions:
            signal_clock.log_decision(conn, **row)
        rr_stats = rr_capture.wave(conn, tracker, candidates, ta_by_symbol, decisions, exchange,
                                   selected_timeframe, strategy_version, now_ms, universe)
    if paper_observer.enabled():
        paper_observer.wave(tracker, candidates, ta_by_symbol, decisions, exchange, selected_timeframe,
                            strategy_version, now_ms, universe, scan_ms)

    return {
        "rr_capture": rr_stats,
        "rejected_width": int(counters["rejected_width"]),
        "invalid_atr": int(counters["invalid_atr"]),
        "registered": int(counters["registered"]),
        "shadow_health_blocks": dict(warnings),
        "registered_bar_status": dict(Counter(
            row["swing_bar_status"] for row in decisions if row["outcome"] == "registered"
        )),
        "duplicate": int(counters["duplicate"]),
        "blocked_active": int(counters["blocked_active"]),
        "invalid": int(counters["invalid"]),
        "new_setups": new_setups,
    }


def register_scalp_setups(
    tracker: Any,
    *,
    exchange: str,
    scalp_signals: Iterable[Any],
    ta_by_symbol: Optional[Dict[str, Any]] = None,
    strategy_version: Optional[str] = None,
    now_ms: Optional[int] = None,
    universe: Optional[Dict[str, Any]] = None,
    flow_snapshots: Optional[Dict[str, Any]] = None,
    replay_metadata: Optional[Dict[str, Any]] = None,
    order_latency_ms: int = 0,
    replay_exit_rule: Optional[str] = None,
    source: str = "scanner",
    ranked_out: Optional[Iterable[Any]] = None,
) -> Dict[str, Any]:
    """Đăng ký tín hiệu Scalp chuyên gia vào paper_trades để tự động theo dõi và khớp lệnh.

    ``ranked_out`` là các tín hiệu bị cắt khỏi top N trước khi đến đây, dạng
    ``(rank, ranked_count, signal)``: chúng được ghi vào nhật ký quyết định với
    outcome ``ranked_out`` và không được đăng ký.
    """
    counters = Counter()
    new_setups: List[Dict[str, Any]] = []
    if not bool(tracker.config.enabled):
        return {"disabled": 1, "registered": 0, "new_setups": []}

    strategy_ver = str(strategy_version or "scalp-single-entry-v1")
    now = int(now_ms if now_ms is not None else _now_ms())
    decisions: List[Dict[str, Any]] = []
    from config.execution import EXECUTION
    trading_mode = str(getattr(EXECUTION, "trading_mode", "UNKNOWN"))

    def unusable(index: int, sig: Any, reason: str) -> None:
        symbol = str(getattr(sig, "symbol", "") or "").upper()
        decisions.append(dict(
            intent_id=f"unusable_{exchange}_{symbol.replace('/', '_')}_{now}_{index}",
            signal_decided_at_ms=now, exchange=exchange, symbol=symbol, side=None,
            strategy_version=strategy_ver, policy_version=str(tracker.policy.policy_version),
            trading_mode=trading_mode, feature_available_at_ms=None, signal_age_ms=None,
            clock_status="missing", outcome="invalid", reason=reason, source=source))
    active_placeholders = ",".join("?" for _ in ACTIVE_STATUSES)
    ta_map = ta_by_symbol or {}

    for index, sig in enumerate(scalp_signals):
        if not getattr(sig, "ripple_confirmed", False):
            counters["invalid"] += 1
            unusable(index, sig, "ripple_not_confirmed")
            continue
        plan = getattr(sig, "trade_plan", None)
        symbol = str(getattr(sig, "symbol", "")).upper()
        ta_result = ta_map.get(symbol)
        if plan is None or not symbol:
            counters["invalid"] += 1
            unusable(index, sig, "missing_plan_or_symbol")
            continue

        side = str(getattr(plan, "side", "")).upper()
        feature_ms = _number(getattr(ta_result, "as_of_ms", None))
        feature_ms = int(feature_ms) if feature_ms is not None else None
        # Without a feature clock the decision time stands in, as before; the
        # decision log marks it as missing rather than calling it fresh.
        signal_time_ms = feature_ms if feature_ms is not None else now
        clock_status, signal_age_ms = signal_clock.classify(feature_ms, now)
        trade_id = signal_clock.intent_id(exchange, symbol, side, signal_time_ms, strategy_ver,
                                          str(tracker.policy.policy_version))
        decision = dict(intent_id=trade_id, signal_decided_at_ms=now, exchange=exchange,
                        symbol=symbol, side=side, strategy_version=strategy_ver,
                        policy_version=str(tracker.policy.policy_version),
                        trading_mode=trading_mode,
                        feature_available_at_ms=feature_ms, signal_age_ms=signal_age_ms,
                        clock_status=clock_status, source=source,
                        fine_data_cutoff_ms=signal_clock.data_cutoff(sig),
                        **signal_clock.fine_clock(sig, now))
        planned_entry = float(getattr(plan, "entry", 0.0))
        stop = float(getattr(plan, "stop_loss", 0.0))
        target_1 = float(getattr(plan, "take_profit", 0.0))
        target_2 = float(getattr(plan, "take_profit_2", 0.0)) if getattr(plan, "take_profit_2", None) else None
        entry_low = float(getattr(plan, "entry_low", planned_entry * 0.999) or planned_entry * 0.999)
        entry_high = float(getattr(plan, "entry_high", planned_entry * 1.001) or planned_entry * 1.001)
        if entry_low > entry_high:
            entry_low, entry_high = entry_high, entry_low

        if not tracker._valid_geometry(side, planned_entry, stop, target_1):
            counters["invalid"] += 1
            decisions.append({**decision, "outcome": "invalid", "reason": "invalid_geometry"})
            continue

        # rr-guard-v1: như setup swing, mọi giá khớp trong vùng phải đạt R:R
        # ròng tối thiểu sau phí hai chiều. Stop scalp hẹp làm phí chiếm phần
        # lớn 1R, nên vùng được thu hẹp hoặc tín hiệu bị từ chối.
        min_rr = float(getattr(tracker.policy, "min_net_risk_reward", 0.0) or 0.0)
        bundle = tracker._universe_bundle(universe, symbol)
        evidence = dict(getattr(sig, "entry_evidence", None) or {})
        quote = replay_metadata if replay_metadata is not None else {
            key: getattr(bundle, key, None) for key in (
                "funding_rate", "funding_rate_mean", "funding_interval_hours", "next_funding_time_ms")
        }
        reserve = None
        decision["rr_snapshot"] = {
            "original": (entry_low, entry_high, planned_entry), "signal_time_ms": signal_time_ms,
            "stop_loss": stop, "take_profit_1": target_1, "take_profit_2": target_2,
            "minimum": min_rr, "order_latency_ms": order_latency_ms, "age_ms": signal_age_ms,
            "rules": getattr(bundle, "execution_rules", None), "entry_evidence": evidence,
            "fee": tracker.learning_config.fee_bps_per_side,
            "slippage": tracker.learning_config.slippage_bps_per_side,
            "exit_rule": replay_exit_rule or "registered", "decision_spread_bps": quote.get("spread_bps"),
            "book": {k: quote.get(k) for k in ("best_bid", "best_ask", "bid_depth_notional",
                                               "ask_depth_notional", "observed_at_ms")},
        }
        if min_rr > 0:
            from learning.execution import rr_guard, scalp_prices

            costs = tracker.learning_config
            evidence["minimum"] = min_rr
            reserve = scalp_prices.funding_budget(costs, side, quote, now)
            decision["rr_snapshot"]["decision_funding_cost_pct"] = reserve
            raw_tick = (getattr(bundle, "execution_rules", None) or {}).get("price_tick")
            tick = _number(raw_tick)
            if raw_tick is not None and (tick is None or tick <= 0):
                counters["invalid"] += 1
                decisions.append({**decision, "outcome": "invalid", "reason": "invalid_price_tick"})
                continue
            # The preview may already be clipped to a single executable tick.
            # Recheck the proposed geometry with decision-time costs, never
            # accept a preview that failed its structure or tick checks.
            raw = evidence.get("original", (entry_low, entry_high, planned_entry))
            if not (isinstance(raw, (list, tuple)) and len(raw) == 3
                    and all(_number(value) is not None for value in raw)):
                counters["invalid"] += 1
                decisions.append({**decision, "outcome": "invalid", "reason": "invalid_original_zone"})
                continue
            raw = tuple(map(float, raw))
            decision["rr_snapshot"]["original"] = raw
            # Separate the continuous R:R constraint from the exchange grid.
            # A non-empty interval may contain no executable tick.
            zone, cost = scalp_prices.zone(side, raw[0], raw[1], stop, target_1, min_rr,
                                           costs, quote.get("spread_bps"), reserve, tick=None)
            if zone is None:
                worst = rr_guard.worst_fill(side, entry_low, entry_high)
                net = rr_guard.net_rr(side, worst, stop, target_1, cost)
                reason = ("net_rr_worst_fill:invalid" if net is None or net >= min_rr
                          else f"net_rr_worst_fill:{net:.6g}<{min_rr:g}")
                counters["rejected_rr"] += 1
                decisions.append({**decision, "outcome": "rejected_rr", "reason": reason})
                continue
            low, high = max(zone[0], entry_low), min(zone[1], entry_high)
            if low > high:
                counters["rejected_rr"] += 1
                decisions.append({**decision, "outcome": "rejected_rr", "reason": "no_overlap_after_rr"})
                continue
            zone = scalp_prices.grid_zone(low, high, tick)
            if zone is None:
                counters["rejected_exchange_rules"] += 1
                decisions.append({**decision, "outcome": "rejected_exchange_rules", "reason": "no_executable_tick"})
                continue
            if evidence.get("feasible") is False:
                counters["invalid"] += 1
                decisions.append({**decision, "outcome": "invalid", "reason": "infeasible_preview"})
                continue
            entry_low, entry_high = zone
            planned_entry = scalp_prices.zone_centre(side, zone, tick)
        elif not entry_low <= planned_entry <= entry_high:
            planned_entry = (entry_low + entry_high) / 2
        if not (entry_low <= planned_entry <= entry_high
                and tracker._valid_geometry(side, planned_entry, stop, target_1)):
            counters["invalid"] += 1
            decisions.append({**decision, "outcome": "invalid", "reason": "invalid_zone_centre"})
            continue
        decision["rr_snapshot"]["after_guard"] = (entry_low, entry_high, planned_entry)

        with tracker.store._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT 1 FROM paper_trades WHERE paper_trade_id=?", (trade_id,)
            ).fetchone()
            if existing:
                counters["duplicate"] += 1
                decisions.append({**decision, "outcome": "duplicate", "reason": "same_intent",
                                  "paper_trade_id": trade_id})
                continue

            active_count = conn.execute(
                f"""
                SELECT COUNT(*) AS n FROM paper_trades
                WHERE exchange=? AND symbol=? AND status IN ({active_placeholders})
                """,
                (exchange, symbol, *sorted(ACTIVE_STATUSES)),
            ).fetchone()["n"]
            if int(active_count) >= int(tracker.config.max_active_per_symbol):
                counters["blocked_active"] += 1
                decisions.append({**decision, "outcome": "blocked_active",
                                  "reason": "max_active_per_symbol"})
                continue

            from learning.research.scalp_research import bundle_snapshot, capture_plan, snapshot
            research = bundle_snapshot((universe or {}).get(symbol), signal_time_ms, side)
            if flow_snapshots and symbol in flow_snapshots:
                bundle = (universe or {}).get(symbol)
                frame = getattr(bundle, 'ohlcv', {}).get('5m') if bundle is not None else None
                if frame is not None:
                    from learning.data_quality import timestamp_to_milliseconds
                    history = [dict(event_time_ms=timestamp_to_milliseconds(t),
                        **{k:float(r[k]) for k in ('open','high','low','close','volume')}) for t,r in frame.tail(34).iterrows()]
                    research = snapshot(history, signal_time_ms, side, flow=flow_snapshots[symbol])
            from learning.portfolio.sizing import signal_context
            bundle = tracker._universe_bundle(universe, symbol)
            payload = {
                **signal_context(bundle),
                "paper_trade_id": trade_id,
                "exchange": exchange,
                "symbol": symbol,
                "timeframe": "5m",
                "signal_time_ms": signal_time_ms,
                "strategy_version": strategy_ver,
                "policy_version": str(tracker.policy.policy_version),
                "tracking_horizon_bars": 48,
                "require_retest_confirmation": 0,
                "entry_expiry_bars": 12,
                "confirmation_max_bars": 4,
                "partial_tp_r": 1.0,
                "partial_tp_fraction": stored_fraction(tracker.policy.partial_tp_fraction),
                "exit_policy_version": PARTIAL_EXIT_POLICY_VERSION,
                "break_even_trigger_r": 1.0,
                "time_stop_bars": 24,
                "time_stop_min_mfe_r": 0.2,
                "side": side,
                "entry_low": entry_low,
                "entry_high": entry_high,
                "planned_entry": planned_entry,
                "stop_loss": stop,
                "take_profit_1": target_1,
                "take_profit_2": target_2,
                "current_price_at_signal": raw[2] if min_rr > 0 else planned_entry,
                "atr_at_signal": _number(getattr(plan, "atr", None)) or abs(planned_entry - stop),
                "setup_score": 85.0 if getattr(sig, "ripple_confirmed", False) else 75.0,
                "setup_grade": "A" if getattr(sig, "ripple_confirmed", False) else "B",
                "total_score": 85.0,
                "verdict": "ENTER_SCALP",
                "feature_json": json.dumps({"confluence": getattr(sig, "confluence_factors", []),
                                            "entry_evidence": evidence, "scalp_research": research}),
                "status": "WAIT_ENTRY",
                "active_stop": stop,
                "strategy_type": "SCALP",
                "execution_model": "bid-ask-single-entry-v1",
                "created_at_ms": now,
                "updated_at_ms": now,
                "feature_available_at_ms": feature_ms,
                "signal_decided_at_ms": now,
                "fill_eligible_at_ms": now + order_latency_ms,
                "signal_clock_status": clock_status,
                "signal_age_ms": signal_age_ms,
                **{column: decision[column] for column in signal_clock.FINE_COLUMNS},
                "fine_data_cutoff_ms": decision["fine_data_cutoff_ms"],
                "decision_snapshot_version": 2 if min_rr > 0 and evidence.get("version") == "scalp-entry-v2" else 1,
                "decision_funding_cost_pct": reserve,
            }
            for field in ("funding_rate", "funding_rate_mean", "funding_interval_hours", "next_funding_time_ms"):
                payload[field] = _number(quote.get(field))
            # Replay registers the captured book in the same transaction as the
            # intent. An executable quote may subsequently replace the sizing book.
            if replay_metadata is not None:
                features = json.loads(payload["feature_json"])
                features.update(replay_metadata.get("decision_features", {}))
                payload["feature_json"] = json.dumps(features, allow_nan=False)
                if replay_exit_rule == "full_tp1":
                    payload.update(partial_tp_fraction=1., take_profit_2=None)
                elif replay_exit_rule == "stall_5m":
                    payload["time_stop_bars"] = 1
                for key, captured in (
                    ("spread_bps_at_signal", "spread_bps"),
                    ("bid_depth_notional_at_signal", "bid_depth_notional"),
                    ("ask_depth_notional_at_signal", "ask_depth_notional"),
                    ("order_book_imbalance_at_signal", "imbalance"),
                    ("order_book_observed_at_ms", "observed_at_ms"),
                    ("market_regime", "regime"),
                ):
                    payload[key] = replay_metadata.get(captured)
            payload.update(decision_spread_bps=payload.get("spread_bps_at_signal"),
                           decision_bid_depth=payload.get("bid_depth_notional_at_signal"),
                           decision_ask_depth=payload.get("ask_depth_notional_at_signal"))
            if (min_rr > 0 and tracker.portfolio.enabled
                    and getattr(tracker.portfolio.config, "scalp_capital_preflight", True)):
                from learning.portfolio.scalp_preflight import preview
                preflight = preview(tracker, conn, payload)
                decision["rr_snapshot"]["capital_preview"] = preflight
                if preflight["status"] == "rejected":
                    counters["rejected_exchange_rules"] += 1
                    decisions.append({**decision, "outcome": "rejected_exchange_rules",
                                      "reason": preflight["reason"]})
                    continue
                counters["capital_" + preflight["status"]] += 1
                features = json.loads(payload["feature_json"])
                features["capital_preview"] = preflight
                payload["feature_json"] = json.dumps(features, allow_nan=False)
            cols = ", ".join(payload.keys())
            vals = ", ".join(f":{k}" for k in payload.keys())
            conn.execute(f"INSERT INTO paper_trades({cols}) VALUES ({vals})", payload)
            research_status = capture_plan(conn, payload, research)
            tracker._insert_event(
                conn,
                trade_id,
                "SCALP_REGISTERED",
                signal_time_ms,
                price=planned_entry,
                metadata={"side": side, "basis": getattr(plan, "basis", "atr")},
            )
            counters["registered"] += 1
            reasons = [] if clock_status == "fresh" else [f"clock_{clock_status}"]
            if research_status and research_status != "research_captured":
                reasons.append(research_status)
            # R5: research keeps the signal; capital will refuse it, and the log
            # says why at the decision rather than only when a quote fills it.
            _, capital_reason = signal_clock.capital_clock(
                decision["fine_1m_close_ms"], decision["fine_5m_close_ms"], now,
                decision["fine_data_cutoff_ms"])
            portfolio_config = getattr(getattr(tracker, "portfolio", None), "config", None)
            if capital_reason and bool(getattr(portfolio_config,
                                               "require_closed_1m_for_capital", True)):
                reasons.append(f"capital_blocked:{capital_reason}")
            rr_capture.save(conn, dict(decision, outcome="registered", reason=",".join(reasons) or None),
                            "SCALP", "5m", {**decision["rr_snapshot"],
                                           "partial_tp_fraction": payload["partial_tp_fraction"]})
            signal_clock.log_decision(conn, **decision, outcome="registered",
                                      reason=",".join(reasons) or None,
                                      paper_trade_id=trade_id)
            new_setups.append({
                "paper_trade_id": trade_id,
                "symbol": symbol,
                "side": side,
                "entry": planned_entry,
                "strategy_type": "SCALP",
                "signal_clock_status": clock_status,
                "signal_age_ms": signal_age_ms,
            })

    for rank, total, sig in (ranked_out or []):
        row = scalp_decision(tracker, exchange, sig, ta_map, now, strategy_ver, trading_mode, source)
        if row is not None:
            counters["ranked_out"] += 1
            decisions.append({**row, "outcome": "ranked_out",
                              "reason": f"rank_{int(rank)}_of_{int(total)}_cut_before_registration",
                              "signal_rank": int(rank), "ranked_count": int(total)})

    if decisions:
        with tracker.store._connect() as conn:
            for row in decisions:
                signal_clock.log_decision(conn, **row)
                if "rr_snapshot" in row:
                    rr_capture.save(conn, row, "SCALP", "5m", row["rr_snapshot"])

    return {
        "ranked_out": int(counters["ranked_out"]),
        "registered": int(counters["registered"]),
        "duplicate": int(counters["duplicate"]),
        "blocked_active": int(counters["blocked_active"]),
        "invalid": int(counters["invalid"]),
        "rejected_rr": int(counters["rejected_rr"]),
        "rejected_exchange_rules": int(counters["rejected_exchange_rules"]),
        "capital_unverified": int(counters["capital_unverified"]),
        "capital_pending_quote": int(counters["capital_pending_quote"]),
        "new_setups": new_setups,
    }


def scalp_decision(tracker: Any, exchange: str, sig: Any, ta_map: Dict[str, Any], now: int,
                   strategy_ver: str, trading_mode: str, source: str) -> Optional[Dict[str, Any]]:
    """Dòng nhật ký cho một tín hiệu scalp không đi qua bước đăng ký."""
    plan = getattr(sig, "trade_plan", None)
    symbol = str(getattr(sig, "symbol", "") or "").upper()
    if plan is None or not symbol:
        return None
    side = str(getattr(plan, "side", "")).upper()
    feature_ms = _number(getattr(ta_map.get(symbol), "as_of_ms", None))
    feature_ms = int(feature_ms) if feature_ms is not None else None
    trigger = feature_ms if feature_ms is not None else now
    clock_status, age = signal_clock.classify(feature_ms, now)
    return dict(intent_id=signal_clock.intent_id(exchange, symbol, side, trigger, strategy_ver,
                                                 str(tracker.policy.policy_version)),
                signal_decided_at_ms=now, exchange=exchange, symbol=symbol, side=side,
                strategy_version=strategy_ver, policy_version=str(tracker.policy.policy_version),
                trading_mode=trading_mode, feature_available_at_ms=feature_ms,
                signal_age_ms=age, clock_status=clock_status, source=source,
                fine_data_cutoff_ms=signal_clock.data_cutoff(sig),
                **signal_clock.fine_clock(sig, now))


def log_scalp_decisions(
    tracker: Any,
    *,
    exchange: str,
    signals: Iterable[Any],
    ta_by_symbol: Optional[Dict[str, Any]],
    outcome: str,
    reason: str,
    source: str,
    now_ms: Optional[int] = None,
    strategy_version: Optional[str] = None,
) -> int:
    """Ghi tín hiệu scalp đã tạo nhưng không được đăng ký (vd. chế độ HYBRID).

    Không tạo paper_trades; chỉ để đo phễu theo chế độ và điểm vào.
    """
    if not bool(tracker.config.enabled):
        return 0
    from config.execution import EXECUTION
    trading_mode = str(getattr(EXECUTION, "trading_mode", "UNKNOWN"))
    now = int(now_ms if now_ms is not None else _now_ms())
    strategy_ver = str(strategy_version or "scalp-single-entry-v1")
    rows = []
    for item in signals:
        rank, total, sig = item if isinstance(item, tuple) else (None, None, item)
        row = scalp_decision(tracker, exchange, sig, ta_by_symbol or {}, now, strategy_ver,
                             trading_mode, source)
        if row is not None:
            rows.append({**row, "outcome": outcome, "reason": reason,
                         "signal_rank": rank, "ranked_count": total})
    if rows:
        with tracker.store._connect() as conn:
            for row in rows:
                signal_clock.log_decision(conn, **row)
    return len(rows)
