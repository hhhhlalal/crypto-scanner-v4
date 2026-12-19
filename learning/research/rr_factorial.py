"""Fixed factorial study of first observed pre-guard intents. No capital simulation."""

import hashlib
import json
from collections import Counter, defaultdict
from types import SimpleNamespace

from config.base import ADAPTIVE_EXIT_POLICIES
from learning.execution import rr_guard
from learning.execution.simulator import effective_slippage_bps
from learning.research.rr_candles import (
    POLICY_FIELDS, _arm, _arm_summary, _bars, _number, _paired, _settle,
)
from learning.research.target_focus import DAY_MS
from learning.storage.data_quality import timeframe_to_milliseconds

ARMS = ("A", "B", "C", "D")
CONTRASTS = {"exit_old": "AB", "exit_guard": "CD", "gate_partial": "AC",
             "gate_full": "BD", "combined": "AD"}


def _section(pairs, minimum):
    return {
        "opportunities": len(pairs),
        "arms": {name: _arm_summary([p[name] for p in pairs], minimum) for name in ARMS},
        "effects": {name: _paired(pairs, *ends) for name, ends in CONTRASTS.items()},
    }


def _gate_counts(row, snap):
    """Original, pre-selection zones. This diagnostic does not predict fills or change C/D."""
    counts = Counter(observed=1)
    # Old snapshots lack base_ok. Passing either gate proves the non-RR filters passed.
    if not snap.get("base_ok", snap["legacy_ok"] or snap["guard_ok"]):
        counts["base_failed_or_unknown"] += 1
        return counts
    fields = ("fee", "slippage", "decision_spread_bps", "decision_funding_cost_pct")
    if any(_number(snap.get(k)) is None for k in fields):
        counts["missing_cost"] += 1
        return counts
    cost = rr_guard.cost_fraction(fee_bps_per_side=snap["fee"], slippage_bps_per_side=snap["slippage"],
                                  spread_bps=snap["decision_spread_bps"],
                                  adverse_funding_pct=snap["decision_funding_cost_pct"])
    low, high, _ = snap["original"]
    # Fixed 0.8R/50% and adaptive from that same start, irrespective of deployment policy.
    plans = rr_guard.exit_zones(row["side"], low, high, snap["stop_loss"], snap["take_profit_1"],
                                cost, snap["minimum"], .8, .5)
    counts["compared"] += 1
    floor = snap.get("min_zone_atr", 0.)
    atr = _number(snap.get("atr"))
    for name, (zone, _, _) in plans.items():
        if zone is None:
            reason = "net_rr_worst_fill"
        else:
            reason = rr_guard.wave_width_rejection(*zone, atr, floor) or "eligible"
        counts[f"{name}.{reason}"] += 1
    return counts


def _pair(conn, row, snap, skipped, gate_counts, has_bars):
    policy = snap["policy"]
    # C and D must share the same recorded gate, even for a partial policy.
    # Never substitute a hypothetical full-target gate for a rejected setup.
    partial_gate = (row["policy_version"] in (ADAPTIVE_EXIT_POLICIES | {"confirmed-partial-v1"})
                    and 0 < policy["partial_tp_fraction"] < 1 and policy["partial_tp_r"] > 0)
    full_gate = policy["partial_tp_r"] == 0 or policy["partial_tp_fraction"] == 0
    if not (0 < snap["minimum"] <= 10 and snap["minimum"] == policy["min_net_risk_reward"]
            and (full_gate or partial_gate)):
        skipped["different_policy"] += 1
        return
    decided = row["signal_decided_at_ms"]
    if decided < row["signal_time_ms"] or snap["signal_time_ms"] != row["signal_time_ms"]:
        skipped["invalid_clock"] += 1
        return
    gate_counts.update(_gate_counts(row, snap))
    if not (snap["legacy_ok"] or snap["guard_ok"]):
        skipped["neither_gate"] += 1
        return
    if not has_bars:
        skipped["missing_bars"] += 1
        return
    interval = timeframe_to_milliseconds(row["timeframe"])
    horizon = int(snap["tracking_horizon_bars"])
    bars = _bars(conn, row, interval, horizon)
    if horizon <= 0 or len(bars) != horizon:
        skipped["incomplete_bars"] += 1
        return
    old = snap["original"] if snap["legacy_ok"] else None
    new = snap["after_guard"] if snap["guard_ok"] else None
    trading = 2 * (snap["fee"] + effective_slippage_bps(snap["slippage"], snap["decision_spread_bps"])) / 100
    params = {k: policy[k] for k in POLICY_FIELDS}
    partial = SimpleNamespace(**dict(params, partial_tp_r=0.8, partial_tp_fraction=0.5))
    full = SimpleNamespace(**dict(params, partial_tp_r=0.0, partial_tp_fraction=1.0))
    trade = dict(row, **snap)
    centre = snap["original"][2]
    cost_r = trading / (abs(centre - snap["stop_loss"]) / centre * 100)
    pair = {
        "day": decided // DAY_MS, "expected_hours": snap["expected_hours"],
        "side": row["side"], "grade": snap["legacy_grade"] or snap["guard_grade"],
        "regime": snap.get("market_regime") or "unknown",
        "latency": "over_one_bar" if snap["age_ms"] >= interval else "under_one_bar",
        "trading_cost": ">=0.2R" if cost_r >= 0.2 else "<0.2R",
    }
    if pair["expected_hours"] <= 0:
        raise ValueError("invalid funding horizon")
    for name, zone, exit_policy in zip(ARMS, (old, old, new, new), (partial, full, partial, full)):
        pair[name] = _arm(trade, zone, bars, interval, exit_policy, trading)
        if name in ("C", "D") and not new:
            if snap.get("guard_rejection") == "zone_too_narrow":
                pair[name]["status"] = "REFUSED_WIDTH"
            elif snap.get("guard_rejection") == "invalid_zone_atr":
                pair[name]["status"] = "REFUSED_INVALID_ATR"
    return pair


