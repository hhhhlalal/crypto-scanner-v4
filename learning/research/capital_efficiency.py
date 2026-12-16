"""Hiệu quả sử dụng vốn paper theo từng mức vốn, cho cả hai nhánh (capital-efficiency-v1).

Giai đoạn A, nhiệm vụ 2. Báo cáo chỉ đọc kết quả phát lại (``replay_portfolios``) và
sổ SQLite riêng của từng nhánh; không đổi quy tắc cấp vốn, giới hạn rủi ro hay mô hình.

Với mỗi mức vốn và mỗi nhánh (baseline, candidate), báo cáo tách:

- ``available``: số dư tự do (``risk_equity - ký quỹ``), phí thoát dự phòng của vị thế
  mở và phần còn dùng được sau dự phòng, thấp nhất và bình quân theo thời gian;
- ``occupied``: ký quỹ x giờ (R6, theo từng phần ``RESERVE``/``RELEASE``), tỷ lệ chiếm
  dụng so với vốn x thời gian quan sát, thời gian giữ vị thế;
- ``liquidity``: tỷ lệ khớp so với khối lượng yêu cầu, giới hạn độ sâu, trần
  hợp đồng, phần chỉ hụt do làm tròn và phần thiếu bằng chứng;
- ``allocation``: số cơ hội, số được cấp vốn, tỷ lệ cấp vốn và lý do từ chối;
- ``sides``: cùng các số trên tách LONG và SHORT, cộng chênh lệch giữa hai chiều;
- ``reconciliation``: tiền khớp sổ, ký quỹ được nhả đủ sau chốt một phần, và đọc lại sổ
  sau khi mở lại cơ sở dữ liệu (khởi động lại) cho cùng số dư, cùng kết quả từng lệnh.
"""

from __future__ import annotations

import copy
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional

from learning.research import opportunity_accounting

VERSION = "capital-efficiency-v1"
DEFAULT_LEVELS_USDT = (2.0, 10.0, 50.0, 100.0)
SIDES = ("LONG", "SHORT")
_FUNDED = ("OPEN", "CLOSED")
_TOLERANCE_USDT = 1e-6


