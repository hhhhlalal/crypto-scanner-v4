"""Isolated single-entry WAVE simulations on one verified observation window."""

import math
from collections import Counter
from dataclasses import replace
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace

from config import LEARNING
from learning.backtest import CostModel
from learning.execution.partial_exit import remainder_costs_enabled
from learning.tracking.helpers import _json_dict
from learning.wave.book import new_book, simulate
from learning.wave.cash import cash_parity
from learning.wave.entry import Limits, number
from learning.wave.metrics import covered_days
from learning.wave.replay import replay
from learning.wave.risk import WindowConfig
from learning.wave_lab import parity

from .cohort import select_wave
from .health import missing_intervals, reconciliation
from .journal import DAY
from .replacement import schedule, stage_replacements

LIMITS = Limits(net_rr=1.2, max_cost_r=0.20)
PAIRS = {"T1": "A", "K2": "A", "K3": "A", "K9": "K9_0"}
STRESS = {
    "extra_fee_bps_per_side": 1,
    "extra_slippage_bps_per_side": 2,
    "delay_bars": 1,
    "depth_scale": 0.5,
}


def tracker_for(store, stress=False):
    costs = CostModel(
        LEARNING.fee_bps_per_side,
        LEARNING.slippage_bps_per_side,
        LEARNING.funding_bps_per_8h,
    )
    if stress:
        costs = replace(
            costs,
            fee_bps_per_side=costs.fee_bps_per_side + STRESS["extra_fee_bps_per_side"],
            slippage_bps_per_side=costs.slippage_bps_per_side
            + STRESS["extra_slippage_bps_per_side"],
        )
    return SimpleNamespace(store=store, cost_model=costs)


def stressed(case):
    row = case.row.copy()
    row["fill_eligible_at_ms"] += case.interval * STRESS["delay_bars"]
    for k in ("decision_bid_depth", "decision_ask_depth"):
        if row[k] is not None:
            row[k] *= STRESS["depth_scale"]
    return replace(case, row=row)


def exclude(path, reason, unknown=False):
    return {
        "paper_trade_id": path["paper_trade_id"],
        "plan_status": "UNKNOWN" if unknown else "SKIP",
        "fill_time_ms": None,
        "reason": reason,
    }


def cost_filter(case, path):
    if path.get("fill_time_ms") is None:
        return path
    try:
        tick = Decimal(
            str(_json_dict(case.row["exchange_rules_json"]).get("price_tick"))
        )
        price = Decimal(str(path["actual_entry_price"]))
        if not tick.is_finite() or tick <= 0 or not price.is_finite() or price <= 0:
            raise ValueError
        if price % tick:
            return exclude(path, "off_tick")
    except (ValueError, InvalidOperation, KeyError):
        return exclude(path, "missing_tick", True)
    # assessment() projects fees, spread, slippage and known funding at the confirmation.
    cost = number(path["fill"]["cost_r"])
    if cost is None or cost < 0:
        return exclude(path, "missing_cost", True)
    return path if cost <= LIMITS.max_cost_r else exclude(path, "cost_above_0.20R")


def daily(book, days, opex):
    settlements = Counter()
    pnl = Counter()
    for key, stamp in book.get("closed_by_id", {}).items():
        day = stamp // DAY
        settlements[day] += 1
        pnl[day] += book["pnl_by_id"][key]
    last = 100.0
    out = []
    for i, day in enumerate(days, 1):
        mark = book.get("marks", {}).get(day)
        equity = mark["equity"] if mark else last
        out.append(
            {
                "day": day,
                "settlements": settlements[day],
                "cash_usdt": pnl[day] - opex,
                "mark_usdt": equity - last - opex,
                "equity_usdt": equity - i * opex,
                "open": mark["open"] if mark else 0,
            }
        )
        last = equity
    return out


def ledger(tracker, cases, paths, name, days, opex, *, allocations=None):
    book = new_book(tracker, research_caps=True)
    book.allocation_log = allocations
    result = simulate(
        book,
        tracker,
        cases,
        paths,
        "K3" if name == "K3" else "E0",
        LIMITS,
        WindowConfig(),
        opex,
        stage=stage_replacements if name.startswith("K9") else None,
    )
    result["setups"] = len(cases)
    result["fills"] = sum(p.get("fill_time_ms") is not None for p in paths.values())
    result["losses"] = sum(x < 0 for x in result.get("pnl_by_id", {}).values())
    result["unknown"] = sum(p["plan_status"] == "UNKNOWN" for p in paths.values())
    result["projected_reasons"] = Counter(
        p.get("reason", p["plan_status"]) for p in paths.values()
    )
    result["projected_gap_exits"] = sum(bool(p.get("gap_exit")) for p in paths.values())
    settled = result.get("settled_by_id", {})
    result["reasons"] = Counter(x["status"] for x in settled.values())
    result["gap_exits"] = sum(x["gap"] for x in settled.values())
    if len(settled) != result.get("funded", 0):
        raise ValueError("Expected one settlement per funded position")
    result["daily"] = daily(result, days, opex) if cases else []
    if cases:
        result["operating_cost_usdt"] = len(days) * opex
        result["after_opex_usdt"] = result["net_usdt"] - len(days) * opex
        result["cash_reconciled"] = math.isclose(
            sum(x["cash_usdt"] for x in result["daily"]),
            result["after_opex_usdt"],
            abs_tol=1e-7,
        )
    return result


