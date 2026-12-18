"""Offline audit of one consistent PAPER snapshot. No migrations, policy or registry writes."""

from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

from learning.signal_clock import capital_clock

FUNDED = {"OPEN", "CLOSED"}


def _decisions(conn):
    clock, outcomes, fine = Counter(), Counter(), Counter()
    registered = {}
    for item in conn.execute("SELECT * FROM paper_signal_decisions"):
        row = dict(item)
        clock[row["clock_status"]] += 1
        outcomes[row["outcome"]] += 1
        if row.get("strategy_type") == "SCALP":
            fine[row.get("fine_clock_status") or "missing"] += 1
        if row["outcome"] == "registered" and row.get("paper_trade_id"):
            # Ambiguous attribution is unknown. A later duplicate is not a new decision.
            key = row["paper_trade_id"]
            registered[key] = row if key not in registered else None
    total = sum(clock.values())
    return registered, dict(
        total=total,
        raw_age_denominator=total - clock["missing"],
        clock=clock,
        outcomes=outcomes,
        fine_scalp=fine,
    )


def _evidence(trade, decision):
    if not decision:
        return "unlinked"
    if trade["strategy_type"] == "WAVE":
        return decision.get("swing_bar_status") or "unknown_legacy"
    if trade["strategy_type"] != "SCALP":
        return "unknown_legacy"
    if not decision.get("fine_1m_close_ms"):
        return "missing_1m_candle" if decision.get("fine_5m_close_ms") else "unknown_legacy"
    _, reason = capital_clock(
        decision["fine_1m_close_ms"],
        decision.get("fine_5m_close_ms"),
        decision["signal_decided_at_ms"],
        decision.get("fine_data_cutoff_ms"),
    )
    if reason:
        return reason
    return "current_at_cutoff" if decision.get("fine_data_cutoff_ms") else "unknown_legacy"


def _clocks(trades, positions, registered):
    groups = defaultdict(Counter)
    issues = {"early_fills": [], "early_touches": [], "flagged_funded": []}
    for trade in trades:
        tid = trade["paper_trade_id"]
        decision = registered.get(tid)
        status = _evidence(trade, decision)
        raw = (decision or {}).get("clock_status") or "unknown"
        flagged = status not in {"current", "current_at_cutoff", "unknown_legacy", "unlinked"}
        funded = positions.get(tid, {}).get("allocation_status") in FUNDED
        group = groups[trade["strategy_type"], raw, status]
        group.update(
            setups=1,
            filled=int(trade["fill_time_ms"] is not None),
            funded=int(funded),
            would_skip=int(flagged),
        )
        if funded and flagged:
            issues["flagged_funded"].append(tid)
        # Never reconstruct a historical registration from a candle timestamp.
        floor = max(
            trade.get("fill_eligible_at_ms") or 0,
            trade.get("signal_decided_at_ms") or 0,
            (decision or {}).get("signal_decided_at_ms") or 0,
        )
        for field, issue in (("fill_time_ms", "early_fills"), ("entry_touch_time_ms", "early_touches")):
            if trade[field] is not None and trade[field] < floor:
                issues[issue].append(tid)
    return [dict(strategy=k[0], raw=k[1], evidence=k[2], **v) for k, v in sorted(groups.items())], issues


def _annotations(trades, issues):
    by_strategy = defaultdict(Counter)
    issues["mae_beyond_stop_and_exit"] = []
    for row in trades:
        part = row.get("partial_time_ms") is not None or "PARTIAL" in row["status"]
        missing = row.get("economic_expected_net_r") is None
        by_strategy[row["strategy_type"]].update(
            setups=1,
            partials=int(part),
            missing_partial_r=int(part and row.get("partial_realized_r") is None),
            no_prediction=int(missing),
            missing_despite_model_id=int(missing and bool(row.get("economic_model_run_id"))),
        )
        # A stop fill beyond the original stop can be real. Do not cap historical MAE.
        if row.get("execution_model") == "bid-ask-single-entry-v1" or row["exit_time_ms"] is None:
            continue
        entry, stop, exit_price = (row.get(k) for k in ("actual_entry_price", "stop_loss", "exit_price"))
        if entry and stop and exit_price and entry != stop:
            sign = 1 if row["side"] == "LONG" else -1
            adverse = sign * (entry - exit_price) / abs(entry - stop)
            if (row.get("mae_r") or 0) > max(1.0, adverse) + 1e-6:
                issues["mae_beyond_stop_and_exit"].append(row["paper_trade_id"])
    return dict(by_strategy)