def factorial(conn, since, limit):
    if not conn.execute("PRAGMA table_info(paper_rr_opportunities)").fetchone():
        return {"status": "no_pre_guard_data", "observed": 0}
    sql = "SELECT * FROM paper_rr_opportunities"
    args = []
    if since is not None:
        sql += " WHERE signal_time_ms>=?"
        args.append(int(since))
    sql += " ORDER BY signal_time_ms, intent_id"
    if limit:
        sql += " LIMIT ?"
        args.append(int(limit))
    # Keep post-decision facts outside the input to the candle engine. Aggregate
    # multiple accounts before joining so a single intent cannot be double-counted.
    observed, allocation = Counter(), Counter()
    if conn.execute("PRAGMA table_info(paper_portfolio_positions)").fetchone():
        for status, reason, n in conn.execute(
            f"""WITH subset AS ({sql}), positions AS (
                   SELECT p.paper_trade_id, CASE WHEN COUNT(*)>1 THEN 'multiple_accounts'
                          ELSE MAX(p.allocation_status) END AS allocation_status
                   FROM paper_portfolio_positions p JOIN subset s ON p.paper_trade_id=s.intent_id
                   GROUP BY p.paper_trade_id)
                SELECT COALESCE(t.status,'not_registered'), COALESCE(p.allocation_status,'no_position'), COUNT(*)
                FROM subset s LEFT JOIN paper_trades t ON t.paper_trade_id=s.intent_id
                LEFT JOIN positions p ON p.paper_trade_id=s.intent_id
                WHERE s.strategy_type='WAVE' GROUP BY 1,2""", args):
            observed[status] += n
            allocation[reason] += n
    rows = conn.execute(sql, args)
    names = [d[0] for d in rows.description]
    counts, missing, skipped, reasons = Counter(), Counter(), Counter(), Counter()
    configurations, cohorts = {}, defaultdict(list)
    has_bars = bool(conn.execute("PRAGMA table_info(bars)").fetchone())
    policies = Counter()
    gates = defaultdict(Counter)
    for record in rows:
        row = dict(zip(names, record))
        counts[row["outcome"]] += 1
        reasons[row["reason"] or row["outcome"]] += 1
        if row["strategy_type"] != "WAVE":
            skipped["quote_execution"] += 1
            continue
        policies[row["policy_version"]] += 1
        try:
            snap = json.loads(row["snapshot_json"])
            if snap["version"] != 1 or snap.get("invalid"):
                raise ValueError("invalid snapshot")
            for field in ("decision_funding_cost_pct", "decision_spread_bps"):
                if snap.get(field) is None:
                    missing[field] += 1
            for field in ("best_bid", "best_ask", "observed_at_ms", "ask_notional", "bid_notional"):
                if snap["book"].get(field) is None:
                    missing[field] += 1
            if not snap.get("rules"):
                missing["rules"] += 1
            cfg = {k: snap[k] for k in ("minimum", "qualified_minimum", "policy", "fee", "slippage",
                                       "expected_hours", "tracking_horizon_bars")}
            if row["policy_version"] in ADAPTIVE_EXIT_POLICIES:
                cfg["recorded_gate_exit"] = "adaptive"
            elif snap["policy"]["partial_tp_r"] > 0 and snap["policy"]["partial_tp_fraction"] > 0:
                cfg["recorded_gate_exit"] = "fixed_partial"
            else:
                cfg["recorded_gate_exit"] = "full"
            cfg["min_zone_atr"] = snap.get("min_zone_atr", 0.)
            cfg.update({k: row[k] for k in ("exchange", "timeframe", "strategy_version", "policy_version")})
            key = hashlib.sha256(json.dumps(cfg, sort_keys=True).encode()).hexdigest()[:16]
            configurations[key] = cfg
            pair = _pair(conn, row, snap, skipped, gates[key], has_bars)
            if pair is not None:
                cohorts[key].append(pair)
        except (AttributeError, KeyError, TypeError, ValueError, ZeroDivisionError, OverflowError):
            skipped["invalid_snapshot"] += 1
    groups = {}
    for key, raw in cohorts.items():
        cfg = configurations[key]
        pairs = _settle(conn, raw, ARMS, cfg["expected_hours"], skipped)
        if not pairs:
            continue
        breakdown = {}
        for dimension in ("side", "grade", "regime", "latency", "trading_cost"):
            by_value = defaultdict(list)
            for pair in pairs:
                by_value[pair[dimension]].append(pair)
            breakdown[dimension] = {v: _section(items, cfg["minimum"]) for v, items in by_value.items()}
        groups[key] = dict(config=cfg, breakdown=breakdown, **_section(pairs, cfg["minimum"]))
    return {
        "status": "descriptive_only" if groups else ("no_complete_pairs" if counts else "no_pre_guard_data"),
        "basis": "first_intent_union_unallocated", "observed": sum(counts.values()),
        "gate_diagnostics": {k: {"config": configurations[k], "counts": dict(v)} for k, v in gates.items() if v},
        "wave_policies": dict(policies), "gate_basis": "captured_decision_shared_by_C_D",
        "wave_trade_status": dict(observed), "wave_allocation": dict(allocation),
        "registration": dict(counts), "reasons": dict(reasons), "skipped": dict(skipped),
        "missing": dict(missing), "cohorts": groups,
    }
