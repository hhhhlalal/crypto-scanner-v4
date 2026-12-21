"""Offline PAPER stop-cost audit. No callbacks from the scanner or sizing engine.

Run on a consistent SQLite snapshot. One result per trade/account (or a
tracker-only row). Historical prices, costs and allocations are never rewritten.
The shadow ratio is a continuous upper bound, NOT an executable quantity.
"""
from __future__ import annotations

import argparse
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3

from learning.tracking.book_walk_entry import BOOK_WALK_MODEL
from learning.storage.data_quality import timeframe_to_milliseconds
from learning.execution.simulator import effective_slippage_bps


def _number(value):
    if value is None:
        return None
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("non-finite number")
    return value


def audit_stop(row, *, fee_bps, slip_bps, funding_bps_8h):
    """Compare ex-post tracker R with funded R and an ex-ante stop scenario."""
    if row["status"] not in ("SL", "SL_CONSERVATIVE") or row.get("partial_time_ms") is not None:
        raise ValueError("only full stops without partials")
    if any(not math.isfinite(x) or x < 0 for x in (fee_bps, slip_bps, funding_bps_8h)):
        raise ValueError("invalid cost assumption")
    entry, stop, price = (_number(row[k]) for k in ("actual_entry_price", "stop_loss", "exit_price"))
    if any(x is None or x <= 0 for x in (entry, stop, price)):
        raise ValueError("missing or invalid fill")
    direction = {"LONG": 1, "SHORT": -1}[row["side"]]
    risk = direction * (entry - stop)
    if risk <= 0:
        raise ValueError("invalid stop")
    quoted = row["execution_model"] == "bid-ask-single-entry-v1"
    walked = quoted and row["entry_fill_model"] == BOOK_WALK_MODEL
    slip = slip_bps if quoted else effective_slippage_bps(slip_bps, row["spread_bps_at_signal"])

    def trading_cost(exit_price):
        # Mirror _live_matching and _candle_evaluation; don't add spread to bid/ask.
        exit_basis = exit_price if quoted else entry
        return (entry * (fee_bps + (0. if walked else slip)) + exit_basis * (fee_bps + slip)) / 10_000.

    recorded = _number(row["cost_r"])
    funding_pct = _number(row["funding_cost_pct"])
    funding_r = None if funding_pct is None else entry * funding_pct / 100. / risk
    trading_r = trading_cost(price) / risk
    result = {
        "stop_distance_pct": risk / entry * 100.,
        "gross_r": _number(row["gross_r"]), "net_r": _number(row["net_r"]),
        "cost_r": recorded, "trading_r": trading_r, "funding_r": funding_r,
        "cost_residual_r": (recorded - trading_r - funding_r
                            if recorded is not None and funding_r is not None else None),
        "beyond_stop_r": direction * (stop - price) / risk,
        "funded_net_budget_r": None, "shadow_size_ratio": None, "shadow_stop_budget_r": None,
    }
    if row.get("allocation_status") != "CLOSED":
        return result

    budget = _number(row.get("risk_budget_usdt"))
    qty = _number(row.get("quantity"))
    net = _number(row.get("net_pnl_usdt"))
    if budget is None or budget <= 0:
        return result
    if net is not None:
        result["funded_net_budget_r"] = net / budget
    if qty is None or qty <= 0:
        return result
    # Only signal/fill-time inputs here. Do not use actual exit, funding, or PnL.
    hours = int(row["tracking_horizon_bars"]) * timeframe_to_milliseconds(row["timeframe"]) / 3_600_000.
    if hours <= 0:
        raise ValueError("invalid horizon")
    forecast = entry * funding_bps_8h / 10_000. * hours / 8.
    stop_loss = qty * (risk + trading_cost(stop) + forecast)
    ratio = min(1., budget / stop_loss)
    result.update(shadow_size_ratio=ratio, shadow_stop_budget_r=-ratio * stop_loss / budget)
    return result


def audit_snapshot(path, *, symbols=(), **costs):
    """Read only, never run schema migrations; absent funding/allocations stay null."""
    selected = {s.upper() for s in symbols}
    sql = """
        SELECT t.paper_trade_id, t.symbol, t.side, t.signal_time_ms, t.status,
               t.strategy_version, t.policy_version, t.execution_model, t.entry_fill_model,
               t.actual_entry_price, t.stop_loss, t.exit_price, t.spread_bps_at_signal,
               t.timeframe, t.tracking_horizon_bars, t.partial_time_ms,
               t.gross_r, t.net_r, t.cost_r, t.funding_cost_pct,
               p.account_id, p.allocation_status, p.quantity, p.risk_budget_usdt,
               p.net_pnl_usdt, p.estimated_costs_usdt
          FROM paper_trades t
          LEFT JOIN paper_portfolio_positions p ON t.paper_trade_id=p.paper_trade_id
         WHERE t.status IN ('SL','SL_CONSERVATIVE') AND t.partial_time_ms IS NULL
         ORDER BY t.signal_time_ms, t.paper_trade_id, p.account_id
    """
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        for row in conn.execute(sql):
            if selected and row["symbol"].split("/", 1)[0].upper() not in selected:
                continue
            data = dict(row)
            try:
                result = audit_stop(data, **costs)
            except (ValueError, TypeError, KeyError, OverflowError) as error:
                result = {"unverified": str(error)}
            yield {**data, **result}


if __name__ == "__main__":
    from learning.paper_lab.registry import guard
    guard()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--symbols", nargs="+", default=[])
    parser.add_argument("--fee-bps", type=float, required=True)
    parser.add_argument("--slip-bps", type=float, required=True)
    parser.add_argument("--funding-bps-8h", type=float, required=True)
    args = parser.parse_args()
    assumptions = dict(fee_bps=args.fee_bps, slip_bps=args.slip_bps, funding_bps_8h=args.funding_bps_8h)
    if any(not math.isfinite(x) or x < 0 for x in assumptions.values()):
        parser.error("fees, slippage and funding reserve must be finite and non-negative")
    for item in audit_snapshot(args.snapshot, symbols=args.symbols, **assumptions):
        print(json.dumps({"shadow_only": True, "assumptions": assumptions, **item}, allow_nan=False))
