"""rr-guard-replay-v1: the recorded signals, replayed with and without rr-guard-v1.

Each signal with a complete candle horizon is run through the candle lifecycle
engine twice on its own stored candles:

* ``registered``: the zone and exit policy stored with the signal;
* ``rr_guard``: the zone narrowed to fills that clear the minimum net
  reward:risk (or the signal refused, which earns 0R), and the whole position
  taken at the target, with the signal's other settings unchanged.

Both arms pay the same estimated costs: fee and slippage (at least half the
spread at the signal) on both legs, plus funding the side owes, pro-rated over
the holding time. A signal that does not fill earns 0R. The paired difference
per signal is averaged with a standard error clustered by UTC day.

Signals the live quote matcher filled (scalp) are approximated on candles.
This is research evidence on past signals, not a forecast; read-only.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, List, Mapping, Optional

from learning.execution import rr_guard
from learning.execution.simulator import effective_slippage_bps
from learning.research.target_focus import DAY_MS, clustered_mean
from learning.storage.data_quality import timeframe_to_milliseconds
from learning.tracking.trade_lifecycle import simulate_retest_plan

RR_GUARD_REPLAY_VERSION = "rr-guard-replay-v1"
POLICY_FIELDS = {
    "require_retest_confirmation": bool,
    "entry_expiry_bars": int,
    "confirmation_max_bars": int,
    "partial_tp_r": float,
    "partial_tp_fraction": float,
    "break_even_trigger_r": float,
    "time_stop_bars": int,
    "time_stop_min_mfe_r": float,
}
TRADE_COLUMNS = (
    "paper_trade_id", "exchange", "symbol", "timeframe", "signal_time_ms", "tracking_horizon_bars",
    "side", "entry_low", "entry_high", "planned_entry", "stop_loss", "take_profit_1",
    "strategy_type", "policy_version", "spread_bps_at_signal", "funding_cost_pct", "dca_count",
    "fill_eligible_at_ms", "net_r", "status", *POLICY_FIELDS,
)


def _number(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def _policy(row: Mapping[str, Any], defaults: Any, **overrides: Any) -> SimpleNamespace:
    values = {"policy_version": str(row.get("policy_version") or defaults.policy_version)}
    for name, kind in POLICY_FIELDS.items():
        raw = row.get(name)
        values[name] = kind(raw) if raw is not None else getattr(defaults, name)
    values.update(overrides)
    return SimpleNamespace(**values)


def _bars(conn: Any, row: Mapping[str, Any], interval: int, horizon: int) -> List[Dict[str, Any]]:
    start = int(row["signal_time_ms"])
    rows = conn.execute(
        "SELECT event_time_ms, open, high, low, close FROM bars WHERE exchange=? AND symbol=? "
        "AND timeframe=? AND event_time_ms>=? AND event_time_ms<? ORDER BY event_time_ms",
        (row["exchange"], row["symbol"], row["timeframe"], start, start + horizon * interval),
    ).fetchall()
    contiguous: List[Dict[str, Any]] = []
    for stamp, open_price, high, low, close in rows:
        if int(stamp) != start + len(contiguous) * interval:
            break
        contiguous.append(dict(event_time_ms=int(stamp), open=open_price, high=high, low=low, close=close))
    return contiguous


def _net(result: Mapping[str, Any], row: Mapping[str, Any], *, cost_pct_trading: float,
         funding_pct: float, expected_hours: float, interval: int) -> Dict[str, Any]:
    entry = _number(result.get("actual_entry_price"))
    if result.get("fill_time_ms") is None or entry is None:
        return {"filled": False, "net_r": 0.0, "status": result.get("plan_status")}
    risk_pct = abs(entry - float(row["stop_loss"])) / entry * 100.0
    holding_hours = (_number(result.get("holding_bars")) or 0.0) * interval / 3_600_000.0
    funding = max(0.0, funding_pct) * holding_hours / max(expected_hours, 1e-9)
    cost_r = (cost_pct_trading + funding) / risk_pct if risk_pct > 0 else 0.0
    gross = _number(result.get("plan_r_multiple")) or 0.0
    return {"filled": True, "net_r": gross - cost_r, "gross_r": gross, "cost_r": cost_r,
            "status": result.get("plan_status"), "partial": result.get("partial_time_ms") is not None}


def _arm_summary(items: List[Dict[str, Any]], min_net_rr: float) -> Dict[str, Any]:
    nets = [item["net_r"] for item in items]
    filled = [item for item in items if item["filled"]]
    wins = [item["net_r"] for item in filled if item["net_r"] > 0]
    losses = [-item["net_r"] for item in filled if item["net_r"] < 0]
    average_win = sum(wins) / len(wins) if wins else None
    average_loss = sum(losses) / len(losses) if losses else None
    return {
        "signals": len(items),
        "fills": len(filled),
        "refused": sum(item.get("refused", False) for item in items),
        "fill_rate": len(filled) / len(items) if items else None,
        "net_r_per_signal": sum(nets) / len(nets) if nets else None,
        "net_r_per_fill": sum(i["net_r"] for i in filled) / len(filled) if filled else None,
        "win_rate_after_fill": len(wins) / len(filled) if filled else None,
        "average_win_net_r": average_win,
        "average_loss_net_r": average_loss,
        "payoff_ratio": average_win / average_loss if average_win is not None and average_loss else None,
        "wins_below_min_net_rr": sum(value < min_net_rr for value in wins),
        "fills_with_partial": sum(item.get("partial", False) for item in filled),
    }


def _paired(pairs: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not pairs:
        return {"signals": 0}
    deltas = [p["rr_guard"]["net_r"] - p["registered"]["net_r"] for p in pairs]
    mean, se = clustered_mean(deltas, [p["day"] for p in pairs])
    return {
        "signals": len(pairs),
        "days": len({p["day"] for p in pairs}),
        "delta_net_r_per_signal": mean,
        "standard_error": se,
        "ci95": None if se is None else [mean - 1.96 * se, mean + 1.96 * se],
    }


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
    if limit:
        sql += f" LIMIT {int(limit)}"
    cursor = conn.execute(sql, params)
    names = [description[0] for description in cursor.description]
    fee = float(getattr(learning, "fee_bps_per_side", 5.0))
    slippage = float(getattr(learning, "slippage_bps_per_side", 2.0))
    skipped = {"legacy_dca": 0, "incomplete_bars": 0, "invalid_plan": 0}
    pairs: List[Dict[str, Any]] = []
    for values in cursor.fetchall():
        row = dict(zip(names, values))
        if (_number(row.get("dca_count")) or 0) > 0:
            skipped["legacy_dca"] += 1
            continue
        try:
            interval = timeframe_to_milliseconds(str(row["timeframe"]))
        except ValueError:
            skipped["invalid_plan"] += 1
            continue
        horizon = int(_number(row.get("tracking_horizon_bars")) or 48)
        bars = _bars(conn, row, interval, horizon)
        if len(bars) < horizon:
            skipped["incomplete_bars"] += 1
            continue
        side = str(row["side"]).upper()
        low, high = sorted((float(row["entry_low"]), float(row["entry_high"])))
        stop, target = float(row["stop_loss"]), float(row["take_profit_1"])
        planned = _number(row.get("planned_entry"))
        planned = planned if planned is not None else (low + high) / 2
        funding_pct = _number(row.get("funding_cost_pct")) or 0.0
        spread = row.get("spread_bps_at_signal")
        trading_pct = 2.0 * (fee + effective_slippage_bps(slippage, spread)) / 100.0
        costs = dict(cost_pct_trading=trading_pct, funding_pct=funding_pct,
                     expected_hours=expected_holding_hours, interval=interval)
        try:
            registered = simulate_retest_plan(
                {**row, "entry_low": low, "entry_high": high, "planned_entry": planned,
                 "entry_price": planned},
                bars, interval_ms=interval, policy=_policy(row, lifecycle))
        except (TypeError, ValueError):
            skipped["invalid_plan"] += 1
            continue
        cost = rr_guard.cost_fraction(fee_bps_per_side=fee, slippage_bps_per_side=slippage,
                                      spread_bps=spread, adverse_funding_pct=max(0.0, funding_pct))
        zone = rr_guard.clip_zone(side, low, high, stop, target, cost, min_net_rr) if min_net_rr > 0 else (low, high)
        if zone is None:
            guarded = {"filled": False, "net_r": 0.0, "status": "REFUSED_NET_RR", "refused": True}
        else:
            centre = (zone[0] + zone[1]) / 2 if zone != (low, high) else planned
            result = simulate_retest_plan(
                {**row, "entry_low": zone[0], "entry_high": zone[1], "planned_entry": centre,
                 "entry_price": centre},
                bars, interval_ms=interval,
                policy=_policy(row, lifecycle, partial_tp_r=0.0, partial_tp_fraction=1.0))
            guarded = {**_net(result, row, **costs), "clipped": zone != (low, high)}
        pairs.append({
            "paper_trade_id": row.get("paper_trade_id"),
            "strategy_type": str(row.get("strategy_type") or "unknown"),
            "day": int(row["signal_time_ms"]) // DAY_MS,
            "stored_net_r": _number(row.get("net_r")),
            "registered": _net(registered, row, **costs),
            "rr_guard": guarded,
        })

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
        "min_net_rr": float(min_net_rr),
        "costs": {"fee_bps_per_side": fee, "slippage_bps_per_side": slippage},
        "skipped": skipped,
        "all": section(pairs),
        "strategy_type": {name: section(items) for name, items in sorted(by_type.items())},
    }