def _worst_hour(rows):
    """Largest count of loss exits in a closed 60-minute window, first tie wins."""
    rows.sort()
    left = begin = end = 0
    for right, row in enumerate(rows):
        while row[0] - rows[left][0] > 3_600_000:
            left += 1
        if right + 1 - left > end - begin:
            begin, end = left, right + 1
    group = rows[begin:end]
    if not group:
        return {"count": 0}
    # Simultaneous exits and entries have no sub-bar ordering. Use half-open
    # intervals and omit the peak when timestamps cannot establish a duration.
    peak = None
    if all(opened is not None and opened < closed for closed, _, opened, _ in group):
        active = peak = 0
        for _, delta in sorted(
            (stamp, d) for closed, _, opened, _ in group for stamp, d in ((opened, 1), (closed, -1))
        ):
            active += delta
            peak = max(active, peak)
    return dict(
        count=len(group),
        first_exit_ms=group[0][0],
        last_exit_ms=group[-1][0],
        peak_concurrent_losses=peak,
        symbols=[r[3] for r in group],
        paper_trade_ids=[r[1] for r in group],
    )


def loss_clusters(trades, positions):
    buckets = {s: {"tracker": [], "funded": []} for s in ("LONG", "SHORT")}
    for trade in trades:
        side = buckets[trade["side"]]
        tid, symbol = trade["paper_trade_id"], trade["symbol"]
        pos = positions.get(tid, {})
        if (
            trade["fill_time_ms"] is not None
            and trade["exit_time_ms"] is not None
            and (trade["net_r"] or 0) < 0
        ):
            side["tracker"].append((trade["exit_time_ms"], tid, trade["fill_time_ms"], symbol))
        if (
            pos.get("allocation_status") == "CLOSED"
            and pos.get("closed_at_ms") is not None
            and (pos.get("net_pnl_usdt") or 0) < 0
        ):
            side["funded"].append((pos["closed_at_ms"], tid, pos.get("opened_at_ms"), symbol))
    return {s: {k: _worst_hour(v) for k, v in b.items()} for s, b in buckets.items()}


def _sized(row):
    return (
        row.get("allocation_status") in FUNDED | {"REJECTED_EXCHANGE_RULES"}
        and (row.get("requested_notional_usdt") or 0) > 0
    )


def _cluster_receipts(positions):
    """Check the gate recorded at allocation, without substituting today's settings."""
    issues, checked, unknown, disabled = [], 0, 0, 0
    for row in positions:
        if row["allocation_status"] not in FUNDED:
            continue
        try:
            gate = json.loads(row.get("correlation_cluster_json") or "{}")
            if not isinstance(gate, dict):
                raise ValueError
            if gate.get("enabled") is False:
                disabled += 1
                continue
            size, cap = gate["cluster_size"], gate["max_positions"]
            if not (
                type(size) is int
                and type(cap) is int
                and size > 0
                and cap > 0
                and gate.get("enabled") is True
                and isinstance(gate.get("allowed"), bool)
            ):
                raise ValueError
        except (TypeError, ValueError, KeyError):
            unknown += 1
            continue
        checked += 1
        if not gate["allowed"] or size > cap:
            issues.append(dict(paper_trade_id=row["paper_trade_id"], size=size, cap=cap))
    return dict(checked=checked, unknown=unknown, disabled=disabled, flagged_funded=issues)


def size_metrics(positions):
    from learning.capital_efficiency import _liquidity

    rows = [p for p in positions if _sized(p)]
    funded = [p for p in rows if p["allocation_status"] in FUNDED]

    def ratio(subset):
        requested = sum(p["requested_notional_usdt"] for p in subset)
        if not requested or any(p.get("notional_usdt") is None for p in funded):
            return None
        return sum(p["notional_usdt"] for p in funded) / requested

    return dict(
        sized_orders=len(rows),
        requested_fill_ratio=ratio(rows),
        funded_fill_ratio=ratio(funded),
        liquidity=_liquidity(funded),
        allocation=Counter(p["allocation_status"] for p in positions),
        risk_gate=Counter(p.get("risk_gate_status") or "unknown" for p in positions),
        cluster_receipts=_cluster_receipts(positions),
        portfolio_risk=Counter(p.get("portfolio_risk_status") or "unknown" for p in positions),
        execution=Counter(p.get("execution_status") or "unknown" for p in positions),
        execution_reasons=Counter(p.get("execution_reason") or "unknown" for p in positions),
    )


