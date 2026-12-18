"""rr-audit-v1: realized reward:risk of closed PAPER trades and where it leaks.

For each group (all trades, strategy type, policy version, and the paper
account's allocation status: funded, blocked by correlation or stress risk,
refused below the exchange minimum...) the report gives the
average net R of winners and losers, their ratio, how many winners booked less
than the minimum net reward:risk, and for trades that reached their target the
chain from the plan to the account:

    plan_rr_center      target distance / stop distance at the zone centre
    target_r_at_fill    the same at the actual fill (entry drift inside the zone)
    gross_r             what the exit booked before costs (partials, break-even)
    net_r               after fees, slippage and funding

The USDT section reads the paper account: net PnL of winning and losing
positions and their ratio, which is the figure the account shows.

Read-only; never writes to the database.
"""

from __future__ import annotations

import math
from typing import Any, Dict, Iterable, List, Mapping, Optional

from learning.tracking.helpers import OPEN_LIKE_STATUSES, RESOLVED_EXIT_STATUSES

RR_AUDIT_VERSION = "rr-audit-v1"
TARGET_STATUSES = frozenset({"TP1"})
CHAIN_FIELDS = ("plan_rr_center", "target_r_at_fill", "gross_r", "net_r")


def _number(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _mean(values: Iterable[Optional[float]]) -> Optional[float]:
    finite = [value for value in values if value is not None]
    return sum(finite) / len(finite) if finite else None


def _ratio(numerator: Optional[float], denominator: Optional[float]) -> Optional[float]:
    if numerator is None or denominator is None or denominator <= 0:
        return None
    return numerator / denominator


def _target_r(side: str, entry: Optional[float], stop: Optional[float], target: Optional[float]) -> Optional[float]:
    if entry is None or stop is None or target is None:
        return None
    sign = 1 if side == "LONG" else -1 if side == "SHORT" else 0
    risk, reward = sign * (entry - stop), sign * (target - entry)
    return reward / risk if sign and risk > 0 and reward > 0 else None


def _trade(row: Mapping[str, Any], min_net_rr: float) -> Dict[str, Any]:
    side = str(row.get("side") or "").upper()
    stop, target = _number(row.get("stop_loss")), _number(row.get("take_profit_1"))
    planned = _number(row.get("planned_entry"))
    low, high = _number(row.get("entry_low")), _number(row.get("entry_high"))
    if planned is None:
        planned = (low + high) / 2 if low is not None and high is not None else None
    fill = _number(row.get("actual_entry_price"))
    cost = _number(row.get("cost_r"))
    target_at_fill = _target_r(side, fill, stop, target)
    net_rr_at_fill = (
        (target_at_fill - cost) / (1 + cost)
        if target_at_fill is not None and cost is not None and cost > -1
        else None
    )
    return {
        "status": str(row.get("status") or "UNKNOWN"),
        "net_r": _number(row.get("net_r")),
        "gross_r": _number(row.get("gross_r")),
        "cost_r": cost,
        "plan_rr_center": _target_r(side, planned, stop, target),
        "target_r_at_fill": target_at_fill,
        "net_rr_at_fill": net_rr_at_fill,
        "outside_zone": None if None in (fill, low, high) else not low <= fill <= high,
        "centre_outside_zone": None if None in (planned, low, high) else not low <= planned <= high,
        "below_min_at_fill": None if net_rr_at_fill is None else net_rr_at_fill < min_net_rr,
        "partial": row.get("partial_time_ms") is not None,
    }


def summarize(trades: List[Dict[str, Any]], min_net_rr: float) -> Dict[str, Any]:
    """Realized reward:risk of one group of closed trades."""
    nets = [t["net_r"] for t in trades if t["net_r"] is not None]
    wins = [value for value in nets if value > 0]
    losses = [-value for value in nets if value < 0]
    average_win, average_loss = _mean(wins), _mean(losses)
    statuses: Dict[str, Dict[str, Any]] = {}
    for trade in trades:
        entry = statuses.setdefault(trade["status"], {"trades": 0, "net_r": []})
        entry["trades"] += 1
        if trade["net_r"] is not None:
            entry["net_r"].append(trade["net_r"])
    target_exits = [t for t in trades if t["status"] in TARGET_STATUSES]
    at_fill = [t["below_min_at_fill"] for t in trades if t["below_min_at_fill"] is not None]
    return {
        "trades": len(trades),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": len(wins) / len(nets) if nets else None,
        "average_win_net_r": average_win,
        "average_loss_net_r": average_loss,
        "payoff_ratio": _ratio(average_win, average_loss),
        "expectancy_net_r": _mean(nets),
        "wins_below_min_net_rr": sum(value < min_net_rr for value in wins),
        "share_of_wins_below_min_net_rr": (
            sum(value < min_net_rr for value in wins) / len(wins) if wins else None
        ),
        "average_cost_r": _mean(t["cost_r"] for t in trades),
        "trades_with_partial": sum(t["partial"] for t in trades),
        "fills_below_min_net_rr": sum(at_fill),
        "fills_outside_zone": sum(t["outside_zone"] is True for t in trades),
        "centres_outside_zone": sum(t["centre_outside_zone"] is True for t in trades),
        "share_of_fills_below_min_net_rr": sum(at_fill) / len(at_fill) if at_fill else None,
        "target_exits": {
            "trades": len(target_exits),
            **{field: _mean(t[field] for t in target_exits) for field in CHAIN_FIELDS},
        },
        "by_status": {
            status: {"trades": item["trades"], "average_net_r": _mean(item["net_r"])}
            for status, item in sorted(statuses.items())
        },
    }


def _columns(conn: Any, table: str) -> set:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


TRADE_COLUMNS = (
    "paper_trade_id", "strategy_type", "policy_version", "side", "status", "planned_entry",
    "entry_low", "entry_high", "stop_loss", "take_profit_1", "actual_entry_price",
    "gross_r", "cost_r", "net_r", "partial_time_ms", "fill_time_ms", "exit_time_ms",
)


def _closed_trades(conn: Any, since_ms: Optional[int]) -> List[Dict[str, Any]]:
    available = _columns(conn, "paper_trades")
    required = {"side", "status", "stop_loss", "take_profit_1", "net_r", "fill_time_ms"}
    missing = required - available
    if missing:
        raise ValueError("paper_trades thiếu cột: " + ", ".join(sorted(missing)))
    columns = [name for name in TRADE_COLUMNS if name in available]
    sql = (f"SELECT {', '.join(columns)} FROM paper_trades "
           "WHERE net_r IS NOT NULL AND fill_time_ms IS NOT NULL")
    params: List[Any] = sorted(RESOLVED_EXIT_STATUSES)
    sql += " AND status IN (" + ",".join("?" for _ in params) + ")"
    if since_ms is not None:
        if "exit_time_ms" not in available:
            raise ValueError("Thiếu exit_time_ms để lọc thời gian đóng lệnh")
        sql += " AND exit_time_ms >= ?"
        params.append(int(since_ms))
    cursor = conn.execute(sql, params)
    names = [description[0] for description in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


FUNDED = ("CLOSED", "OPEN")


def _allocations(conn: Any, account_id: Optional[str]) -> Dict[str, str]:
    """paper_trade_id -> allocation status; a funded row wins over a refusal."""
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "paper_portfolio_positions" not in tables:
        return {}
    available = _columns(conn, "paper_portfolio_positions")
    if not {"paper_trade_id", "allocation_status"} <= available:
        return {}
    sql = "SELECT paper_trade_id, allocation_status FROM paper_portfolio_positions"
    params: List[Any] = []
    if account_id is not None and "account_id" in available:
        sql += " WHERE account_id=?"
        params.append(account_id)
    found: Dict[str, str] = {}
    for trade_id, status in conn.execute(sql, params):
        status = str(status or "UNKNOWN")
        if str(trade_id) not in found or status in FUNDED:
            found[str(trade_id)] = status
    return found


def _account(conn: Any, account_id: Optional[str], since_ms: Optional[int]) -> Optional[Dict[str, Any]]:
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "paper_portfolio_positions" not in tables:
        return None
    available = _columns(conn, "paper_portfolio_positions")
    if not {"net_pnl_usdt", "allocation_status"} <= available:
        return None
    sql = "SELECT net_pnl_usdt FROM paper_portfolio_positions WHERE allocation_status='CLOSED'"
    params: List[Any] = []
    if account_id is not None and "account_id" in available:
        sql += " AND account_id=?"
        params.append(account_id)
    if since_ms is not None:
        if "closed_at_ms" not in available:
            return None
        sql += " AND closed_at_ms >= ?"
        params.append(int(since_ms))
    pnl = [value for value in (_number(row[0]) for row in conn.execute(sql, params)) if value is not None]
    wins = [value for value in pnl if value > 0]
    losses = [-value for value in pnl if value < 0]
    average_win, average_loss = _mean(wins), _mean(losses)
    return {
        "positions": len(pnl),
        "wins": len(wins),
        "losses": len(losses),
        "average_win_usdt": average_win,
        "average_loss_usdt": average_loss,
        "payoff_ratio": _ratio(average_win, average_loss),
        "net_pnl_usdt": sum(pnl),
    }


def audit(
    conn: Any, *, min_net_rr: float, since_ms: Optional[int] = None, account_id: Optional[str] = None
) -> Dict[str, Any]:
    """Report realized reward:risk of closed PAPER trades; ``conn`` is only read."""
    rows = _closed_trades(conn, since_ms)
    # An open position can carry an interim mark in net_r. Its final return is unknown.
    unresolved = {name: count for name, count in conn.execute(
        "SELECT status, COUNT(*) FROM paper_trades WHERE fill_time_ms IS NOT NULL GROUP BY status"
    ) if name in OPEN_LIKE_STATUSES}
    allocations = _allocations(conn, account_id)
    for row in rows:
        row["allocation_status"] = allocations.get(str(row.get("paper_trade_id")), "no_position")
    trades = [(row, _trade(row, min_net_rr)) for row in rows]
    groups: Dict[str, Dict[str, Any]] = {"all": summarize([t for _, t in trades], min_net_rr)}
    for key in ("strategy_type", "policy_version", "allocation_status"):
        buckets: Dict[str, List[Dict[str, Any]]] = {}
        for row, trade in trades:
            buckets.setdefault(str(row.get(key) or "unknown"), []).append(trade)
        groups[key] = {name: summarize(items, min_net_rr) for name, items in sorted(buckets.items())}
    return {
        "version": RR_AUDIT_VERSION,
        "min_net_rr": float(min_net_rr),
        "since_ms": since_ms,
        "groups": groups,
        "unresolved_fills": unresolved,
        "account": _account(conn, account_id, since_ms),
    }
