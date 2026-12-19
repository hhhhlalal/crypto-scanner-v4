"""Append the first pre-guard decision for each intent. No model or replay on this path."""

import json
from collections import Counter

from learning.regime import classify_regime
from learning.tracking.helpers import _number


def save(conn, decision, strategy, timeframe, snapshot):
    try:
        encoded = json.dumps({"version": 1, **snapshot}, sort_keys=True, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError):
        # Retain the denominator. Do not admit broken data to a replay.
        encoded = '{"version":1,"invalid":true}'
    result = conn.execute(
        """INSERT INTO paper_rr_opportunities(
               intent_id, signal_time_ms, signal_decided_at_ms, exchange, symbol, side,
               timeframe, strategy_type, strategy_version, policy_version, outcome, reason, snapshot_json)
           VALUES (:intent_id,:signal_time_ms,:signal_decided_at_ms,:exchange,:symbol,:side,
                   :timeframe,:strategy_type,:strategy_version,:policy_version,:outcome,:reason,:snapshot)
           ON CONFLICT(intent_id) DO NOTHING""",
        {"reason": None, **decision, "signal_time_ms": snapshot["signal_time_ms"],
         "timeframe": timeframe, "strategy_type": strategy, "snapshot": encoded},
    )
    return result.rowcount


def wave(conn, tracker, candidates, ta_by_symbol, decisions, exchange, timeframe, version, now, universe):
    index = {d["intent_id"]: d for d in decisions}
    policy = tracker.policy
    counts = Counter()
    for score in candidates:
        frozen = getattr(score, "rr_snapshot", None)
        if not frozen:
            counts["no_plan_snapshot"] += 1
            continue
        symbol = str(score.symbol).upper()
        feature = _number(getattr(ta_by_symbol.get(score.symbol), "as_of_ms", None))
        if feature is None or not symbol or not score.trade_plan:
            counts["missing_identity"] += 1
            continue
        side = score.trade_plan.side
        key = tracker._trade_id(exchange, symbol, timeframe, int(feature), version, str(policy.policy_version), side)
        reason = ",".join(score.setup_rejection_reasons)
        outcome = {"net_rr_worst_fill": "rejected_rr", "zone_too_narrow": "rejected_width",
                   "invalid_zone_atr": "invalid_atr"}.get(frozen.get("guard_rejection"), "not_selected")
        decision = index.get(key) or dict(
            intent_id=key, exchange=exchange, symbol=symbol, side=side, strategy_version=version,
            policy_version=str(policy.policy_version), signal_decided_at_ms=now,
            outcome=outcome,
            reason=reason or "not_forwarded",
        )
        bundle = tracker._universe_bundle(universe, symbol)
        book = getattr(score, "liquidity", None)
        features = {k: n for k, v in (score.setup_features or {}).items() if (n := _number(v)) is not None}
        regime = classify_regime(features, side=side).storage_values()
        snapshot = {
            **frozen, "signal_time_ms": int(feature), "age_ms": now - int(feature),
            "tracking_horizon_bars": int(tracker.config.horizon_bars),
            "funding_interval_hours": _number(getattr(score, "funding_interval_hours", None)),
            "market_regime": regime.get("market_regime"), "volatility_regime": regime.get("volatility_regime"),
            "policy": {k: getattr(policy, k) for k in (
                "require_retest_confirmation", "entry_expiry_bars", "confirmation_max_bars",
                "partial_tp_r", "partial_tp_fraction", "break_even_trigger_r",
                "time_stop_bars", "time_stop_min_mfe_r", "min_net_risk_reward")},
            "book": {k: _number(getattr(book, k, None)) for k in (
                "best_bid", "best_ask", "bid_notional", "ask_notional", "observed_at_ms")},
            "rules": getattr(bundle, "execution_rules", None),
        }
        inserted = save(conn, decision, "WAVE", timeframe, snapshot)
        counts["captured" if inserted else "repeated"] += 1
        if inserted and decision["outcome"] in {"rejected_width", "invalid_atr"}:
            counts[decision["outcome"]] += 1
    return dict(counts)
