"""Dataset materialization for ML training, policy replay, and regime backfill."""

from __future__ import annotations

import json
from bisect import bisect_right
from typing import Any, Dict, List, Optional, Sequence
import pandas as pd

from config import TRADE_LIFECYCLE
from learning.feature_schema import finite_feature, LEGACY_SCHEMA_VERSION, FEATURE_SCHEMA_VERSION
from learning.storage.data_quality import timeframe_to_milliseconds
from learning.regime import classify_regime, effective_regime_version
from learning.storage.helpers import _finite, _canonical_contract_symbol
from learning.sources import funding_schedule


FUNDING_COMPLETE = "complete"
FUNDING_INCOMPLETE = "incomplete"
FUNDING_NO_HISTORY = "no_history"
FUNDING_CONFLICTING = "conflicting"


def _max_funding_gap_ms(interval_hours: Any) -> float:
    interval = _finite(interval_hours, 8.0) or 8.0
    return max(2.0, interval * 1.5) * 3_600_000


_SETTLEMENT_TOLERANCE_MS = 5 * 60_000


def funding_coverage(timestamps: Sequence[int], start_ms: int, end_ms: int,
                     funding_interval_hours: Any = None, *,
                     schedule: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Whether stored settlements account for every settlement in (start, end].

    The contract settles every ``funding_interval_hours`` (8 if unknown). The window
    is covered when a stored settlement lies within 1.5 intervals of its start and
    of its end, and no settlement the schedule expects falls inside the window
    without being stored: none missing before the first stored one, after the last
    one, or in a gap between two neighbours. An expected settlement within a few
    minutes of either edge cannot be ordered against the entry or exit, so it also
    counts as missing; one exactly at the entry is outside and one exactly at the
    exit is inside, as the ``(entry, exit]`` convention says. A covered window with nothing inside is a confirmed zero; a
    missing settlement makes the sum unknown, never a smaller number.

    ``schedule`` (funding-schedule-v1, see ``learning.funding_schedule``) refines
    this per contract and period: a conflict in the window makes it
    ``conflicting``; no settlement is expected before listing or after delisting,
    so a window outside the listed life is a confirmed zero; and when every
    nearby settlement has an observed interval, each settlement's predecessor is
    checked at its own interval instead of the assumed one. ``basis`` says which
    rule decided.
    """
    sched = schedule or {}
    tol = _SETTLEMENT_TOLERANCE_MS
    start, end = int(start_ms), int(end_ms)
    floor = sched.get("listed_at_ms")
    ceiling = sched.get("delisted_at_ms")
    floor = int(floor) if floor is not None else None
    ceiling = int(ceiling) if ceiling is not None else None
    conflicts = [int(t) for t in sched.get("conflict_ms") or ()
                 if start - tol < int(t) <= end + tol]
    if sched.get("lifecycle_conflict"):
        return {"status": FUNDING_CONFLICTING, "reason": "conflicting_listed_life",
                "missing_ms": [], "conflict_ms": conflicts, "basis": "schedule"}
    if conflicts:
        return {"status": FUNDING_CONFLICTING, "reason": "conflicting_settlement_data",
                "missing_ms": [], "conflict_ms": conflicts, "basis": "schedule"}
    if (floor is not None and floor >= end) or (ceiling is not None and ceiling <= start):
        # The contract was not listed during the window: nothing was payable.
        return {"status": FUNDING_COMPLETE, "reason": None, "missing_ms": [],
                "basis": "outside_listed_life"}
    lo = start if floor is None or floor <= start else floor
    hi = end if ceiling is None or ceiling >= end else ceiling

    def payable(moment: int) -> bool:
        return (floor is None or moment > floor) and (ceiling is None or moment <= ceiling)

    def touches(moment: int) -> bool:
        # Inside (start, end] by the locked convention, or so close to an edge that the
        # settlement cannot be ordered against the entry or exit. A clipped edge
        # (listing or delisting) has no such doubt.
        if not payable(moment):
            return False
        return (lo < moment <= hi or (lo == start and 0 < abs(moment - start) < tol)
                or (hi == end and 0 < abs(moment - end) < tol))

    interval = int((_finite(funding_interval_hours, 8.0) or 8.0) * 3_600_000)
    gap = _max_funding_gap_ms(funding_interval_hours)
    near = sorted({int(t) for t in timestamps if lo - gap <= int(t) <= hi + gap})
    observed = {int(t): float(h) for t, h in (sched.get("intervals") or {}).items()}
    known = [observed.get(t) for t in near]
    if near and all(h is not None and h > 0 for h in known):
        return _observed_coverage(near, [int(h * 3_600_000) for h in known], lo, hi, touches, payable)
    if not near:
        return {"status": FUNDING_INCOMPLETE, "reason": "no_settlement_near_window", "missing_ms": [],
                "basis": "assumed_interval"}

    missing: List[int] = []
    moment = near[0] - interval
    while moment > lo - tol and payable(moment):
        if touches(moment):
            missing.append(moment)
        moment -= interval
    for left, right in zip(near, near[1:]):
        if right - left > gap:
            moment = left + interval
            while moment < right - interval // 2:
                if touches(moment):
                    missing.append(moment)
                moment += interval
    moment = near[-1] + interval
    while moment <= hi + tol and payable(moment):
        if touches(moment):
            missing.append(moment)
        moment += interval
    if (near[0] - lo > gap and payable(lo + 1)) or (hi - near[-1] > gap and hi == end):
        reason = "no_settlement_near_window_edge"
    elif missing:
        reason = "expected_settlement_missing"
    else:
        reason = None
    return {"status": FUNDING_INCOMPLETE if reason else FUNDING_COMPLETE, "reason": reason,
            "missing_ms": sorted(set(missing)), "basis": "assumed_interval"}


def _observed_coverage(near: List[int], spans: List[int], lo: int, hi: int, touches, payable) -> Dict[str, Any]:
    """Coverage when every nearby settlement says how long its period lasted.

    A settlement at *t* whose period lasted *h* had a predecessor at ``t - h``;
    if that falls in the window it must be stored. Before the first and after the
    last stored settlement the nearest observed interval is assumed to continue.
    A stored settlement between a predecessor and its successor contradicts the
    schedule and makes the window ``conflicting``.
    """
    tol = _SETTLEMENT_TOLERANCE_MS
    same = 120_000

    def stored(moment: int) -> bool:
        index = bisect_right(near, moment + same)
        return index > 0 and abs(near[index - 1] - moment) <= same

    missing: List[int] = []
    off_schedule: List[int] = []
    for position, (moment, span) in enumerate(zip(near, spans)):
        previous = moment - span
        if position > 0 and near[position - 1] > previous + same and touches(near[position - 1]):
            off_schedule.append(near[position - 1])
        if touches(previous) and not stored(previous):
            missing.append(previous)
    moment = near[0] - spans[0]
    while moment > lo - tol and payable(moment):
        moment -= spans[0]
        if touches(moment) and not stored(moment):
            missing.append(moment)
    moment = near[-1] + spans[-1]
    while moment <= hi + tol and payable(moment):
        if touches(moment):
            missing.append(moment)
        moment += spans[-1]
    if off_schedule:
        return {"status": FUNDING_CONFLICTING, "reason": "settlement_off_observed_schedule",
                "missing_ms": sorted(set(missing)), "conflict_ms": sorted(set(off_schedule)),
                "basis": "observed_intervals"}
    reason = "expected_settlement_missing" if missing else None
    return {"status": FUNDING_INCOMPLETE if reason else FUNDING_COMPLETE, "reason": reason,
            "missing_ms": sorted(set(missing)), "basis": "observed_intervals"}


def attach_realized_funding(
    store: Any,
    records: List[Dict[str, Any]],
    start_field: str,
    end_field: str,
) -> None:
    """Gắn tổng funding LONG thực tế trong (entry, exit].

    Chỉ gắn số khi lịch sử settlement phủ đủ cửa sổ (xem ``funding_coverage``);
    thiếu một kỳ ở giữa, đầu hoặc cuối thì tổng là None với trạng thái
    ``incomplete``, không bao giờ là một con số nhỏ hơn. Nguồn mâu thuẫn trong
    cửa sổ cho trạng thái ``conflicting``; ngoài thời gian niêm yết là 0 đã xác
    nhận (funding-schedule-v1).
    """
    if not records:
        return
    bounds: dict[tuple, tuple] = {}
    for record in records:
        record["realized_funding_rate_sum_long"] = None
        record["realized_funding_status"] = None
        start, end = record.get(start_field), record.get(end_field)
        if start is None or end is None:
            continue
        gap = _max_funding_gap_ms(record.get("funding_interval_hours"))
        key = (str(record.get("exchange")), _canonical_contract_symbol(str(record.get("symbol"))))
        low, high = int(start) - int(gap), int(end) + int(gap)
        lower, upper = bounds.get(key, (low, high))
        bounds[key] = (min(lower, low), max(upper, high))
    if not bounds:
        return

    histories: Dict[tuple, List[tuple]] = {key: [] for key in bounds}
    aliases: dict[tuple, list[str]] = {key: [] for key in bounds}
    schedules: Dict[tuple, Dict[str, Any]] = {}
    with store._connect() as conn:
        for row in conn.execute("SELECT DISTINCT exchange, symbol FROM funding_rates").fetchall():
            key = (str(row["exchange"]), _canonical_contract_symbol(str(row["symbol"])))
            if key in aliases:
                aliases[key].append(str(row["symbol"]))
        for key, (lower, upper) in bounds.items():
            schedules[key] = funding_schedule.schedule_for(
                conn, key[0], aliases[key] or [key[1]], lower, upper)
            if not aliases[key]:
                continue
            rows = []
            for alias in aliases[key]:
                rows.extend(conn.execute(
                    """SELECT funding_time_ms, funding_rate FROM funding_rates
                       WHERE exchange=? AND symbol=?
                         AND funding_time_ms>=? AND funding_time_ms<=?
                       ORDER BY funding_time_ms""",
                    (key[0], alias, lower, upper),
                ).fetchall())
            histories[key] = sorted((
                (int(row["funding_time_ms"]), float(row["funding_rate"]))
                for row in rows
            ), key=lambda item: item[0])
    indexed_histories: Dict[tuple, tuple] = {}
    for key, history in histories.items():
        timestamps = [item[0] for item in history]
        cumulative = [0.0]
        for _, rate in history:
            cumulative.append(cumulative[-1] + rate)
        indexed_histories[key] = (timestamps, cumulative)
    for record in records:
        start, end = record.get(start_field), record.get(end_field)
        if start is None or end is None:
            continue
        key = (str(record.get("exchange")), _canonical_contract_symbol(str(record.get("symbol"))))
        schedule = schedules.get(key)
        if not aliases.get(key):
            # No settlement history at all; only a window outside the listed life
            # is known to have none.
            outside = funding_coverage([], int(start), int(end), record.get("funding_interval_hours"),
                                       schedule=schedule)
            if outside.get("basis") == "outside_listed_life":
                record["realized_funding_status"] = FUNDING_COMPLETE
                record["realized_funding_rate_sum_long"] = 0.0
            else:
                record["realized_funding_status"] = (
                    FUNDING_CONFLICTING if outside["status"] == FUNDING_CONFLICTING else FUNDING_NO_HISTORY)
            continue
        timestamps, cumulative = indexed_histories.get(key, ([], [0.0]))
        coverage = funding_coverage(timestamps, int(start), int(end), record.get("funding_interval_hours"),
                                    schedule=schedule)
        record["realized_funding_status"] = coverage["status"]
        if coverage["status"] != FUNDING_COMPLETE:
            continue
        first_index = bisect_right(timestamps, int(start))
        last_index = bisect_right(timestamps, int(end))
        record["realized_funding_rate_sum_long"] = (
            cumulative[last_index] - cumulative[first_index]
        )


def realized_funding_between(
    store: Any,
    exchange: str,
    symbol: str,
    start_ms: int,
    end_ms: int,
    funding_interval_hours: Any = None,
) -> Optional[float]:
    """Tổng funding LONG thật trong (start, end]; None nếu lịch sử không phủ đủ."""
    record = {"exchange": exchange, "symbol": symbol, "start": int(start_ms),
              "end": int(end_ms), "funding_interval_hours": funding_interval_hours}
    attach_realized_funding(store, [record], "start", "end")
    return record["realized_funding_rate_sum_long"]


def load_training_frame(
    store: Any,
    feature_order: Sequence[str],
    *,
    strategy_version: Optional[str] = None,
) -> pd.DataFrame:
    strategy_filter = " AND strategy_version=?" if strategy_version else ""
    params: Sequence[Any] = (strategy_version,) if strategy_version else ()
    with store._connect() as conn:
        rows = conn.execute(
            f"""
            SELECT sample_id, exchange, symbol, timeframe, event_time_ms, outcome_time_ms,
                   feature_json, feature_schema_version, feature_missing_json, sample_source, research_only,
                   label, sample_weight, future_return_pct,
                   realized_return_pct, funding_rate, funding_rate_mean,
                   funding_interval_hours, next_funding_time_ms,
                   mark_index_basis_pct
            FROM signal_samples
            WHERE label_status='RESOLVED' AND label IS NOT NULL
            {strategy_filter}
            ORDER BY event_time_ms, symbol
            """,
            params,
        ).fetchall()
    records: List[Dict[str, Any]] = []
    rejected = {"invalid_feature_json": 0, "unknown_schema": 0}
    for row in rows:
        if row["feature_schema_version"] not in (None, LEGACY_SCHEMA_VERSION, FEATURE_SCHEMA_VERSION):
            rejected['unknown_schema'] += 1
            continue
        try:
            features = json.loads(row["feature_json"])
        except (TypeError, ValueError):
            rejected['invalid_feature_json'] += 1
            continue
        if not isinstance(features, dict):
            rejected['invalid_feature_json'] += 1
            continue
        interval_ms = timeframe_to_milliseconds(row["timeframe"])
        outcome_time_ms = row["outcome_time_ms"]
        holding_ms = (
            int(outcome_time_ms) - int(row["event_time_ms"]) + interval_ms
            if outcome_time_ms is not None
            else interval_ms
        )
        record = {
            "sample_id": row["sample_id"],
            "exchange": row["exchange"],
            "symbol": row["symbol"],
            "timeframe": row["timeframe"],
            "sample_source": row["sample_source"],
            "research_only": bool(row["research_only"]),
            "feature_schema_version": row["feature_schema_version"] or LEGACY_SCHEMA_VERSION,
            "missing_features": [name for name in feature_order if finite_feature(features.get(name)) is None],
            "event_time_ms": row["event_time_ms"],
            "outcome_time_ms": outcome_time_ms,
            "label_available_at_ms": int(outcome_time_ms) + interval_ms if outcome_time_ms is not None else None,
            "label": int(row["label"]),
            "sample_weight": float(row["sample_weight"]),
            "future_return_pct": float(row["future_return_pct"] or 0.0),
            "realized_return_pct": float(row["realized_return_pct"] or 0.0),
            "holding_hours": max(interval_ms, holding_ms) / 3_600_000,
            "funding_rate": _finite(row["funding_rate"]),
            "funding_rate_mean": _finite(row["funding_rate_mean"]),
            "funding_interval_hours": _finite(row["funding_interval_hours"]),
            "next_funding_time_ms": _finite(row["next_funding_time_ms"]),
            "mark_index_basis_pct": _finite(row["mark_index_basis_pct"]),
        }
        for name in feature_order:
            value = finite_feature(features.get(name))
            record[name] = float('nan') if value is None else value
        records.append(record)
    attach_realized_funding(store, records, "event_time_ms", "outcome_time_ms")
    frame = pd.DataFrame.from_records(records)
    frame.attrs['data_quality'] = {'rows_read': len(rows), 'accepted': len(records), 'rejected': rejected}
    return frame


def load_ambiguous_frame(
    store: Any,
    feature_order: Sequence[str],
    *,
    barrier_atr: float,
    strategy_version: Optional[str] = None,
    start_ms: Optional[int] = None,
    end_ms: Optional[int] = None,
) -> pd.DataFrame:
    """Samples whose first decisive bar touched both barriers.

    They carry no direction label, so training skips them, but a trade opened
    on one of them would have hit a barrier. Economic evaluation must count
    them as a loss of one barrier for either side (stop assumed first), or the
    backtest silently drops the most volatile, worst-case trades.
    """
    clauses = ["label_status='AMBIGUOUS'", "atr > 0", "current_price > 0"]
    params: List[Any] = []
    if strategy_version:
        clauses.append("strategy_version=?")
        params.append(strategy_version)
    if start_ms is not None:
        clauses.append("event_time_ms>=?")
        params.append(int(start_ms))
    if end_ms is not None:
        clauses.append("event_time_ms<=?")
        params.append(int(end_ms))
    with store._connect() as conn:
        rows = conn.execute(
            f"""SELECT sample_id, exchange, symbol, timeframe, event_time_ms, outcome_time_ms,
                       feature_json, feature_schema_version, atr, current_price,
                       funding_rate, funding_rate_mean, funding_interval_hours,
                       next_funding_time_ms
                FROM signal_samples WHERE {' AND '.join(clauses)}
                ORDER BY event_time_ms, symbol""",
            params,
        ).fetchall()
    records: List[Dict[str, Any]] = []
    for row in rows:
        if row["feature_schema_version"] not in (None, LEGACY_SCHEMA_VERSION, FEATURE_SCHEMA_VERSION):
            continue
        try:
            features = json.loads(row["feature_json"])
        except (TypeError, ValueError):
            continue
        if not isinstance(features, dict):
            continue
        interval_ms = timeframe_to_milliseconds(row["timeframe"])
        outcome = row["outcome_time_ms"]
        holding_ms = int(outcome) - int(row["event_time_ms"]) + interval_ms if outcome is not None else interval_ms
        record = {
            "sample_id": row["sample_id"], "exchange": row["exchange"], "symbol": row["symbol"],
            "timeframe": row["timeframe"], "event_time_ms": row["event_time_ms"],
            "outcome_time_ms": outcome, "label": 0, "sample_weight": 0.0,
            "realized_return_pct": float("nan"), "future_return_pct": float("nan"),
            "ambiguous_loss_pct": float(barrier_atr) * float(row["atr"]) / float(row["current_price"]) * 100.0,
            "holding_hours": max(interval_ms, holding_ms) / 3_600_000,
            "funding_rate": _finite(row["funding_rate"]),
            "funding_rate_mean": _finite(row["funding_rate_mean"]),
            "funding_interval_hours": _finite(row["funding_interval_hours"]),
            "next_funding_time_ms": _finite(row["next_funding_time_ms"]),
        }
        for name in feature_order:
            value = finite_feature(features.get(name))
            record[name] = float("nan") if value is None else value
        records.append(record)
    return pd.DataFrame.from_records(records)


def load_plan_outcomes(
    store: Any,
    *,
    plan_policy_version: Optional[str] = None,
    sample_source: Optional[str] = None,
    strategy_version: Optional[str] = None,
    limit: Optional[int] = None,
) -> pd.DataFrame:
    policy_version = plan_policy_version or TRADE_LIFECYCLE.policy_version
    clauses: List[str] = []
    params: List[Any] = [policy_version]
    if sample_source:
        clauses.append("s.sample_source=?")
        params.append(str(sample_source))
    if strategy_version:
        clauses.append("s.strategy_version=?")
        params.append(str(strategy_version))
    extra_where = "".join(f" AND {clause}" for clause in clauses)
    bounded_limit = max(1, int(limit)) if limit is not None else None
    order_direction = "DESC" if bounded_limit is not None else "ASC"
    limit_clause = " LIMIT ?" if bounded_limit is not None else ""
    if bounded_limit is not None:
        params.append(bounded_limit)
    with store._connect() as conn:
        rows = conn.execute(
            """
            SELECT s.exchange, s.symbol, s.timeframe, s.event_time_ms,
                   s.strategy_version, e.policy_version AS plan_policy_version,
                   s.sample_source, s.research_only,
                   s.feature_json, s.regime_version, s.market_regime,
                   s.trend_regime, s.volatility_regime, s.regime_quality,
                   s.total_score, s.verdict,
                   s.current_price, s.atr, s.side,
                   s.entry_low, s.entry_high, s.entry_price, s.stop_loss,
                   s.take_profit_1, s.setup_score, s.actionable,
                   e.plan_status, e.plan_r_multiple, e.fill_time_ms,
                   e.actual_entry_price, e.entry_touch_time_ms,
                   e.confirmation_time_ms, e.partial_time_ms, e.wait_bars,
                   e.holding_bars, e.mfe_r, e.mae_r, e.outcome_time_ms,
                   e.mfe_pct, e.mae_pct, s.funding_rate,
                   s.funding_rate_mean, s.funding_interval_hours,
                   s.next_funding_time_ms, s.funding_cost_pct,
                   s.funding_adjusted_rr1, s.mark_index_basis_pct
            FROM plan_evaluations e
            JOIN signal_samples s ON s.sample_id=e.sample_id
            WHERE s.side IS NOT NULL AND e.policy_version=?
              AND e.plan_status NOT IN ('PENDING', 'WAIT_ENTRY', 'QUARANTINED_POLICY')
              AND (e.policy_version NOT IN ('confirmed-partial-v1', 'rr-guard-v1')
                   OR e.fill_time_ms IS NULL OR e.confirmation_time_ms=e.fill_time_ms)
            """ + extra_where + f"""
            ORDER BY s.event_time_ms {order_direction}, s.symbol
            {limit_clause}
            """,
            params,
        ).fetchall()
    records = [dict(row) for row in rows]
    if bounded_limit is not None:
        records.sort(
            key=lambda item: (
                int(item.get("event_time_ms") or 0),
                str(item.get("symbol") or ""),
            )
        )
    for record in records:
        outcome_ms = record.get("outcome_time_ms")
        try:
            interval_ms = timeframe_to_milliseconds(str(record.get("timeframe")))
        except (TypeError, ValueError):
            interval_ms = 0
        record["funding_exit_time_ms"] = (
            int(outcome_ms) + interval_ms if outcome_ms is not None else None
        )
    attach_realized_funding(
        store, records, "fill_time_ms", "funding_exit_time_ms"
    )
    return pd.DataFrame.from_records(records)


def load_paper_trade_outcomes(
    store: Any,
    *,
    strategy_version: Optional[str] = None,
    policy_version: Optional[str] = None,
    include_no_fill: bool = False,
    limit: Optional[int] = None,
) -> pd.DataFrame:
    terminal_statuses = (
        "'TP1', 'SL', 'SL_CONSERVATIVE', 'SL_AFTER_PARTIAL', "
        "'BREAKEVEN', 'BREAKEVEN_AFTER_PARTIAL', 'TIME_STOP', "
        "'TIME_STOP_AFTER_PARTIAL', 'OPEN_EXPIRED', 'OPEN_EXPIRED_PARTIAL'"
    )
    if include_no_fill:
        terminal_statuses += ", 'NO_FILL_EXPIRED', 'NO_CONFIRMATION_EXPIRED'"
    clauses = [f"status IN ({terminal_statuses})"]
    if not include_no_fill:
        clauses.insert(0, "fill_time_ms IS NOT NULL")
    params: List[Any] = []
    if strategy_version:
        clauses.append("strategy_version=?")
        params.append(strategy_version)
    if policy_version:
        clauses.append("policy_version=?")
        params.append(policy_version)
    bounded_limit = max(1, int(limit)) if limit is not None else None
    order_direction = "DESC" if bounded_limit is not None else "ASC"
    limit_clause = "LIMIT ?" if bounded_limit is not None else ""
    if bounded_limit is not None:
        params.append(bounded_limit)
    with store._connect() as conn:
        rows = conn.execute(
            f"""
            SELECT paper_trade_id, exchange, symbol, timeframe,
                   signal_time_ms AS event_time_ms,
                   strategy_version, policy_version AS plan_policy_version,
                   feature_json, regime_version, market_regime,
                   trend_regime, volatility_regime, regime_quality,
                   total_score, verdict,
                   current_price_at_signal AS current_price,
                   atr_at_signal AS atr, side, entry_low, entry_high,
                   planned_entry AS entry_price, stop_loss, take_profit_1,
                   take_profit_2, setup_score, setup_grade, 1 AS actionable,
                   status AS plan_status, gross_r AS plan_r_multiple,
                   net_r AS observed_net_r,
                   fill_time_ms, actual_entry_price, entry_touch_time_ms,
                   confirmation_time_ms, partial_time_ms, wait_bars,
                   holding_bars, mfe_r, mae_r,
                   COALESCE(terminal_at_ms, exit_time_ms) AS outcome_time_ms,
                   terminal_known_at_ms, last_evaluated_ms, updated_at_ms, execution_model,
                   decision_snapshot_version, signal_decided_at_ms,
                   decision_funding_cost_pct, decision_spread_bps,
                   decision_bid_depth, decision_ask_depth,
                   mfe_pct, mae_pct, funding_rate, funding_rate_mean,
                   funding_interval_hours, next_funding_time_ms,
                   funding_cost_pct, funding_adjusted_rr1,
                   mark_index_basis_pct, realized_funding_rate_sum_long,
                   best_bid_at_signal, best_ask_at_signal,
                   spread_bps_at_signal, order_book_observed_at_ms,
                   bid_depth_notional_at_signal,
                   ask_depth_notional_at_signal,
                   order_book_imbalance_at_signal,
                   liquidity_persistence_json,
                   economic_target_version, economic_model_run_id,
                   economic_fill_probability,
                   economic_profit_probability,
                   economic_expected_net_r, economic_prediction_mode,
                   'paper_tracker' AS outcome_source
            FROM paper_trades
            WHERE {' AND '.join(clauses)}
            ORDER BY signal_time_ms {order_direction}, symbol
            {limit_clause}
            """,
            params,
        ).fetchall()
    records = [dict(row) for row in rows]
    if bounded_limit is not None:
        records.sort(
            key=lambda item: (
                int(item.get("event_time_ms") or 0),
                str(item.get("symbol") or ""),
            )
        )
    for record in records:
        interval_ms = timeframe_to_milliseconds(str(record["timeframe"]))
        # Pre-migration quote expirations wrote the quote and receipt clocks
        # but had no exit. Never infer a terminal date from the setup alone.
        if (record["outcome_time_ms"] is None and record["plan_status"] == "NO_FILL_EXPIRED"
                and record["execution_model"] == "bid-ask-single-entry-v1"
                and record["last_evaluated_ms"] is not None
                and record["last_evaluated_ms"] > record["event_time_ms"]
                and record["updated_at_ms"] is not None):
            record["outcome_time_ms"] = record["last_evaluated_ms"]
            record["terminal_known_at_ms"] = max(record["updated_at_ms"], record["last_evaluated_ms"])
        record["funding_exit_time_ms"] = (
            int(record["outcome_time_ms"]) + (0 if record["terminal_known_at_ms"] is not None else interval_ms)
            if record.get("outcome_time_ms") is not None
            else None
        )
    return pd.DataFrame.from_records(records)


def load_paper_trade_plans(
    store: Any,
    *,
    strategy_version: Optional[str] = None,
    policy_version: Optional[str] = None,
    terminal_only: bool = True,
) -> pd.DataFrame:
    terminal_statuses = (
        "'TP1', 'SL', 'SL_CONSERVATIVE', 'SL_AFTER_PARTIAL', "
        "'BREAKEVEN', 'BREAKEVEN_AFTER_PARTIAL', 'TIME_STOP', "
        "'TIME_STOP_AFTER_PARTIAL', 'OPEN_EXPIRED', "
        "'OPEN_EXPIRED_PARTIAL', 'NO_FILL_EXPIRED', "
        "'NO_CONFIRMATION_EXPIRED'"
    )
    clauses: List[str] = []
    params: List[Any] = []
    if terminal_only:
        clauses.append(f"status IN ({terminal_statuses})")
    if strategy_version:
        clauses.append("strategy_version=?")
        params.append(strategy_version)
    if policy_version:
        clauses.append("policy_version=?")
        params.append(policy_version)
    where = "WHERE " + " AND ".join(clauses) if clauses else ""
    with store._connect() as conn:
        rows = conn.execute(
            f"""
            SELECT paper_trade_id, exchange, symbol, timeframe,
                   strategy_type, execution_model, signal_decided_at_ms, fill_eligible_at_ms,
                   CASE WHEN decision_snapshot_version=1 THEN decision_spread_bps
                        ELSE spread_bps_at_signal END AS spread_bps_at_signal,
                   partial_fraction_applied AS observed_partial_fraction,
                   net_r AS observed_net_r, cost_r AS observed_cost_r,
                   signal_time_ms AS event_time_ms, strategy_version,
                   policy_version AS source_policy_version,
                   tracking_horizon_bars, require_retest_confirmation,
                   entry_expiry_bars, confirmation_max_bars,
                   partial_tp_r, partial_tp_fraction,
                   break_even_trigger_r, time_stop_bars,
                   time_stop_min_mfe_r, side, entry_low, entry_high,
                   planned_entry AS entry_price, stop_loss, take_profit_1,
                   take_profit_2, current_price_at_signal AS current_price,
                   atr_at_signal AS atr, setup_score, setup_grade,
                   total_score, verdict, feature_json, regime_version,
                   market_regime, trend_regime, volatility_regime,
                   regime_quality, funding_rate,
                   funding_rate_mean, funding_interval_hours,
                   next_funding_time_ms, funding_cost_pct,
                   funding_adjusted_rr1, mark_index_basis_pct,
                   status AS observed_plan_status,
                   gross_r AS observed_plan_r_multiple,
                   fill_time_ms AS observed_fill_time_ms,
                   actual_entry_price AS observed_actual_entry_price,
                   entry_touch_time_ms AS observed_entry_touch_time_ms,
                   confirmation_time_ms AS observed_confirmation_time_ms,
                   partial_time_ms AS observed_partial_time_ms,
                   wait_bars AS observed_wait_bars,
                   holding_bars AS observed_holding_bars,
                   mfe_pct AS observed_mfe_pct,
                   mae_pct AS observed_mae_pct,
                   mfe_r AS observed_mfe_r, mae_r AS observed_mae_r,
                   exit_time_ms AS observed_outcome_time_ms,
                   realized_funding_rate_sum_long AS
                       observed_realized_funding_rate_sum_long
            FROM paper_trades
            {where}
            ORDER BY signal_time_ms, symbol, paper_trade_id
            """,
            params,
        ).fetchall()
    return pd.DataFrame.from_records([dict(row) for row in rows])


def backfill_regime_tags(
    store: Any,
    *,
    config: Any,
    strategy_version: Optional[str] = None,
    max_rows: int = 500,
) -> Dict[str, Any]:
    bounded = max(0, int(max_rows))
    version = effective_regime_version(config)
    if bounded == 0:
        return {
            "classifier_version": version,
            "max_rows": 0,
            "selected": 0,
            "updated": 0,
            "by_table": {"signal_samples": 0, "paper_trades": 0},
            "bounded": True,
        }

    sample_strategy = " AND strategy_version=?" if strategy_version else ""
    paper_strategy = " AND strategy_version=?" if strategy_version else ""
    params: List[Any] = [version]
    if strategy_version:
        params.append(str(strategy_version))
    params.append(version)
    if strategy_version:
        params.append(str(strategy_version))
    params.append(bounded)

    by_table = {"signal_samples": 0, "paper_trades": 0}
    with store._connect() as conn:
        rows = conn.execute(
            f"""
            SELECT table_name, row_id, event_time_ms, feature_json, side
            FROM (
                SELECT 'signal_samples' AS table_name,
                       CAST(sample_id AS TEXT) AS row_id,
                       event_time_ms, feature_json, side
                FROM signal_samples
                WHERE COALESCE(regime_version, '') != ?{sample_strategy}
                UNION ALL
                SELECT 'paper_trades' AS table_name,
                       paper_trade_id AS row_id,
                       signal_time_ms AS event_time_ms, feature_json, side
                FROM paper_trades
                WHERE COALESCE(regime_version, '') != ?{paper_strategy}
            )
            ORDER BY event_time_ms ASC, table_name ASC, row_id ASC
            LIMIT ?
            """,
            params,
        ).fetchall()
        sample_updates = []
        paper_updates = []
        for row in rows:
            values = classify_regime(
                row["feature_json"], side=row["side"], config=config
            ).storage_values()
            update = (
                values["regime_version"],
                values["market_regime"],
                values["trend_regime"],
                values["volatility_regime"],
                values["regime_quality"],
                row["row_id"],
            )
            if row["table_name"] == "signal_samples":
                sample_updates.append(update)
            else:
                paper_updates.append(update)
        if sample_updates:
            conn.executemany(
                """
                UPDATE signal_samples
                SET regime_version=?, market_regime=?, trend_regime=?,
                    volatility_regime=?, regime_quality=?
                WHERE sample_id=?
                """,
                sample_updates,
            )
        if paper_updates:
            conn.executemany(
                """
                UPDATE paper_trades
                SET regime_version=?, market_regime=?, trend_regime=?,
                    volatility_regime=?, regime_quality=?
                WHERE paper_trade_id=?
                """,
                paper_updates,
            )
        by_table["signal_samples"] = len(sample_updates)
        by_table["paper_trades"] = len(paper_updates)

    return {
        "classifier_version": version,
        "max_rows": bounded,
        "selected": int(len(rows)),
        "updated": int(sum(by_table.values())),
        "by_table": by_table,
        "bounded": True,
    }


def label_stats(store: Any, strategy_version: str) -> Dict[str, Optional[int]]:
    with store._connect() as conn:
        row = conn.execute(
            """
            SELECT COUNT(*) AS labeled, MIN(event_time_ms) AS first_ms,
                   MAX(event_time_ms) AS last_ms
            FROM signal_samples
            WHERE label_status='RESOLVED' AND label IS NOT NULL
              AND strategy_version=?
            """,
            (strategy_version,),
        ).fetchone()
    return {
        "labeled": int(row["labeled"]),
        "first_ms": row["first_ms"],
        "last_ms": row["last_ms"],
    }


def plan_evaluation_stats(
    store: Any, strategy_version: str, policy_version: str
) -> Dict[str, Optional[int]]:
    with store._connect() as conn:
        row = conn.execute(
            """
            SELECT COUNT(*) AS filled, MIN(s.event_time_ms) AS first_ms,
                   MAX(s.event_time_ms) AS last_ms
            FROM plan_evaluations e
            JOIN signal_samples s ON s.sample_id=e.sample_id
            WHERE s.strategy_version=? AND e.policy_version=?
              AND e.fill_time_ms IS NOT NULL
              AND e.outcome_time_ms IS NOT NULL
            """,
            (strategy_version, policy_version),
        ).fetchone()
    return {
        "filled": int(row["filled"]),
        "first_ms": row["first_ms"],
        "last_ms": row["last_ms"],
    }