def _number(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def _time_weighted(curve: List[Mapping[str, Any]], key: str, end_ms: int) -> Optional[float]:
    """Bình quân theo thời gian của một cột bậc thang trên đường vốn."""
    points = [(int(p["evaluated_ms"]), _number(p.get(key))) for p in curve]
    points = [(at, value) for at, value in points if value is not None and at <= end_ms]
    if not points:
        return None
    span = end_ms - points[0][0]
    if span <= 0:
        return points[-1][1]
    total = 0.0
    for (at, value), (after, _) in zip(points, points[1:] + [(end_ms, None)]):
        total += value * max(0, after - at)
    return total / span


def _available(point: Mapping[str, Any]) -> Optional[float]:
    free = _number(point.get("free_balance_usdt"))
    if free is None:
        return None
    return max(0.0, free - (_number(point.get("exit_cost_reserve_usdt")) or 0.0))


def _hold_hours(row: Mapping[str, Any], as_of_ms: int) -> Optional[float]:
    opened = row.get("opened_at_ms")
    if opened is None:
        return None
    end = as_of_ms
    if row.get("allocation_status") == "CLOSED" and row.get("closed_at_ms") is not None:
        end = min(end, int(row["closed_at_ms"]))
    return max(0, end - int(opened)) / opportunity_accounting.HOUR_MS


def _refusal_reason(row: Mapping[str, Any]) -> str:
    status = str(row.get("allocation_status"))
    reason = row.get("execution_reason")
    return f"{status}:{reason}" if reason else status


def _liquidity(funded: List[Mapping[str, Any]]) -> Dict[str, Any]:
    import json

    from learning.execution.simulator import _floor_step

    fractions, depth_limited, rounding_only = [], 0, 0
    exchange_limited = both = unattributed = 0
    for row in funded:
        fraction = _number(row.get("execution_fill_fraction"))
        if fraction is not None:
            fractions.append(fraction)
        try:
            execution = json.loads(row.get("execution_json") or "{}")
        except (TypeError, ValueError):
            execution = {}
        if not isinstance(execution, dict):
            execution = {}
        rules = execution.get("rules")
        if not isinstance(rules, dict):
            rules = {}
        cap = _number(execution.get("depth_cap_notional_usdt"))
        requested = _number(row.get("requested_notional_usdt"))
        quantity = _number(execution.get("requested_quantity"))
        max_qty = _number(rules.get("max_quantity"))
        max_notional = _number(rules.get("max_notional"))
        # Count caps below the request, not mutually exclusive causal claims.
        depth_hit = cap is not None and requested is not None and cap < requested
        exchange_hit = (
            (max_qty is not None and quantity is not None and max_qty < quantity)
            or (max_notional is not None and requested is not None and max_notional < requested)
        )
        depth_limited += int(depth_hit)
        exchange_limited += int(exchange_hit)
        both += int(depth_hit and exchange_hit)
        if not (depth_hit or exchange_hit) and fraction is not None and fraction < 1.0:
            step = _number(rules.get("quantity_step"))
            filled = _number(execution.get("filled_quantity"))
            if (step and step > 0 and quantity is not None and filled is not None
                    and "depth_cap_notional_usdt" in execution
                    and "max_quantity" in rules and "max_notional" in rules
                    and 0 < filled < quantity and filled == _floor_step(quantity, step)):
                rounding_only += 1
            else:
                unattributed += 1
    return {"funded": len(funded),
            "mean_fill_fraction": sum(fractions) / len(fractions) if fractions else None,
            "min_fill_fraction": min(fractions) if fractions else None,
            "depth_limited": depth_limited,
            "exchange_limited": exchange_limited,
            "both_caps_below_request": both,
            "unattributed_shortfall": unattributed,
            "below_request_by_rounding_only": rounding_only}


def _side_block(rows: List[Mapping[str, Any]], opportunities: Iterable[Mapping[str, Any]],
                as_of_ms: int) -> Dict[str, Any]:
    funded = [row for row in rows if row.get("allocation_status") in _FUNDED]
    closed = [row for row in funded if row.get("allocation_status") == "CLOSED"]
    settled = sum(float(row.get("settled_net_pnl_usdt") if row.get("settled_net_pnl_usdt") is not None
                        else row.get("net_pnl_usdt") or 0.0) for row in closed)
    refusals = Counter(_refusal_reason(row) for row in rows if row.get("allocation_status") not in _FUNDED)
    count = sum(1 for _ in opportunities)
    return {"opportunities": count, "funded": len(funded),
            "funded_rate": len(funded) / count if count else None,
            "capital_occupied_usdt_hours": opportunity_accounting.capital_occupied_usdt_hours(funded, as_of_ms),
            "margin_usdt": sum(float(row.get("margin_usdt") or 0.0) for row in funded),
            "settled_net_pnl_usdt": settled,
            "refusals": dict(sorted(refusals.items()))}


def _partial_releases(funded: List[Mapping[str, Any]]) -> Dict[str, Any]:
    """Sau chốt một phần: ký quỹ nhả ra không vượt ký quỹ đã giữ, và nhả đủ khi đóng."""
    checked, problems = 0, []
    for row in funded:
        if row.get("partial_time_ms") is None:
            continue
        checked += 1
        tranches = row.get("margin_tranches") or {}
        held = float(tranches.get("margin_usdt") or 0.0)
        releases = [float(amount) for _, amount in tranches.get("releases") or []]
        released = sum(releases)
        if not tranches:
            problems.append({"paper_trade_id": row["paper_trade_id"], "reason": "no_margin_tranches"})
        elif released > held + _TOLERANCE_USDT:
            problems.append({"paper_trade_id": row["paper_trade_id"], "reason": "released_more_than_held",
                             "difference_usdt": released - held})
        elif row.get("allocation_status") == "CLOSED" and abs(released - held) > _TOLERANCE_USDT:
            problems.append({"paper_trade_id": row["paper_trade_id"], "reason": "margin_not_fully_released",
                             "difference_usdt": held - released})
    return {"positions_with_partial": checked, "ok": not problems, "problems": problems}


def _restart(database_path: Any, account_id: Optional[str], ledger: List[Mapping[str, Any]],
             reported_balance: Optional[float], capital_usdt: float) -> Dict[str, Any]:
    """Mở lại sổ của nhánh bằng kết nối mới và đọc lại số dư cùng kết quả từng lệnh."""
    from learning.portfolio import account_ledger
    if database_path is None:
        return {"checked": False, "reason": "no_database_path"}
    path = Path(database_path)
    if not path.is_file():
        return {"checked": False, "reason": "missing_branch_database"}
    if not account_id or any(row.get("account_id") != account_id for row in ledger):
        return {"checked": False, "reason": "invalid_branch_account"}
    # Reopening a report must never initialise a missing schema or create an account.
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN")
            initial = conn.execute("SELECT initial_balance_usdt FROM paper_accounts WHERE account_id=?",
                                   (account_id,)).fetchone()
            if initial is None:
                return {"checked": False, "reason": "missing_branch_account"}
            account = account_ledger.reconcile(conn, account_id)
            outcomes = {item["paper_trade_id"]: _number(item["net_usdt"])
                        for item in account_ledger.trade_outcomes(conn, account_id, as_of_ms=2**62)}
            positions = dict(conn.execute(
                "SELECT paper_trade_id, allocation_status FROM paper_portfolio_positions WHERE account_id=?",
                (account_id,)))
            entries = {(trade, kind): count for trade, kind, count in conn.execute(
                """SELECT paper_trade_id, kind, COUNT(*) FROM paper_account_ledger
                   WHERE account_id=? AND kind IN ('RESERVE','FILL','RELEASE','SETTLE')
                   GROUP BY paper_trade_id, kind""", (account_id,))}
            if not ledger and conn.execute(
                    "SELECT 1 FROM paper_account_ledger WHERE account_id=? LIMIT 1", (account_id,)).fetchone():
                return {"checked": False, "reason": "unexpected_ledger_activity"}
    except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError):
        return {"checked": False, "reason": "unreadable_branch_database"}
    problems = []
    starting = _number(initial[0])
    if starting is None or _number(capital_usdt) is None or abs(starting - capital_usdt) > _TOLERANCE_USDT:
        problems.append({"reason": "initial_balance_differs_after_restart"})
    expected_positions = {row["paper_trade_id"]: row["allocation_status"] for row in ledger}
    if len(positions) != len(ledger) or positions != expected_positions:
        problems.append({"reason": "positions_differ_after_restart"})
    if set(outcomes) != {key for key, status in expected_positions.items() if status == "CLOSED"}:
        problems.append({"reason": "closed_trades_differ_after_restart"})
    if any(trade not in positions for trade, _ in entries):
        problems.append({"reason": "orphaned_ledger_entries"})
    balance = _number(account.get("ledger_balance_usdt"))
    if reported_balance is None or balance is None or abs(balance - reported_balance) > _TOLERANCE_USDT:
        problems.append({"reason": "balance_differs_after_restart",
                         "reported_usdt": reported_balance, "reopened_usdt": balance})
    for row in ledger:
        trade_id = str(row["paper_trade_id"])
        if row.get("allocation_status") in _FUNDED:
            releases = len((row.get("margin_tranches") or {}).get("releases") or [])
            counts = {"RESERVE": 1, "FILL": 1, "RELEASE": releases,
                      "SETTLE": int(row["allocation_status"] == "CLOSED")}
            for kind, count in counts.items():
                if entries.get((trade_id, kind), 0) != count:
                    problems.append({"paper_trade_id": trade_id, "kind": kind,
                                     "reason": "entry_count_differs_after_restart"})
        if row.get("allocation_status") != "CLOSED":
            continue
        expected = row.get("settled_net_pnl_usdt")
        expected = _number(row.get("net_pnl_usdt") if expected is None else expected)
        reopened = outcomes.get(trade_id)
        if reopened is None or expected is None or abs(reopened - expected) > _TOLERANCE_USDT:
            problems.append({"paper_trade_id": trade_id, "reason": "settled_result_differs_after_restart",
                             "reported_usdt": expected, "reopened_usdt": reopened})
    return {"checked": True, "ok": bool(account.get("ok")) and not problems,
            "reopened_balance_usdt": balance, "problems": problems}