def run_books(
    store,
    journal,
    strategy,
    policy,
    start,
    end,
    opex=0.0,
    *,
    stress=False,
    only=None,
    exchange="binance",
    opportunities=None,
):
    if not (0 <= start < end and math.isfinite(opex) and opex >= 0):
        raise ValueError("Invalid window or daily expenses")
    tracker = tracker_for(store, stress)
    cases, scope, coverage = select_wave(store, strategy, policy, start, end, exchange)
    with store._connect() as db:
        scope["reconciliation"] = reconciliation(db, start, end)
        if journal is not None:
            scope["missing_recorded_intervals"] = missing_intervals(
                db, journal, exchange, strategy, policy, start, end
            )
        decisions = {
            (t, k, outcome)
            for t, k, outcome in db.execute(
                """SELECT signal_decided_at_ms,intent_id,outcome
          FROM paper_signal_decisions WHERE exchange=? AND strategy_version=? AND policy_version=?
          AND signal_decided_at_ms>=? AND signal_decided_at_ms<? AND strategy_type='SWING'
          AND swing_timeframe='15m' AND outcome IN ('registered','blocked_active')""",
                (exchange, strategy, policy, start, end),
            )
        }
    # A fully observed period can legitimately contain no actionable setup.
    empty_identity = (exchange, strategy, policy) if opportunities is not None else None
    full_days = covered_days(store, cases, empty_identity=empty_identity)
    days = range(start // DAY, (end + DAY - 1) // DAY)
    contexts = [_json_dict(c.row.get("wave_context_json")) for c in cases]
    scope = {
        **scope,
        "missing_days": sorted(set(days) - full_days),
        "commits": sorted({x.get("sha") or "unknown" for x in contexts}),
        "settings": sorted({x.get("settings_sha256") or "unknown" for x in contexts}),
    }
    for c in cases:
        c.row["_research_horizon_ms"] = end
    if stress:
        cases = [stressed(c) for c in cases]
    base = {c.key: replay(tracker, c, "E0", LIMITS) for c in cases}
    classes = {
        c.key: journal.registered[c.key][1]
        for c in cases
        if journal is not None
        and c.key in journal.registered
        and journal.registered[c.key][0] == c.row["signal_decided_at_ms"]
    }
    if journal is not None:
        observed = {(t, k, "registered") for k, (t, _) in journal.registered.items()}
        observed.update((t, k, "blocked_active") for t, k in journal.attempts)
        scope.update(
            mismatched_decisions=len(observed ^ decisions),
            invalid_snapshots=len(set(classes) & journal.unusable),
            invalid_blocked=journal.invalid,
            observation_losses=journal.losses,
            observation_continuity=journal.continuity,
            missing_observation_days=sorted(set(days) - journal.days),
            journal_sha256=journal.fingerprint,
            wave_batches=journal.count,
            blocked_attempts=len(journal.blocked),
        )
    scope["missing_class_snapshots"] = sum(c.key not in classes for c in cases)
    scope["unknown_class"] = sum(
        classes.get(c.key, "UNKNOWN") == "UNKNOWN" for c in cases
    )
    def measure(name, entries, paths):
        audit = opportunities.allocations[name] if opportunities is not None else None
        return ledger(tracker, entries, paths, name, days, opex, allocations=audit)

    books = {"A": measure("A", cases, base)}
    if opportunities is not None:
        if only is not None:
            raise ValueError("Pairing requires all six books")
        opportunities.begin(decisions, journal, cases, classes, days)
        opportunities.record("A", cases, base, books["A"])
    checks = {}
    if not stress:
        checks = parity(tracker, cases, base, LIMITS)
        checks["cash"] = cash_parity(store, cases, books["A"])
        checks["identical_A"] = books["A"] == ledger(
            tracker, cases, base, "A", days, opex
        )
    for name in ("T1", "K2", "K3", "K9_0", "K9"):
        if only and name not in (only, PAIRS[only]):
            continue
        trials = cases
        actions = None
        if name == "T1":
            paths = {
                k: exclude(p, "tradfi") if classes.get(k) == "TRADFI" else p
                for k, p in base.items()
            }
        elif name == "K2":
            paths = {c.key: cost_filter(c, base[c.key]) for c in cases}
        elif name == "K3":
            if not remainder_costs_enabled():
                books[name] = {"status": "partial_sizing_disabled"}
                continue
            paths = {c.key: replay(tracker, c, "K3", LIMITS) for c in cases}
        else:
            if journal is None:
                books[name] = {"status": "missing_journal"}
                continue
            trials, paths, actions = schedule(
                tracker,
                cases,
                base,
                journal,
                start,
                end,
                name == "K9",
                stress_fn=stressed if stress else None,
            )
        books[name] = measure(name, trials, paths)
        if opportunities is not None:
            opportunities.record(name, trials, paths, books[name])
        if actions is not None:
            books[name]["changes"] = actions
    return {
        "start_ms": start,
        "end_ms": end,
        "stress": stress,
        "scope": scope,
        "source": coverage,
        "parity": checks,
        "books": books,
        "auto_promote": False,
        "mode": "research",
    }