def _by_allocation(trades, positions):
    out = defaultdict(Counter)
    for row in trades:
        if row["fill_time_ms"] is None or row["exit_time_ms"] is None:
            continue
        p = positions.get(row["paper_trade_id"], {})
        state = p.get("allocation_status", "no_position")
        out[state].update(
            closed_tracker=1, missing_net_r=int(row["net_r"] is None), net_r=row["net_r"] or 0
        )
        if state == "CLOSED" and p.get("net_pnl_usdt") is not None:
            out[state].update(position_net_usdt=p["net_pnl_usdt"])
    return dict(out)


def isolated_floor(trade, config, costs):
    """Smallest cent passing the original sizing adapter on one isolated order."""
    from learning._portfolio_sizing import calculate_sizing
    from learning.capital_levels import check_contract_rule, leg_minimum_notional

    unknown = {"status": "unknown", "minimum_usdt": None}
    try:
        rules = json.loads(trade.get("exchange_rules_json") or "{}")
        price = trade.get("actual_entry_price")
        depth = trade.get(
            "ask_depth_notional_at_signal" if trade["side"] == "LONG" else "bid_depth_notional_at_signal"
        )
        if (
            not isinstance(rules, dict)
            or not price
            or not depth
            or depth <= 0
            or not trade.get("max_leverage_at_signal")
        ):
            return unknown
        if (
            trade.get("execution_model") != "bid-ask-single-entry-v1"
            and trade.get("spread_bps_at_signal") is None
        ):
            return unknown
        when = trade.get("signal_decided_at_ms") or trade.get("created_at_ms")
        if (
            when is None
            or check_contract_rule(trade["symbol"], rules, when, exchange=trade["exchange"])[0] is None
        ):
            return unknown
        required = leg_minimum_notional(price, rules)
        if not required:
            return unknown
        unknown["min_notional_usdt"] = required
        if depth * config.max_depth_participation_pct / 100 + 1e-12 < required:
            return {**unknown, "status": "depth_cap"}
        if (rules.get("max_notional") is not None and rules["max_notional"] + 1e-12 < required) or (
            rules.get("max_quantity") is not None
            and rules["max_quantity"] * price * rules["contract_size"] + 1e-12 < required
        ):
            return {**unknown, "status": "exchange_cap"}

        def passes(cents):
            equity = cents / 100
            result, _ = calculate_sizing(
                config,
                costs,
                trade,
                dict(
                    realized_balance_usdt=equity,
                    risk_equity_usdt=equity,
                    remaining_total_open_risk_usdt=equity * config.max_total_open_risk_pct / 100,
                    remaining_same_side_open_risk_usdt=equity * config.max_same_side_open_risk_pct / 100,
                ),
                is_preview=True,
            )
            return result.status == "APPROVED"

        low, high = 0, 10_000
        while not passes(high):
            if high >= 10**11:
                return {**unknown, "status": "no_verified_upper_bound"}
            high = min(10**11, high * 2)
        while high - low > 1:
            mid = (low + high) // 2
            if passes(mid):
                high = mid
            else:
                low = mid
        return dict(status="isolated_only", min_notional_usdt=required, minimum_usdt=high / 100)
    except (KeyError, TypeError, ValueError, OverflowError, ZeroDivisionError):
        return unknown


