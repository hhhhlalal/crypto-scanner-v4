"""Chronological shadow books on a disposable database, never the source ledger."""

from collections import Counter, defaultdict
from dataclasses import replace
from uuid import uuid4

from config import PAPER_PORTFOLIO
from learning.portfolio import account_ledger
from learning.portfolio.equity import observe_equity
from learning.portfolio.execution import allocate, settle
from learning.paper_portfolio import PaperPortfolio
from learning.execution.partial_exit import candle_partial_sizing, remainder_costs_enabled
from learning.wave.replay import BOOKS, replay
from learning.wave.risk import DirectionWindow
from learning.wave.settlement import settled_exit

DAY = 86_400_000


def new_book(tracker, *, research_caps=False):
    cfg = replace(
        PAPER_PORTFOLIO,
        enabled=True,
        account_id="shadow-" + uuid4().hex,
        initial_balance_usdt=100.0,
        risk_per_trade_pct=min(1.0, PAPER_PORTFOLIO.risk_per_trade_pct),
        require_rules_and_depth_for_capital=True,
        circuit_breakers_enabled=True,
    )
    if research_caps:
        cfg = replace(cfg, max_margin_per_trade_pct=min(2.2, cfg.max_margin_per_trade_pct),
                      max_depth_participation_pct=min(1.0, cfg.max_depth_participation_pct),
                      correlation_limit_enabled=True, correlation_fail_closed=True)
    book = PaperPortfolio(tracker.store, cfg)
    book.research_caps = research_caps
    book.learning_config = tracker.cost_model
    return book


def _opening(case, path):
    row = case.row
    # Clear post-entry state even if the input position was already closed.
    return dict(
        row,
        actual_entry_price=path["actual_entry_price"],
        fill_time_ms=path["fill_time_ms"],
        status="OPEN",
        stop_loss=path["stop"],
        partial_tp_fraction=path["partial_fraction_used"],
        partial_tp_r=path["partial_tp_r"],
        spread_bps_at_signal=row["decision_spread_bps"],
        ask_depth_notional_at_signal=row["decision_ask_depth"],
        bid_depth_notional_at_signal=row["decision_bid_depth"],
        funding_cost_pct=row["decision_funding_cost_pct"],
        partial_time_ms=None,
        partial_fraction_applied=None,
        exit_time_ms=None,
        gross_r=None,
        net_r=None,
        cost_r=None,
        exit_price=None,
        partial_exit_price=None,
        partial_realized_r=None,
        entry_fill_model=None,
    )


def simulate(book, tracker, cases, paths, variant, limits, window_config, daily_cost, *, stage=None):
    """One immutable setup per ID. Reset simulated positions, marks and events between runs."""
    if not cases:
        return {"status": "no_pairs"}
    with tracker.store._connect() as conn:
        conn.execute("SAVEPOINT wave_run")
        try:
            if stage is not None:
                stage(conn, cases)
            return _simulate(conn, book, tracker, cases, paths, variant, limits, window_config, daily_cost)
        finally:
            conn.execute("ROLLBACK TO wave_run")
            conn.execute("RELEASE wave_run")