def branch_efficiency(branch: Mapping[str, Any], *, capital_usdt: float, as_of_ms: int,
                      database_path: Any = None, account_id: Optional[str] = None) -> Dict[str, Any]:
    """Báo cáo hiệu quả vốn của một nhánh đã phát lại."""
    as_of_ms = int(as_of_ms)
    ledger = list(branch["ledger"])
    curve = list(branch.get("equity_curve") or [])
    opportunities = list(branch.get("opportunity_accounting", {}).get("opportunities", []))
    funded = [row for row in ledger if row.get("allocation_status") in _FUNDED]
    observed_hours = 0.0
    if curve:
        observed_hours = max(0, as_of_ms - int(curve[0]["evaluated_ms"])) / opportunity_accounting.HOUR_MS
    occupied = opportunity_accounting.capital_occupied_usdt_hours(ledger, as_of_ms)
    holds = [hours for hours in (_hold_hours(row, as_of_ms) for row in funded) if hours is not None]
    available_points = [value for value in (_available(p) for p in curve) if value is not None]
    with_available = [dict(p, available_usdt=_available(p)) for p in curve]
    reserved = [_number(p.get("reserved_margin_usdt")) or 0.0 for p in curve]
    reserves = [_number(p.get("exit_cost_reserve_usdt")) or 0.0 for p in curve]
    refusals = Counter(_refusal_reason(row) for row in ledger if row.get("allocation_status") not in _FUNDED)

    by_side_rows = {side: [row for row in ledger if str(row.get("side")).upper() == side] for side in SIDES}
    symbols_side = {}
    for row in ledger:
        symbols_side.setdefault(row["paper_trade_id"], str(row.get("side")).upper())
    sides = {}
    for side in SIDES:
        side_opportunities = [item for item in opportunities
                              if symbols_side.get(item.get("paper_trade_id")) == side]
        sides[side] = _side_block(by_side_rows[side], side_opportunities, as_of_ms)
        sides[side]["peak_open_risk_usdt"] = max(
            [_number(p.get(side.lower() + "_open_risk_usdt")) or 0.0 for p in curve] or [0.0])
    imbalance = {key: sides["LONG"][key] - sides["SHORT"][key]
                 for key in ("funded", "capital_occupied_usdt_hours", "margin_usdt",
                             "settled_net_pnl_usdt", "peak_open_risk_usdt")}

    money = branch.get("money_reconciliation") or {}
    account = money.get("account") or {}
    if account_id is None and ledger:
        account_id = ledger[0].get("account_id")
    restart = _restart(database_path, account_id, ledger, _number(account.get("account_balance_usdt")), capital_usdt)
    partial = _partial_releases(funded)
    last = curve[-1] if curve else {}
    return {
        "version": VERSION,
        "capital_usdt": float(capital_usdt),
        "available": {
            "final_realized_balance_usdt": _number(last.get("realized_balance_usdt")),
            "final_equity_usdt": _number(last.get("equity_usdt")),
            "final_free_balance_usdt": _number(last.get("free_balance_usdt")),
            "final_available_usdt": _available(last) if last else None,
            "min_available_usdt": min(available_points) if available_points else None,
            "time_weighted_available_usdt": _time_weighted(with_available, "available_usdt", as_of_ms),
            "peak_reserved_margin_usdt": max(reserved or [0.0]),
            "peak_exit_cost_reserve_usdt": max(reserves or [0.0]),
            "peak_margin_pct_of_capital": (max(reserved or [0.0]) / capital_usdt * 100.0
                                           if capital_usdt else None),
        },
        "occupied": {
            "capital_occupied_usdt_hours": occupied,
            "observed_hours": observed_hours,
            "utilization": (occupied / (capital_usdt * observed_hours)
                            if capital_usdt and observed_hours else None),
            "position_hours_total": sum(holds),
            "position_hours_mean": sum(holds) / len(holds) if holds else None,
            "position_hours_max": max(holds) if holds else None,
        },
        "liquidity": _liquidity(funded),
        "allocation": {
            "opportunities": len(opportunities), "funded": len(funded),
            "funded_rate": len(funded) / len(opportunities) if opportunities else None,
            "allocation_rate": (branch.get("metrics") or {}).get("allocation_rate"),
            "opportunity_states": dict((branch.get("opportunity_accounting") or {}).get("counts", {})),
            "refusals": dict(sorted(refusals.items())),
        },
        "sides": sides,
        "long_minus_short": imbalance,
        "reconciliation": {
            "money_ok": bool(money.get("ok")),
            "ledger_balance_usdt": _number(account.get("ledger_balance_usdt")),
            "account_balance_usdt": _number(account.get("account_balance_usdt")),
            "partial_exit": partial,
            "restart": restart,
            "ok": bool(money.get("ok")) and partial["ok"] and restart["checked"] and restart.get("ok") is True,
        },
    }