def _scenario(trades, positions):
    from config import LEARNING as costs
    from config import PAPER_PORTFOLIO as cfg
    from learning.stop_cost_audit import audit_stop

    assumptions = dict(
        fee_bps=costs.fee_bps_per_side,
        slip_bps=costs.slippage_bps_per_side,
        funding_bps_8h=costs.funding_bps_per_8h,
    )
    floors, stops = [], []
    for trade in trades:
        tid = trade["paper_trade_id"]
        p = positions.get(tid, {})
        keys = dict(paper_trade_id=tid, symbol=trade["symbol"], allocation=p.get("allocation_status"))
        if _sized(p):
            floors.append({**keys, **isolated_floor(trade, cfg, costs)})
        if trade["status"] in ("SL", "SL_CONSERVATIVE") and trade["partial_time_ms"] is None:
            joined = {
                **trade,
                **{
                    k: p.get(k)
                    for k in ("allocation_status", "quantity", "risk_budget_usdt", "net_pnl_usdt")
                },
            }
            try:
                analysis = audit_stop(joined, **assumptions)
            except (KeyError, TypeError, ValueError, OverflowError):
                analysis = {"unverified": True}
            stops.append({**keys, **analysis})
    config = {
        k: getattr(cfg, k)
        for k in (
            "risk_per_trade_pct",
            "max_margin_per_trade_pct",
            "max_total_open_risk_pct",
            "max_same_side_open_risk_pct",
            "max_depth_participation_pct",
            "hard_max_leverage",
            "leverage_overrides",
            "liquidation_guard_enabled",
            "maintenance_margin_rate_pct",
            "liquidation_buffer_bps",
        )
    }
    return dict(
        basis="current_config_isolated_orders",
        assumptions={**assumptions, **config},
        portfolio_minimum_usdt=None,
        floors=floors,
        stops=stops,
    )


def _gaps(conn):
    result = dict(
        events=dict(
            conn.execute("""SELECT event_type, count(*) FROM paper_trade_events
        WHERE event_type IN ('DATA_REPAIR_PENDING','DATA_REPAIR_RECOVERED') GROUP BY event_type""")
        ),
        pending_checks=conn.execute("SELECT sum(data_gap_repair_attempts) FROM paper_trades").fetchone()[
            0
        ]
        or 0,
        repair_leases=None,
    )
    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='paper_recovery_state'"
    ).fetchone():
        result["repair_leases"] = (
            conn.execute("SELECT sum(attempts) FROM paper_recovery_state").fetchone()[0] or 0
        )
    return result


def audit_snapshot(path, *, account=None, sizing=False, rr=False):
    uri = Path(path).resolve(strict=True).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        accounts = [row[0] for row in conn.execute("SELECT account_id FROM paper_accounts")]
        if account is None and len(accounts) == 1:
            account = accounts[0]
        if account not in accounts:
            raise ValueError("Select exactly one existing --account from paper_accounts")
        registered, decisions = _decisions(conn)
        trades = [dict(row) for row in conn.execute("SELECT * FROM paper_trades ORDER BY paper_trade_id")]
        positions = {
            row["paper_trade_id"]: dict(row)
            for row in conn.execute(
                "SELECT * FROM paper_portfolio_positions WHERE account_id=?", (account,)
            )
        }
        groups, issues = _clocks(trades, positions, registered)
        from learning.account_ledger import reconcile

        portfolio = size_metrics(list(positions.values()))
        portfolio["reconciliation"] = reconcile(conn, account)
        gaps = _gaps(conn)
    report = dict(
        version="paper-vps-audit-v1",
        shadow_only=True,
        account=account,
        decisions=decisions,
        clock_groups=groups,
        anomalies=issues,
        gaps=gaps,
        annotations=_annotations(trades, issues),
        portfolio=portfolio,
        tracker_by_allocation=_by_allocation(trades, positions),
        loss_clusters=loss_clusters(trades, positions),
    )
    if sizing:
        report["scenario"] = _scenario(trades, positions)
    if rr or sizing:
        from config import LEARNING
        from learning import reward_risk_shadow

        report["reward_risk"] = reward_risk_shadow.report(
            trades, positions, reward_risk_shadow.assumptions(LEARNING)
        )
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--account")
    parser.add_argument(
        "--sizing", action="store_true", help="Use current configuration for isolated shadow scenarios"
    )
    parser.add_argument(
        "--rr",
        action="store_true",
        help="Only show the 1.20 net reward/risk shadow and realized payoffs unless --sizing is also set",
    )
    args = parser.parse_args()
    result = audit_snapshot(args.snapshot, account=args.account, sizing=args.sizing, rr=args.rr)
    print(
        json.dumps(
            result["reward_risk"] if args.rr and not args.sizing else result,
            indent=2,
            allow_nan=False,
        )
    )
