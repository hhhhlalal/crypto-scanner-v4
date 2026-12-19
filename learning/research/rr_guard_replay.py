"""Read-only candle comparisons. Quote executions have their own clock.

The registered population is selected after the gate. Only captured pre-gate
opportunities identify the entry and exit effects separately. Neither
comparison models capital allocation.
"""

from __future__ import annotations

from collections import Counter
from typing import Any, Dict, List, Optional

from learning.execution import rr_guard
from learning.execution.simulator import effective_slippage_bps
from learning.research.rr_candles import (
    POLICY_FIELDS, _arm, _arm_summary, _bars, _number, _paired, _policy, _settle,
)
from learning.research.rr_factorial import factorial
from learning.research.target_focus import DAY_MS
from learning.storage.data_quality import timeframe_to_milliseconds
from learning.tracking.helpers import RESOLVED_EXIT_STATUSES

RR_GUARD_REPLAY_VERSION = "rr-guard-replay-v2"
TRADE_COLUMNS = (
    "paper_trade_id", "exchange", "symbol", "timeframe", "signal_time_ms", "tracking_horizon_bars",
    "side", "entry_low", "entry_high", "planned_entry", "stop_loss", "take_profit_1",
    "strategy_type", "policy_version", "dca_count", "execution_model", "decision_snapshot_version",
    "decision_spread_bps", "decision_funding_cost_pct", "funding_interval_hours", "signal_decided_at_ms",
    "fill_eligible_at_ms", "net_r", "status", *POLICY_FIELDS,
)


def replay(
    conn: Any,
    *,
    learning: Any,
    lifecycle: Any,
    min_net_rr: float,
    expected_holding_hours: float = 12.0,
    since_ms: Optional[int] = None,
    limit: Optional[int] = None,
) -> Dict[str, Any]:
    """Replay every recorded signal with a complete horizon in both arms; ``conn`` is only read."""
    if expected_holding_hours <= 0:
        raise ValueError("expected holding hours must be positive")
    available = {row[1] for row in conn.execute("PRAGMA table_info(paper_trades)")}
    required = {"exchange", "symbol", "timeframe", "signal_time_ms", "side", "entry_low",
                "entry_high", "stop_loss", "take_profit_1"}
    missing = required - available
    if missing:
        raise ValueError("paper_trades thiếu cột: " + ", ".join(sorted(missing)))
    columns = [name for name in TRADE_COLUMNS if name in available]
    sql = f"SELECT {', '.join(columns)} FROM paper_trades"
    params: List[Any] = []
    if since_ms is not None:
        sql += " WHERE signal_time_ms >= ?"
        params.append(int(since_ms))
    sql += " ORDER BY signal_time_ms"
    if "paper_trade_id" in available:
        sql += ", paper_trade_id"
    if limit:
        sql += f" LIMIT {int(limit)}"
    cursor = conn.execute(sql, params)
    names = [description[0] for description in cursor.description]
    fee = float(getattr(learning, "fee_bps_per_side", 5.0))
    slippage = float(getattr(learning, "slippage_bps_per_side", 2.0))
    skipped = Counter(legacy_dca=0, incomplete_bars=0, invalid_plan=0, quote_execution=0)
    has_bars = bool(conn.execute("PRAGMA table_info(bars)").fetchone())
    quote_closed = []
    snapshots = Counter()
    pairs: List[Dict[str, Any]] = []
    for values in cursor.fetchall():
        row = dict(zip(names, values))
        if (_number(row.get("dca_count")) or 0) > 0:
            skipped["legacy_dca"] += 1
            continue
        row["side"] = str(row["side"]).upper()
        if (str(row.get("strategy_type")).upper() == "SCALP"
                or str(row.get("execution_model")).startswith("bid-ask")):
            skipped["quote_execution"] += 1
            if row.get("status") in RESOLVED_EXIT_STATUSES and _number(row.get("net_r")) is not None:
                quote_closed.append(float(row["net_r"]))
            continue
        if not has_bars:
            skipped["missing_bars"] += 1
            continue
        try:
            interval = timeframe_to_milliseconds(str(row["timeframe"]))
        except ValueError:
            skipped["invalid_plan"] += 1
            continue
        horizon = int(_number(row.get("tracking_horizon_bars")) or 48)
        bars = _bars(conn, row, interval, horizon)
        if horizon <= 0 or len(bars) < horizon:
            skipped["incomplete_bars"] += 1
            continue
        try:
            side = row["side"]
            low, high = sorted((float(row["entry_low"]), float(row["entry_high"])))
            stop, target = float(row["stop_loss"]), float(row["take_profit_1"])
            planned = _number(row.get("planned_entry")) or (low + high) / 2
            funding = _number(row.get("decision_funding_cost_pct"))
            spread = _number(row.get("decision_spread_bps"))
            trading_pct = 2.0 * (fee + effective_slippage_bps(slippage, spread)) / 100.0
            cost = rr_guard.cost_fraction(fee_bps_per_side=fee, slippage_bps_per_side=slippage,
                                          spread_bps=spread, adverse_funding_pct=max(0.0, funding or 0))
            edges = (rr_guard.clip_zone(side, low, high, stop, target, cost, min_net_rr)
                     if min_net_rr > 0 else (low, high))
            zone = None if edges is None else (*edges, planned if edges == (low, high) else sum(edges) / 2)
            registered = _arm(row, (low, high, planned), bars, interval, _policy(row, lifecycle), trading_pct)
            full = _policy(row, lifecycle, policy_version="rr-guard-v1", partial_tp_r=0.0, partial_tp_fraction=1.0)
            guarded = _arm(row, zone, bars, interval, full, trading_pct)
        except (TypeError, ValueError, OverflowError):
            skipped["invalid_plan"] += 1
            continue
        snapshots["complete" if spread is not None and funding is not None
                  and row.get("decision_snapshot_version") else "missing_or_partial"] += 1
        pairs.append(dict(strategy_type=str(row.get("strategy_type") or "unknown"),
                          day=int(row["signal_time_ms"]) // DAY_MS, registered=registered, rr_guard=guarded))

    pairs = _settle(conn, pairs, ("registered", "rr_guard"), expected_holding_hours, skipped)

    def section(items: List[Dict[str, Any]]) -> Dict[str, Any]:
        return {
            "registered": _arm_summary([p["registered"] for p in items], min_net_rr),
            "rr_guard": _arm_summary([p["rr_guard"] for p in items], min_net_rr),
            "paired": _paired(items),
        }

    by_type: Dict[str, List[Dict[str, Any]]] = {}
    for pair in pairs:
        by_type.setdefault(pair["strategy_type"], []).append(pair)
    return {
        "version": RR_GUARD_REPLAY_VERSION,
        "rr_guard_basis": "registered_zone_full_tp1_without_width_floor",
        "min_net_rr": float(min_net_rr),
        "costs": {"fee_bps_per_side": fee, "slippage_bps_per_side": slippage},
        "skipped": dict(skipped),
        "decision_snapshots_before_settlement": dict(snapshots),
        "quote_execution": {"closed": len(quote_closed), "basis": "stored_bid_ask_only",
                            "net_r_sum": sum(quote_closed)},
        "factorial": factorial(conn, since_ms, limit),
        "all": section(pairs),
        "strategy_type": {name: section(items) for name, items in sorted(by_type.items())},
    }
