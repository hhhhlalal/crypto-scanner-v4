"""Compare PAPER signal cohorts. Never infer pre-selection counts from registered trades."""
import json
from collections import Counter, defaultdict
from math import isfinite

from learning.evaluation.rr_audit import _columns, _mean, _number, _trade, summarize
from learning.execution import rr_guard, scalp_prices
from learning.execution.simulator import effective_slippage_bps
from learning.research.rr_candles import _arm, _arm_summary, _bars, _policy, _settle
from learning.storage.data_quality import timeframe_to_milliseconds
from learning.tracking.helpers import RESOLVED_EXIT_STATUSES


def _plans(row, minimum, cost):
    """All variants start at the *observed* zone, including any historical clipping."""
    return rr_guard.exit_zones(row["side"], row["entry_low"], row["entry_high"],
                               row["stop_loss"], row["take_profit_1"], cost, minimum,
                               row["partial_tp_r"], row["partial_tp_fraction"])


def _comparison(conn, rows, costs, lifecycle, minimum, hours):
    if minimum <= 0:
        return {"status": "guard_disabled"}
    floor = getattr(lifecycle, "wave_min_zone_atr", 0.)
    has_bars = bool(_columns(conn, "bars"))
    variants = ("fixed", "adaptive_exit_only", "adaptive", "full")
    # A reduced analysis copy can omit funding schedules while retaining
    # lifecycle rows. Keep paired fill counts without inventing net results.
    schedule_missing = bool(_columns(conn, "funding_rates") and _columns(conn, "contract_lifecycle")
                            and not all(_columns(conn, k) for k in
                                        ("funding_conflicts", "funding_interval_observations")))
    pairs, skipped = [], Counter()
    allowed = Counter({k: 0 for k in variants})
    too_narrow = Counter({k: 0 for k in variants})
    missing_atr = 0
    for row in rows:
        spread = _number(row.get("decision_spread_bps"))
        funding = _number(row.get("decision_funding_cost_pct"))
        if spread is None or funding is None or not row.get("decision_snapshot_version"):
            skipped["missing_cost_snapshot"] += 1
            continue
        cost = rr_guard.cost_fraction(fee_bps_per_side=costs.fee_bps_per_side,
                                      slippage_bps_per_side=costs.slippage_bps_per_side,
                                      spread_bps=spread, adverse_funding_pct=funding)
        try:
            if row.get("dca_count") or not all(_number(row.get(k)) is not None for k in (
                    "entry_low", "entry_high", "stop_loss", "take_profit_1", "partial_tp_r",
                    "partial_tp_fraction", "planned_entry")):
                raise ValueError("Missing plan")
            plans = _plans(row, minimum, cost)
            plans["adaptive_exit_only"] = plans["adaptive"]
            atr = _number(row.get("atr_at_signal"))
            width_known = atr is not None and atr > 0
            missing_atr += int(not width_known)
            blocked = set()
            for name, (zone, _, _) in plans.items():
                allowed[name] += int(zone is not None)
                if zone and width_known and rr_guard.wave_width_rejection(*zone, atr, floor):
                    too_narrow[name] += 1
                    blocked.add(name)
            if not has_bars:
                continue
            step = timeframe_to_milliseconds(row["timeframe"])
            horizon = int(row["tracking_horizon_bars"])
            if horizon <= 0 or len(bars := _bars(conn, row, step, horizon)) != horizon:
                skipped["incomplete_bars"] += 1
                continue
            fee = 2 * (costs.fee_bps_per_side + effective_slippage_bps(costs.slippage_bps_per_side, spread)) / 100
            pair = {"blocked": blocked, "width_known": width_known}
            for name, (zone, trigger, fraction) in plans.items():
                if zone is not None:
                    centre = (row["planned_entry"] if zone == (row["entry_low"], row["entry_high"])
                              else sum(zone) / 2)
                    zone = (*zone, centre)
                policy = _policy(row, lifecycle, policy_version=(
                    "rr-adaptive-v1" if name == "adaptive" else "fixed-replay"),
                    partial_tp_r=trigger, partial_tp_fraction=fraction)
                pair[name] = _arm(row, zone, bars, step, policy, fee)
            pairs.append(pair)
        except (KeyError, TypeError, ValueError, OverflowError):
            skipped["invalid_plan"] += 1
    entries = {name: sum(pair[name]["filled"] for pair in pairs) for name in variants}
    paired = [] if schedule_missing else _settle(conn, pairs, variants, hours, skipped)
    status = "paired" if paired else "insufficient_data"
    if not has_bars:
        status = "missing_bars"
    elif schedule_missing:
        status = "missing_funding_schedule"
    # Hold the paired denominator constant. A rejected plan has zero payoff.
    # Exclude missing ATR on every arm, retain the Alpha.35 comparison above.
    widths = [p for p in paired if p["width_known"]]
    masked = {"filled": False, "net_r": 0., "status": "REFUSED_WIDTH", "refused": True}
    floor_comparison = {
        "minimum_atr": floor, "missing_atr": missing_atr,
        "too_narrow_after_rr": dict(too_narrow), "paired_signals": len(widths),
        "without_floor": {k: _arm_summary([p[k] for p in widths], minimum) for k in variants} if widths else None,
        "with_floor": {k: _arm_summary([masked if k in p["blocked"] else p[k] for p in widths], minimum)
                       for k in variants} if widths else None,
    }
    return {
        "width_comparison": floor_comparison,
        "basis": "registered_zones_only", "eligible_zones": dict(allowed), "skipped": dict(skipped),
        "replay_status": status, "complete_horizons": len(pairs),
        "fills_before_settlement": entries if pairs else None,
        "replay": {k: _arm_summary([pair[k] for pair in paired], minimum) for k in variants} if paired else None,
    }