def capital_efficiency_report(events: Iterable[Mapping[str, Any]], contract: Mapping[str, Any],
                              levels: Iterable[float] = DEFAULT_LEVELS_USDT, *,
                              output_directory: Any, baseline: Optional[Mapping[str, Any]] = None,
                              candidate: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """Phát lại một lần cho mỗi mức vốn; chỉ số dư ban đầu thay đổi."""
    from learning.research.economic_portfolio import replay_portfolios

    events = list(events)
    locked = copy.deepcopy(dict(contract))
    chosen = sorted({float(level) for level in levels})
    if not chosen or any(_number(level) is None or level <= 0 for level in chosen):
        raise ValueError("capital levels must be positive")
    as_of_ms = int(locked["as_of_ms"])
    rows = []
    for level in chosen:
        variant = copy.deepcopy(locked)
        variant.setdefault("configs", {}).setdefault("portfolio", {})["initial_balance_usdt"] = level
        directory = Path(output_directory) / f"capital_{level:g}"
        report = replay_portfolios(events, output_directory=directory, baseline=dict(baseline or {}),
                                   candidate=dict(candidate or {}), contract=variant)
        branches = {}
        for name, branch in report["branches"].items():
            branches[name] = branch_efficiency(
                branch, capital_usdt=level, as_of_ms=as_of_ms,
                account_id=report["effective_configs"]["portfolio"]["account_id"],
                database_path=directory.resolve() / "base" / name / "ledger.db")
        reconciled = set(branches) == {"baseline", "candidate"} and all(
            item["reconciliation"]["ok"] for item in branches.values())
        coverage = dict(report["coverage"])
        if not reconciled:
            coverage["eligible_for_economic_evidence"] = False
            coverage["blocking_reasons"] = [*coverage["blocking_reasons"], "capital_reconciliation_failed"]
        rows.append({"capital_usdt": level, "branches": branches, "coverage": coverage,
                     "reconciled": reconciled})
    return {"version": VERSION, "levels": rows, "as_of_ms": as_of_ms,
            "only_changed": "portfolio.initial_balance_usdt", "leverage_changed": False,
            "reconciled": all(row["reconciled"] for row in rows)}