def _simulate(conn, book, tracker, cases, paths, variant, limits, window_config, daily_cost):
    window = DirectionWindow(window_config)
    events, diagnostics = defaultdict(list), Counter()
    pnl, accepted, pending, closed = {}, {}, {}, {}
    settlements = {}
    exits = {}
    marks = {}
    research = getattr(book, "research_caps", False)
    audit = getattr(book, "allocation_log", None) if research else None
    for case in cases:
        path = paths[case.key]
        if path.get("fill_time_ms") is None:
            continue
        events[path["fill_time_ms"]].append(case)
        # All closed marks through the horizon. A different rounded partial can change the exit.
        end = case.row["signal_time_ms"] + len(case.bars) * case.interval
        for stamp in range(path["fill_time_ms"] + case.interval, end + 1, case.interval):
            events.setdefault(stamp, [])
    requested = notional = peak_risk = max_dd = 0.0
    peak = 100.0
    for at in sorted(events):
        if not pending and not events[at]:
            continue
        for key in sorted(pending):
            trade, path, interval = pending[key]
            partial = path["partial_time_ms"]
            if partial is not None and partial + interval == at:
                fraction = path["partial_fraction_used"]
                conn.execute(
                    """UPDATE paper_trades SET status='PARTIAL_OPEN', partial_time_ms=?,
                    partial_fraction_applied=?, partial_realized_r=? WHERE paper_trade_id=?""",
                    (at, fraction, path["partial_tp_r"], key),
                )
                if research:
                    trade.update(partial_time_ms=at, partial_fraction_applied=fraction,
                                 partial_realized_r=path["partial_tp_r"])
                window.reduce(key, at, 1 - fraction)
                diagnostics["partial"] += 1
            if path["known_at_ms"] != at:
                continue
            trade.update(
                status=path["plan_status"],
                exit_time_ms=at,
                exit_price=path["exit_price"],
                gross_r=path["gross_r"],
                net_r=path["net_r"],
                cost_r=path["cost_r"],
                funding_cost_pct=path["funding_cost_pct"],
            )
            result = settle(book, conn, trade, at, known_at_ms=at)
            if result["status"] != "closed":
                raise ValueError("Untrusted shadow settlement")
            position = book._position(conn, key)
            paid = float(position["net_pnl_usdt"])
            if research:
                exits[key] = settled_exit(conn, book, trade, path, position)
            if variant == "E0" or research:
                settlements[key] = (position["quantity"], position["cost_usdt"],
                                    position["gross_pnl_usdt"], paid)
            window.close(key, at, paid, trade["status"])
            pnl[key] = paid
            closed[key] = at
            del pending[key]

        for case in sorted(events[at], key=lambda c: (c.row["signal_decided_at_ms"], c.key)):
            key = case.key
            path = paths[key]
            trade = _opening(case, path)
            side = trade["side"]
            if (variant == "optimizer" or research) and any(
                other["exchange"] == trade["exchange"] and other["symbol"] == trade["symbol"]
                for other, _, _ in pending.values()
            ):
                if audit is not None:
                    audit.capture(case, pending, accepted, reason="symbol_already_open")
                diagnostics["symbol_already_open"] += 1
                continue
            state = book._equity_state(conn, at)
            equity = state["risk_equity_usdt"]
            if state["missing_marks"] or equity <= 0:
                if audit is not None:
                    audit.capture(case, pending, accepted, reason="blocked_equity")
                diagnostics["blocked_equity"] += 1
                continue
            if variant in BOOKS:
                check = window.inspect(side, at, equity, equity * book.config.risk_per_trade_pct / 100.0)
                if check[variant + "_block"]:
                    diagnostics[variant + "_block"] += 1
                    continue
            opened = allocate(book, conn, trade, at)
            if audit is not None:
                audit.capture(case, pending, accepted, book._position(conn, key))
            diagnostics[opened["status"]] += 1
            if opened["status"] != "opened":
                reason = (opened.get("execution") or {}).get("reason") or (
                    opened.get("eligibility") or {}
                ).get("reason")
                if reason:
                    diagnostics[str(reason)] += 1
                continue
            conn.execute(
                """UPDATE paper_trades SET status='OPEN', timeframe=?, partial_time_ms=NULL,
                partial_tp_r=?, partial_tp_fraction=?, partial_fraction_applied=NULL,
                partial_realized_r=NULL, partial_exit_price=NULL, entry_fill_model=NULL,
                live_mark_price=NULL, live_mark_time_ms=NULL, last_mark_price=NULL,
                last_evaluated_ms=NULL, cost_r=NULL WHERE paper_trade_id=?""",
                (trade["timeframe"], trade["partial_tp_r"], trade["partial_tp_fraction"], key),
            )
            position = book._position(conn, key)
            risk = position["total_risk_at_stop_usdt"]
            if risk > equity * book.config.risk_per_trade_pct / 100 + 1e-7:
                raise ValueError("Risk cap exceeded")
            peak_risk = max(peak_risk, risk / equity * 100)
            window.fill(key, side, at, risk)
            accepted[key] = risk
            requested += position["requested_notional_usdt"]
            notional += position["notional_usdt"]
            diagnostics[position["execution_reason"] or position["execution_status"] or "unknown_size"] += 1
            if remainder_costs_enabled():
                size = candle_partial_sizing(conn, book.account_id, trade, path["partial_fraction_used"])
                if research and not size and 0 < path["partial_fraction_used"] < 1:
                    diagnostics["missing_contract_size"] += 1
                    if variant == "K3":
                        path = replay(tracker, case, "E0", limits)
                if size and size["applied_fraction"] != path["partial_fraction_used"]:
                    diagnostics["partial_size_changed"] += 1
                    path = replay(tracker, case, variant, limits, fraction_override=size["applied_fraction"])
                    if path.get("fill_time_ms") != at:
                        raise ValueError("Rounding cannot change an accepted fill")
                if research and size:
                    path = dict(path, rounding_reason=size.get("reason"), sized_contracts=size.get("exit_quantity"))
            if research and path.get("realized_funding_rate_sum_long") is None:
                diagnostics["unverified_funding"] += 1
            pending[key] = (trade, path, case.interval)
        equity = observe_equity(book, conn, at)
        if equity["missing_marks"]:
            diagnostics["missing_marks"] += 1
        else:
            mark = equity["equity_usdt"]
            if research:
                marks[at // DAY] = {"equity": mark, "open": len(pending), "at_ms": at}
            peak = max(peak, mark)
            max_dd = max(max_dd, 100 * (peak - mark) / peak)
    ledger = account_ledger.reconcile(conn, book.account_id)
    if pending or not ledger["ok"]:
        raise ValueError("Unreconciled shadow book")
    start = min(c.row["signal_decided_at_ms"] for c in cases)
    end = max(c.row["signal_time_ms"] + (
        c.row["tracking_horizon_bars"] if research and paths[c.key]["plan_status"] == "UNKNOWN"
        else len(c.bars)
    ) * c.interval for c in cases)
    days = (end - start) / DAY
    change = ledger["account_balance_usdt"] - 100.0
    return {
        "status": "missing_marks" if diagnostics["missing_marks"] else "shadow",
        "reconciled": ledger["ok"],
        "funded": len(pnl),
        "counts": dict(diagnostics),
        "requested_usdt": requested,
        "filled_usdt": notional,
        "filled_share": notional / requested if requested else None,
        "max_entry_risk_pct": peak_risk,
        "cumulative_risk_usdt": sum(accepted.values()),
        "net_usdt": change,
        "max_mark_drawdown_pct": max_dd,
        "elapsed_days": days,
        "operating_cost_usdt": daily_cost * days,
        "after_opex_usdt": change - daily_cost * days,
        **({"marks": marks, "settled_by_id": exits} if research else {}),
        "settlement_by_id": settlements,
        "pnl_by_id": pnl,
        "risk_by_id": accepted,
        "closed_by_id": closed,
    }
