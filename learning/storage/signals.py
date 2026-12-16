"""Signal samples, path labeling, and replay policy evaluation."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from typing import Any, Dict, List, Optional, Sequence

from config import TRADE_LIFECYCLE, TradeLifecycleConfig
from learning.feature_schema import FEATURE_SCHEMA_VERSION, MODEL_FEATURE_ORDER, finite_feature
from learning.storage.data_quality import timeframe_to_milliseconds
from learning.regime import classify_regime
from learning.tracking.trade_lifecycle import simulate_retest_plan
from learning.storage.helpers import _now_ms, _finite


def upsert_signal_sample(
    store: Any,
    *,
    exchange: str,
    symbol: str,
    timeframe: str,
    event_time_ms: int,
    strategy_version: str,
    features: Dict[str, float],
    total_score: float,
    verdict: str,
    current_price: float,
    atr: float,
    trade_plan: Any = None,
    funding_context: Any = None,
    setup_score: float = 0.0,
    actionable: bool = False,
    sample_source: str = "live_scanner",
    research_only: bool = False,
    plan_decided_at_ms: Optional[int] = None,
) -> int:
    if current_price <= 0 or atr <= 0 or not features:
        return 0
    safe_features = {
        key: value for key, raw in features.items()
        if (value := finite_feature(raw)) is not None
    }
    if not safe_features:
        return 0

    plan = trade_plan
    funding = funding_context
    side = getattr(plan, "side", None) if plan else None
    plan_status = "WAIT_ENTRY" if plan else "NOT_APPLICABLE"
    regime = classify_regime(safe_features, side=side).storage_values()
    values = (
        exchange,
        symbol,
        timeframe,
        int(event_time_ms),
        strategy_version,
        str(sample_source or "live_scanner"),
        int(bool(research_only)),
        TRADE_LIFECYCLE.policy_version,
        json.dumps(safe_features, sort_keys=True, separators=(",", ":")),
        regime["regime_version"],
        regime["market_regime"],
        regime["trend_regime"],
        regime["volatility_regime"],
        regime["regime_quality"],
        _finite(total_score),
        verdict,
        float(current_price),
        float(atr),
        side,
        _finite(getattr(plan, "entry_low", None)),
        _finite(getattr(plan, "entry_high", None)),
        _finite(getattr(plan, "entry", None)),
        _finite(getattr(plan, "stop_loss", None)),
        _finite(getattr(plan, "take_profit_1", None)),
        _finite(setup_score, 0.0),
        int(bool(actionable)),
        _finite(getattr(funding, "funding_rate", None)),
        _finite(getattr(funding, "funding_rate_mean", None)),
        _finite(getattr(funding, "funding_interval_hours", None)),
        _finite(getattr(funding, "next_funding_time_ms", None)),
        _finite(getattr(funding, "mark_index_basis_pct", None)),
        _finite(getattr(plan, "funding_cost_pct", None)),
        _finite(getattr(plan, "funding_adjusted_rr1", None)),
        plan_status,
        _now_ms(),
        FEATURE_SCHEMA_VERSION,
        json.dumps([name for name in MODEL_FEATURE_ORDER if finite_feature(features.get(name)) is None]),
        json.dumps(asdict(TRADE_LIFECYCLE), sort_keys=True, allow_nan=False) if side else None,
        int(plan_decided_at_ms) if side and plan_decided_at_ms is not None else None,
    )
    with store._connect() as conn:
        before = conn.total_changes
        conn.execute(
            """
            INSERT INTO signal_samples(
                exchange, symbol, timeframe, event_time_ms, strategy_version,
                sample_source, research_only,
                plan_policy_version, feature_json, regime_version,
                market_regime, trend_regime, volatility_regime,
                regime_quality, total_score, verdict, current_price, atr,
                side, entry_low, entry_high, entry_price, stop_loss,
                take_profit_1, setup_score, actionable, funding_rate,
                funding_rate_mean, funding_interval_hours, next_funding_time_ms,
                mark_index_basis_pct, funding_cost_pct, funding_adjusted_rr1,
                plan_status, created_at_ms, feature_schema_version, feature_missing_json,
                plan_policy_json, plan_decided_at_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(exchange, symbol, timeframe, event_time_ms, strategy_version)
            DO UPDATE SET
                sample_source=excluded.sample_source,
                research_only=excluded.research_only,
                feature_json=excluded.feature_json,
                feature_schema_version=excluded.feature_schema_version,
                feature_missing_json=excluded.feature_missing_json,
                regime_version=excluded.regime_version,
                market_regime=excluded.market_regime,
                trend_regime=excluded.trend_regime,
                volatility_regime=excluded.volatility_regime,
                regime_quality=excluded.regime_quality,
                total_score=excluded.total_score,
                verdict=excluded.verdict,
                plan_policy_json=excluded.plan_policy_json,
                plan_decided_at_ms=excluded.plan_decided_at_ms,
                plan_policy_version=CASE
                    WHEN excluded.side IS NOT NULL
                         AND signal_samples.plan_status IN ('NOT_APPLICABLE', 'WAIT_ENTRY')
                    THEN excluded.plan_policy_version
                    ELSE signal_samples.plan_policy_version END,
                side=COALESCE(excluded.side, signal_samples.side),
                entry_low=COALESCE(excluded.entry_low, signal_samples.entry_low),
                entry_high=COALESCE(excluded.entry_high, signal_samples.entry_high),
                entry_price=COALESCE(excluded.entry_price, signal_samples.entry_price),
                stop_loss=COALESCE(excluded.stop_loss, signal_samples.stop_loss),
                take_profit_1=COALESCE(excluded.take_profit_1, signal_samples.take_profit_1),
                setup_score=MAX(excluded.setup_score, signal_samples.setup_score),
                actionable=MAX(excluded.actionable, signal_samples.actionable),
                funding_rate=COALESCE(excluded.funding_rate, signal_samples.funding_rate),
                funding_rate_mean=COALESCE(excluded.funding_rate_mean, signal_samples.funding_rate_mean),
                funding_interval_hours=COALESCE(excluded.funding_interval_hours, signal_samples.funding_interval_hours),
                next_funding_time_ms=COALESCE(excluded.next_funding_time_ms, signal_samples.next_funding_time_ms),
                mark_index_basis_pct=COALESCE(excluded.mark_index_basis_pct, signal_samples.mark_index_basis_pct),
                funding_cost_pct=COALESCE(excluded.funding_cost_pct, signal_samples.funding_cost_pct),
                funding_adjusted_rr1=COALESCE(excluded.funding_adjusted_rr1, signal_samples.funding_adjusted_rr1),
                plan_status=CASE
                    WHEN excluded.side IS NOT NULL AND signal_samples.plan_status='NOT_APPLICABLE'
                    THEN 'WAIT_ENTRY' ELSE signal_samples.plan_status END
            WHERE (signal_samples.sample_source!='live_scanner'
               OR excluded.sample_source='live_scanner')
              AND signal_samples.label_status='PENDING'
              AND (signal_samples.side IS NULL OR
                  (signal_samples.sample_source!='live_scanner' AND excluded.sample_source='live_scanner'
                   AND excluded.side IS NOT NULL))
            """,
            values,
        )
        return conn.total_changes - before


def record_scores(
    store: Any,
    *,
    exchange: str,
    scores: Dict[str, Any],
    ta_by_symbol: Dict[str, Any],
    strategy_version: str,
    timeframe: str,
    sample_stride_bars: int = 1,
    notified_symbols: Optional[set] = None,
) -> int:
    inserted = 0
    for symbol, score in scores.items():
        ta_result = ta_by_symbol.get(symbol)
        tf_signal = getattr(ta_result, "per_tf", {}).get(timeframe) if ta_result else None
        if tf_signal is None:
            continue
        event_time_ms = _finite(getattr(ta_result, "as_of_ms", None))
        if event_time_ms is None:
            continue
        interval_ms = timeframe_to_milliseconds(timeframe)
        if sample_stride_bars > 1 and (int(event_time_ms) // interval_ms) % sample_stride_bars != 0:
            continue
        was_notified = symbol in notified_symbols if notified_symbols is not None else bool(score.actionable)
        inserted += store.upsert_signal_sample(
            exchange=exchange,
            symbol=symbol,
            timeframe=timeframe,
            event_time_ms=int(event_time_ms),
            strategy_version=strategy_version,
            features=getattr(score, "ml_features", {}),
            total_score=score.total_score,
            verdict=score.verdict,
            current_price=ta_result.last_close,
            atr=ta_result.atr_primary,
            trade_plan=score.trade_plan if was_notified else None,
            funding_context=score,
            setup_score=score.setup_score,
            actionable=was_notified,
            plan_decided_at_ms=_now_ms() if was_notified else None,
        )
    return inserted


def future_bars(
    store: Any,
    row: sqlite3.Row,
    horizon_bars: int,
    *,
    conn: Optional[sqlite3.Connection] = None,
) -> List[sqlite3.Row]:
    def load(active_conn: sqlite3.Connection) -> List[sqlite3.Row]:
        return active_conn.execute(
            """
            SELECT event_time_ms, open, high, low, close, volume
            FROM bars
            WHERE exchange=? AND symbol=? AND timeframe=? AND event_time_ms>=?
            ORDER BY event_time_ms ASC LIMIT ?
            """,
            (
                row["exchange"], row["symbol"], row["timeframe"],
                row["event_time_ms"], horizon_bars,
            ),
        ).fetchall()
    if conn is not None:
        return load(conn)
    with store._connect() as active_conn:
        return load(active_conn)


def label_path(row: sqlite3.Row, future: Sequence[sqlite3.Row], barrier_atr: float) -> Dict[str, Any]:
    current = float(row["current_price"])
    atr = float(row["atr"])
    upper, lower = current + barrier_atr * atr, current - barrier_atr * atr
    mfe = 0.0
    mae = 0.0

    for bar in future:
        mfe = max(mfe, (float(bar["high"]) / current - 1.0) * 100.0)
        mae = min(mae, (float(bar["low"]) / current - 1.0) * 100.0)
        hit_up = float(bar["high"]) >= upper
        hit_down = float(bar["low"]) <= lower
        if hit_up and hit_down:
            return {
                "label": None,
                "label_quality": "same_bar_ambiguous",
                "label_status": "AMBIGUOUS",
                "sample_weight": 0.0,
                "future_return_pct": (float(bar["close"]) / current - 1.0) * 100.0,
                "realized_return_pct": None,
                "mfe_pct": mfe,
                "mae_pct": mae,
                "outcome_time_ms": int(bar["event_time_ms"]),
            }
        if hit_up or hit_down:
            signed = barrier_atr * atr / current * 100.0
            return {
                "label": 1 if hit_up else 0,
                "label_quality": "triple_barrier",
                "label_status": "RESOLVED",
                "sample_weight": 1.0,
                "future_return_pct": (float(bar["close"]) / current - 1.0) * 100.0,
                "realized_return_pct": signed if hit_up else -signed,
                "mfe_pct": mfe,
                "mae_pct": mae,
                "outcome_time_ms": int(bar["event_time_ms"]),
            }

    final_return = (float(future[-1]["close"]) / current - 1.0) * 100.0
    return {
        "label": 1 if final_return > 0 else 0,
        "label_quality": "horizon_close",
        "label_status": "RESOLVED",
        "sample_weight": 0.5,
        "future_return_pct": final_return,
        "realized_return_pct": final_return,
        "mfe_pct": mfe,
        "mae_pct": mae,
        "outcome_time_ms": int(future[-1]["event_time_ms"]),
    }


def _timed_plan(row: sqlite3.Row) -> Dict[str, Any]:
    plan = dict(row)
    if plan.get("plan_decided_at_ms") is not None:
        plan.update(strategy_type="WAVE", fill_eligible_at_ms=plan["plan_decided_at_ms"])
    return plan


def plan_path(row: sqlite3.Row, future: Sequence[sqlite3.Row]) -> Dict[str, Any]:
    row = _timed_plan(row)
    if not row.get("side"):
        return {"plan_status": "NOT_APPLICABLE"}
    version = row.get("plan_policy_version")
    policy = TRADE_LIFECYCLE
    if row.get("plan_policy_json") is not None:
        # A restart must not silently reinterpret a pending plan using today's
        # environment. Missing fields must not inherit current defaults either.
        try:
            frozen = json.loads(row["plan_policy_json"])
            if not isinstance(frozen, dict) or frozen.keys() != asdict(policy).keys():
                raise ValueError("Incomplete policy")
            policy = TradeLifecycleConfig(**frozen)
            policy.validate()
            if policy.policy_version != version:
                raise ValueError("Mismatched policy")
        except (ValueError, TypeError, AttributeError):
            return {"plan_status": "QUARANTINED_POLICY"}
    elif version == "legacy-touch-v1":
        class LegacyTouchPolicy:
            require_retest_confirmation = False
            entry_expiry_bars = len(future)
            confirmation_max_bars = 1
            partial_tp_r = 0.0
            partial_tp_fraction = 0.0
            break_even_trigger_r = 0.0
            time_stop_bars = len(future) + 1
            time_stop_min_mfe_r = 0.0

        policy = LegacyTouchPolicy()
    elif version != policy.policy_version:
        return {"plan_status": "QUARANTINED_POLICY"}
    return simulate_retest_plan(
        row,
        future,
        interval_ms=timeframe_to_milliseconds(str(row["timeframe"])),
        policy=policy,
    )


def write_plan_evaluation(
    conn: sqlite3.Connection,
    sample_id: int,
    policy_version: str,
    plan: Dict[str, Any],
) -> None:
    conn.execute(
        """
        INSERT INTO plan_evaluations(
            sample_id, policy_version, plan_status, plan_r_multiple,
            fill_time_ms, actual_entry_price, entry_touch_time_ms,
            confirmation_time_ms, partial_time_ms, wait_bars, holding_bars,
            mfe_pct, mae_pct, mfe_r, mae_r, outcome_time_ms, evaluated_at_ms
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(sample_id, policy_version) DO UPDATE SET
            plan_status=excluded.plan_status,
            plan_r_multiple=excluded.plan_r_multiple,
            fill_time_ms=excluded.fill_time_ms,
            actual_entry_price=excluded.actual_entry_price,
            entry_touch_time_ms=excluded.entry_touch_time_ms,
            confirmation_time_ms=excluded.confirmation_time_ms,
            partial_time_ms=excluded.partial_time_ms,
            wait_bars=excluded.wait_bars,
            holding_bars=excluded.holding_bars,
            mfe_pct=excluded.mfe_pct,
            mae_pct=excluded.mae_pct,
            mfe_r=excluded.mfe_r,
            mae_r=excluded.mae_r,
            outcome_time_ms=excluded.outcome_time_ms,
            evaluated_at_ms=excluded.evaluated_at_ms
        """,
        (
            int(sample_id),
            str(policy_version),
            str(plan.get("plan_status") or "INVALID_PLAN"),
            plan.get("plan_r_multiple"),
            plan.get("fill_time_ms"),
            plan.get("actual_entry_price"),
            plan.get("entry_touch_time_ms"),
            plan.get("confirmation_time_ms"),
            plan.get("partial_time_ms"),
            plan.get("wait_bars"),
            plan.get("holding_bars"),
            plan.get("mfe_pct"),
            plan.get("mae_pct"),
            plan.get("mfe_r"),
            plan.get("mae_r"),
            plan.get("outcome_time_ms"),
            _now_ms(),
        ),
    )


def resolve_pending(
    store: Any,
    horizon_bars: int,
    barrier_atr: float,
    *,
    sample_source: Optional[str] = None,
    max_samples: Optional[int] = None,
) -> Dict[str, int]:
    clauses = ["label_status='PENDING'"]
    params: List[Any] = []
    if sample_source:
        clauses.append("sample_source=?")
        params.append(str(sample_source))
    limit_sql = ""
    if max_samples is not None:
        limit_sql = " LIMIT ?"
        params.append(max(1, int(max_samples)))

    resolved = ambiguous = invalid_gap = waiting = 0
    with store._connect() as conn:
        pending = conn.execute(
            "SELECT * FROM signal_samples WHERE "
            + " AND ".join(clauses)
            + " ORDER BY event_time_ms, sample_id"
            + limit_sql,
            params,
        ).fetchall()
        for index, row in enumerate(pending, 1):
            future = store._future_bars(row, horizon_bars, conn=conn)
            if len(future) < horizon_bars:
                waiting += 1
                continue
            interval_ms = timeframe_to_milliseconds(row["timeframe"])
            expected = [
                int(row["event_time_ms"]) + i * interval_ms
                for i in range(horizon_bars)
            ]
            actual = [int(bar["event_time_ms"]) for bar in future]
            if actual != expected:
                conn.execute(
                    """
                    UPDATE signal_samples SET
                        label=NULL, label_quality='non_contiguous_future_bars',
                        label_status='INVALID_DATA_GAP', label_resolved_at_ms=?,
                        sample_weight=0.0, plan_status='DATA_GAP'
                    WHERE sample_id=?
                    """,
                    (_now_ms(), row["sample_id"]),
                )
                invalid_gap += 1
                continue
            label = store._label_path(row, future, barrier_atr)
            plan = store._plan_path(row, future)
            conn.execute(
                """
                UPDATE signal_samples SET
                    label=?, label_quality=?, label_status=?, label_resolved_at_ms=?,
                    sample_weight=?, future_return_pct=?, realized_return_pct=?,
                    mfe_pct=?, mae_pct=?, plan_status=?, plan_r_multiple=?,
                    fill_time_ms=?, actual_entry_price=?, entry_touch_time_ms=?,
                    confirmation_time_ms=?, partial_time_ms=?, wait_bars=?,
                    holding_bars=?, mfe_r=?, mae_r=?, outcome_time_ms=?,
                    plan_outcome_time_ms=?
                WHERE sample_id=?
                """,
                (
                    label.get("label"), label["label_quality"], label["label_status"], _now_ms(),
                    label["sample_weight"], label["future_return_pct"], label["realized_return_pct"],
                    plan.get("mfe_pct", label["mfe_pct"]), plan.get("mae_pct", label["mae_pct"]),
                    plan["plan_status"], plan.get("plan_r_multiple"), plan.get("fill_time_ms"),
                    plan.get("actual_entry_price"), plan.get("entry_touch_time_ms"),
                    plan.get("confirmation_time_ms"), plan.get("partial_time_ms"),
                    plan.get("wait_bars"), plan.get("holding_bars"),
                    plan.get("mfe_r"), plan.get("mae_r"),
                    label["outcome_time_ms"], plan.get("outcome_time_ms"), row["sample_id"],
                ),
            )
            store._write_plan_evaluation(
                conn,
                int(row["sample_id"]),
                str(row["plan_policy_version"] or "legacy-touch-v1"),
                plan,
            )
            if label["label_status"] == "AMBIGUOUS":
                ambiguous += 1
            else:
                resolved += 1
            if index % 250 == 0:
                conn.commit()
    return {
        "selected": len(pending),
        "resolved": resolved,
        "ambiguous": ambiguous,
        "invalid_gap": invalid_gap,
        "waiting": waiting,
    }


def replay_plan_policy(
    store: Any,
    horizon_bars: int,
    *,
    policy: Any = TRADE_LIFECYCLE,
    sample_source: Optional[str] = None,
    max_compute: Optional[int] = None,
) -> Dict[str, Any]:
    policy_version = str(policy.policy_version)
    source_clause = " AND s.sample_source=?" if sample_source else ""
    source_params: List[Any] = [str(sample_source)] if sample_source else []
    with store._connect() as conn:
        eligible = int(
            conn.execute(
                "SELECT COUNT(*) AS n FROM signal_samples s "
                "WHERE s.side IS NOT NULL AND s.actionable=1" + source_clause,
                source_params,
            ).fetchone()["n"]
        )
        cached = int(
            conn.execute(
                """
                SELECT COUNT(*) AS n
                FROM signal_samples s
                JOIN plan_evaluations e ON e.sample_id=s.sample_id
                WHERE s.side IS NOT NULL AND s.actionable=1
                  AND e.policy_version=? AND e.plan_status!='DATA_GAP'
                """ + source_clause,
                [policy_version, *source_params],
            ).fetchone()["n"]
        )
        limit_sql = ""
        query_params: List[Any] = [policy_version, *source_params]
        if max_compute is not None:
            limit_sql = " LIMIT ?"
            query_params.append(max(1, int(max_compute)))
        rows = conn.execute(
            """
            SELECT s.* FROM signal_samples s
            LEFT JOIN plan_evaluations e
              ON e.sample_id=s.sample_id AND e.policy_version=?
            WHERE s.side IS NOT NULL AND s.actionable=1
            """ + source_clause + """
              AND (e.sample_id IS NULL OR e.plan_status='DATA_GAP')
            ORDER BY s.event_time_ms, s.sample_id
            """ + limit_sql,
            query_params,
        ).fetchall()

        waiting = invalid_gap = computed = 0
        for row in rows:
            sample_id = int(row["sample_id"])
            future = store._future_bars(row, horizon_bars, conn=conn)
            if len(future) < horizon_bars:
                waiting += 1
                continue
            interval_ms = timeframe_to_milliseconds(str(row["timeframe"]))
            expected = [
                int(row["event_time_ms"]) + i * interval_ms
                for i in range(horizon_bars)
            ]
            actual = [int(bar["event_time_ms"]) for bar in future]
            if actual != expected:
                plan = {"plan_status": "DATA_GAP"}
                invalid_gap += 1
            else:
                plan = simulate_retest_plan(
                    _timed_plan(row),
                    future,
                    interval_ms=interval_ms,
                    policy=policy,
                )
            store._write_plan_evaluation(
                conn, sample_id, policy_version, plan
            )
            computed += 1
            if computed % 250 == 0:
                conn.commit()
    return {
        "policy_version": policy_version,
        "eligible": eligible,
        "evaluated": min(eligible, cached + computed),
        "computed": computed,
        "cached": cached,
        "waiting": waiting,
        "invalid_gap": invalid_gap,
    }
