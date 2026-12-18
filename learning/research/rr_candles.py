"""Shared candle lifecycle and paired, settlement-aware R metrics."""

import sqlite3
from collections import Counter
from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any, Dict, List, Mapping, Optional

from learning.research.target_focus import clustered_mean
from learning.storage import datasets
from learning.tracking.helpers import RESOLVED_EXIT_STATUSES
from learning.tracking.trade_lifecycle import simulate_retest_plan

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
        if (int(stamp) != start + len(contiguous) * interval
                or any(_number(x) is None for x in (low, high, open_price, close))
                or not 0 < low <= min(open_price, close) <= max(open_price, close) <= high):
            break
        contiguous.append(dict(event_time_ms=int(stamp), open=open_price, high=high, low=low, close=close))
    return contiguous


def _arm(row, zone, bars, interval, policy, trading_pct):
    if not zone:
        return {"filled": False, "net_r": 0.0, "status": "REFUSED_NET_RR", "refused": True}
    low, high, centre = zone
    if row["side"] not in ("LONG", "SHORT"):
        raise ValueError("invalid side")
    direction = 1 if row["side"] == "LONG" else -1
    if (not 0 < low <= centre <= high
            or not direction * (centre - float(row["stop_loss"])) > 0
            or not direction * (float(row["take_profit_1"]) - centre) > 0):
        raise ValueError("invalid entry zone")
    plan = dict(row, entry_low=low, entry_high=high, planned_entry=centre, entry_price=centre)
    plan["fill_eligible_at_ms"] = max(int(row.get(k) or 0) for k in (
        "fill_eligible_at_ms", "signal_decided_at_ms"))
    path = simulate_retest_plan(plan, bars, interval_ms=interval, policy=policy)
    status = path["plan_status"]
    if status == "INVALID_PLAN":
        raise ValueError("invalid plan")
    start = path.get("fill_time_ms")
    if start is None:
        return {"filled": False, "net_r": 0.0, "status": status}
    if status not in RESOLVED_EXIT_STATUSES:
        raise ValueError("unresolved candle fill")
    entry = float(path["actual_entry_price"])
    risk_pct = abs(entry - float(row["stop_loss"])) / entry * 100.0
    if risk_pct <= 0:
        raise ValueError("invalid stop")
    end = int(path["outcome_time_ms"]) + interval
    partial = path.get("partial_time_ms")
    spans = [(end, 1.0)]
    fraction = float(policy.partial_tp_fraction)
    if partial is not None and 0 < fraction < 1 and int(partial) + interval < end:
        # A settlement at partial close still accrues on the entire position.
        spans = [(int(partial) + interval, fraction), (end, 1.0 - fraction)]
    windows = [dict(exchange=row["exchange"], symbol=row["symbol"], start=start, end=until,
                    weight=weight, funding_interval_hours=row.get("funding_interval_hours"))
               for until, weight in spans]
    return dict(filled=True, status=status, gross_r=float(path["plan_r_multiple"]),
                partial=partial is not None, windows=windows, risk_pct=risk_pct, trading_pct=trading_pct,
                sign=1 if row["side"] == "LONG" else -1,
                projection=_number(row.get("decision_funding_cost_pct")))


def _settle(conn, pairs, arms, expected_hours, skipped):
    """Attach settlements only AFTER all fill decisions. Drop the whole unmatched tuple."""
    windows = [w for p in pairs for arm in arms for w in p[arm].get("windows", [])]
    if windows and conn.execute("PRAGMA table_info(funding_rates)").fetchone():
        previous = conn.row_factory
        try:
            conn.row_factory = sqlite3.Row
            datasets.attach_realized_funding(SimpleNamespace(_connect=lambda: nullcontext(conn)),
                                             windows, "start", "end")
        finally:
            conn.row_factory = previous
    valid = []
    for pair in pairs:
        for name in arms:
            arm = pair[name]
            if not arm["filled"]:
                continue
            spans = arm.pop("windows")
            statuses = {w.get("realized_funding_status") for w in spans}
            if statuses == {datasets.FUNDING_COMPLETE}:
                funding = 100 * arm["sign"] * sum(
                    w["weight"] * w["realized_funding_rate_sum_long"] for w in spans)
                arm["funding"] = "measured"
            elif statuses <= {None, datasets.FUNDING_NO_HISTORY}:
                hours = sum(w["weight"] * (w["end"] - w["start"]) / 3_600_000 for w in spans)
                funding = max(0.0, arm["projection"] or 0.0) * hours / pair.get("expected_hours", expected_hours)
                arm["funding"] = "estimated" if arm["projection"] is not None else "unknown"
            else:
                skipped["funding_gap_or_conflict"] += 1
                break
            arm["funding_pct"] = funding
            arm["cost_r"] = (arm["trading_pct"] + funding) / arm["risk_pct"]
            arm["net_r"] = arm["gross_r"] - arm["cost_r"]
        else:
            valid.append(pair)
    return valid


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
        "outcomes": dict(Counter(i["status"] for i in items)),
        "funding": dict(Counter(i["funding"] for i in filled)),
        "funding_pct_sum": sum(i["funding_pct"] for i in filled),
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


def _paired(pairs: List[Dict[str, Any]], left="registered", right="rr_guard") -> Dict[str, Any]:
    if not pairs:
        return {"signals": 0}
    deltas = [p[right]["net_r"] - p[left]["net_r"] for p in pairs]
    mean, se = clustered_mean(deltas, [p["day"] for p in pairs])
    return {
        "signals": len(pairs),
        "days": len({p["day"] for p in pairs}),
        "delta_net_r_per_signal": mean,
        "standard_error": se,
        "ci95": None if se is None else [mean - 1.96 * se, mean + 1.96 * se],
    }