def _first_decisions(conn, split_ms):
    """First observations include refusals even in periods without any trades."""
    if not {"signal_time_ms", "strategy_type", "outcome", "reason"} <= _columns(conn, "paper_rr_opportunities"):
        return None
    groups = {"before": {}, "after": {}}
    for early, strategy, outcome, reason, n in conn.execute(
            """SELECT signal_time_ms < ?, strategy_type, outcome, reason, COUNT(*)
               FROM paper_rr_opportunities GROUP BY 1, 2, 3, 4""", (split_ms,)):
        group = groups["before" if early else "after"].setdefault(
            strategy, {"observed": 0, "outcomes": Counter(), "reasons": Counter()})
        group["observed"] += n
        group["outcomes"][outcome] += n
        group["reasons"][reason or outcome] += n
    return groups


def compare(conn, split_ms, costs, lifecycle, hours, account_id=None):
    """Assign by signal time even when a position closes after the split."""
    if not isfinite(split_ms) or split_ms <= 0:
        raise ValueError("Invalid split time")
    needed = {"signal_time_ms", "strategy_type", "side", "entry_low", "entry_high", "entry_touch_time_ms",
              "fill_time_ms", "status", "paper_trade_id", "net_r", "stop_loss", "take_profit_1"}
    if not needed <= _columns(conn, "paper_trades"):
        raise ValueError("Missing PAPER signal clocks or geometry")
    groups = {"before": defaultdict(list), "after": defaultdict(list)}
    from learning.research.rr_guard_replay import TRADE_COLUMNS
    columns = set(TRADE_COLUMNS) | needed | {"entry_touch_time_ms", "actual_entry_price", "gross_r", "cost_r",
                                    "atr_at_signal", "partial_time_ms", "exchange_rules_json"}
    select = ", ".join(sorted(columns & _columns(conn, "paper_trades")))
    cursor = conn.execute(f"SELECT {select} FROM paper_trades ORDER BY signal_time_ms, paper_trade_id")
    names = [d[0] for d in cursor.description]
    for values in cursor:
        row = dict(zip(names, values))
        if row["signal_time_ms"] is None:
            raise ValueError("Missing signal_time_ms")
        groups["before" if row["signal_time_ms"] < split_ms else "after"][row["strategy_type"]].append(row)
    depth_waits = set()
    if {"paper_trade_id", "event_type"} <= _columns(conn, "paper_trade_events"):
        depth_waits = {r[0] for r in conn.execute(
            "SELECT paper_trade_id FROM paper_trade_events WHERE event_type='ENTRY_DEPTH_WAIT'")}
    allocations = defaultdict(list)
    fields = _columns(conn, "paper_portfolio_positions")
    if {"paper_trade_id", "allocation_status", "net_pnl_usdt"} <= fields:
        if account_id is not None and "account_id" not in fields:
            raise ValueError("Missing account_id")
        reason = "execution_reason" if "execution_reason" in fields else "NULL"
        sql = f"SELECT paper_trade_id, allocation_status, net_pnl_usdt, {reason} FROM paper_portfolio_positions"
        params = () if account_id is None else (account_id,)
        for key, status, net, why in conn.execute(sql + (" WHERE account_id=?" if params else ""), params):
            allocations[key].append((status, net, why))
    minimum = lifecycle.min_net_risk_reward
    report = {"first_decisions": _first_decisions(conn, split_ms),
              "split_at_ms": split_ms, "clock": "signal_time_ms", "minimum": minimum,
              "fee_bps": costs.fee_bps_per_side, "slippage_bps": costs.slippage_bps_per_side}
    for period, buckets in groups.items():
        report[period] = {}
        for strategy, rows in buckets.items():
            closed = [_trade(r, minimum) for r in rows if r["fill_time_ms"] is not None
                      and r["status"] in RESOLVED_EXIT_STATUSES and _number(r["net_r"]) is not None]
            positions = [p for r in rows for p in allocations[r["paper_trade_id"]]]
            widths = [(r["entry_high"]-r["entry_low"])/r["atr_at_signal"] for r in rows
                      if (_number(r.get("atr_at_signal")) or 0) > 0]
            funded = [float(net) for status, net, _ in positions if status == "CLOSED" and _number(net) is not None]
            avg_win = _mean(n for n in funded if n > 0)
            avg_loss = _mean(-n for n in funded if n < 0)
            group = {
                "registered": len(rows), "touches": sum(r["entry_touch_time_ms"] is not None for r in rows),
                "fills": sum(r["fill_time_ms"] is not None for r in rows),
                "first_ms": rows[0]["signal_time_ms"], "last_ms": rows[-1]["signal_time_ms"],
                "statuses": dict(Counter(r["status"] for r in rows)),
                "allocations": dict(Counter(status for status, _, _ in positions)),
                "execution_reasons": dict(Counter(why for _, _, why in positions if why)),
                "funded_closed": len(funded), "funded_net_usdt": sum(funded) if funded else None,
                "funded_payoff": avg_win/avg_loss if avg_win and avg_loss else None,
                "closed": summarize(closed, minimum),
            }
            if strategy == "SCALP":
                # Include pending rows. A historical exception does not establish
                # a regression in the current registration path.
                centres = defaultdict(lambda: {"checked": 0, "outside": 0})
                grid = Counter(executable=0, no_executable_tick=0, unknown_tick=0)
                for r in rows:
                    # Only inspect the rule saved with that signal. A current
                    # exchange rule cannot reconstruct an older price grid.
                    try:
                        rules = json.loads(r.get("exchange_rules_json") or "{}")
                        tick = _number(rules.get("price_tick")) if isinstance(rules, dict) else None
                    except (TypeError, ValueError):
                        tick = None
                    if tick is None or tick <= 0:
                        grid["unknown_tick"] += 1
                    elif scalp_prices.grid_zone(r["entry_low"], r["entry_high"], tick) is None:
                        grid["no_executable_tick"] += 1
                    else:
                        grid["executable"] += 1
                    entry = _number(r.get("planned_entry"))
                    if entry is not None:
                        key = str(r.get("decision_snapshot_version") or "legacy")
                        centres[key]["checked"] += 1
                        centres[key]["outside"] += int(not r["entry_low"] <= entry <= r["entry_high"])
                group["price_grid"] = dict(grid)
                group["centres_by_snapshot"] = dict(centres)
                waited = [r for r in rows if r["paper_trade_id"] in depth_waits]
                group["depth_wait"] = {
                    "intents": len(waited),
                    "filled": sum(r["fill_time_ms"] is not None for r in waited),
                    "funded": sum(any(p[0] in {"OPEN", "CLOSED"} for p in allocations[r["paper_trade_id"]])
                                  for r in waited),
                    "expired": sum(r["status"] == "NO_FILL_EXPIRED" for r in waited),
                }
            if strategy == "WAVE":
                group.update(mean_width_atr=_mean(widths), below_tenth_atr=sum(w < 0.1 for w in widths),
                             comparison=_comparison(conn, rows, costs, lifecycle, minimum, hours))
            report[period][strategy] = group
    return report
