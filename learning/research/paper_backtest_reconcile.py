"""Period-by-period reconciliation of a rule-paper trial against the backtest (paper-backtest-reconcile-v2).

The forward paper trial (``rule_paper``) and the backtest simulator
(``rule_portfolio.simulate``) are two separate pieces of code that should book
the same money for the same positions. This report runs both on the same data
and compares them one holding period at a time.

Two comparisons per paper period, from one recorded decision to the next:

* ``accounting``: the backtest engine replayed on the paper's own fills (the
  fill prices as the price panel, the recorded weights, the paper's funding
  sums). The two must agree to 0.000001 per period: gross return, funding,
  turnover including the drift of weights since the last rebalance, cost and
  net. A disagreement means one of the two books money wrongly.
* ``timing``: the backtest as researched (daily closes, rebalanced every bar,
  flat before the trial's first decision) over the bars the paper position was
  held. The difference is what live execution changed: fills at the next bar
  open after decision plus latency instead of the close, and bars the paper
  trial skipped while it was down (``skipped_signal_bars``), during which the
  backtest kept rebalancing.

Weights are compared too: the rule run on today's data must give the weights
the trial recorded at each decision, unless data arrived late.

``opening_cost`` is the cost of the first period, built from flat, on both
paths. ``closing_cost`` is what closing the latest weights would cost now, on
both paths; neither path books it, so it is reported, not added.

Annualized figures use only time covered by settled periods: the product of
``1 + net`` raised to one year over the summed holding time. A skipped day
lengthens a holding period; it is never counted as a period of zero return.

``breakdown`` (v2, R1b-3) puts both books side by side for each settled
period that has a backtest: per coin the paper and backtest weights, the entry
and exit fills with their times, and the signal and exit closes; per side the
gross P&L, traded value (turnover as a share of equity), fee, slippage, funding
and net, with the funding windows. The net difference is split into causes that
add up to it exactly:

* ``position``: the recorded weights differ from the rule on today's data
  (sum of weight difference times the close-to-close move);
* ``fill_timing_and_price``: paper fills at the open of the first bar after
  decision plus latency, the backtest at the close (paper weight times the fill
  move minus the close move);
* ``rebalancing``: paper holds one set of weights between decisions, the
  backtest rebalances every bar, including bars the paper trial skipped;
* ``funding``: paper sums settlements between its fills, the backtest those in
  (open of the bar after the signal bar, open of the bar after the exit bar];
* ``fee`` and ``slippage``: the difference in traded value at each rate;
* ``compounding``: the backtest compounds bar by bar, paper books one period.

Paper and research only: nothing here places an order.

Command line:

    python -m learning.research.paper_backtest_reconcile --trial-id momo-1 [--json out.json]
"""
from __future__ import annotations

import argparse
import json
import math
from typing import Any, Dict, List, Mapping, Optional

import numpy as np
import pandas as pd

from learning.storage.data_quality import timeframe_to_milliseconds
from learning.research.rule_portfolio import Costs, load_panel, rule_weights, simulate, with_settlements

# v2 (R1b-3, 13/12/2026): per-period breakdown by side and by cause.
RECONCILE_VERSION = "paper-backtest-reconcile-v2"
TOLERANCE = 1e-6
_YEAR_MS = 365 * 86_400_000
_PARTS = ("gross", "funding", "cost", "turnover", "net")
CAUSES = ("position", "fill_timing_and_price", "rebalancing", "funding", "fee", "slippage", "compounding")
EXPLANATIONS = {
    "position": "Recorded weights differ from the rule on today's data, usually data that arrived after the "
                "decision.",
    "fill_timing_and_price": "Paper fills at the open of the first bar after decision plus latency; the backtest "
                             "trades at the signal bar's close.",
    "rebalancing": "Paper holds one set of weights from one decision to the next; the backtest rebalances every "
                   "bar, including bars the paper trial skipped.",
    "funding": "Paper sums settlements between its own fills; the backtest sums those in each bar's "
               "(open, next open].",
    "fee": "Traded value differs between the two paths, at the fee rate.",
    "slippage": "Traded value differs between the two paths, at the slippage rate.",
    "compounding": "The backtest compounds bar by bar; paper books the period as one return.",
}


def trial_from_store(store: Any, trial_id: str) -> Any:
    """Open a recorded rule-paper trial with its locked settings."""
    from learning.research.rule_paper import RulePaperTrial, TrialSpec

    with store._connect() as conn:
        row = conn.execute("SELECT config_json FROM rule_paper_v2_trials WHERE trial_id=?",
                           (str(trial_id),)).fetchone()
    if row is None:
        raise KeyError(f"no rule-paper v2 trial {trial_id!r}")
    config = json.loads(row[0])
    spec = TrialSpec(str(trial_id), config["rule"], dict(config["params"]), list(config["symbols"]),
                     config["signal_timeframe"], int(config["start_ms"]))
    return RulePaperTrial(
        store, spec, exchange=config["exchange"],
        costs=Costs(float(config["fee_bps_per_side"]), float(config["slippage_bps_per_side"])),
        price_timeframe=config["price_timeframe"], max_price_age_ms=int(config["max_price_age_ms"]),
        latency_ms=int(config["latency_ms"]), funding_interval_hours=float(config["funding_interval_hours"]))


def _finite(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _paper_panels(trial: Any) -> Dict[str, pd.DataFrame]:
    """Fill prices, recorded weights and per-symbol funding, one row per decision."""
    fills = trial.fills()
    symbols = list(trial.spec.symbols)
    bars = sorted(int(b) for b in fills["signal_bar_ms"].unique()) if not fills.empty else []
    price = pd.DataFrame(np.nan, index=bars, columns=symbols, dtype=float)
    weight = pd.DataFrame(0.0, index=bars, columns=symbols, dtype=float)
    fill_time = pd.DataFrame(np.nan, index=bars, columns=symbols, dtype=float)
    for row in fills.itertuples():
        bar = int(row.signal_bar_ms)
        weight.loc[bar, row.symbol] = float(row.weight)
        if not pd.isna(row.fill_price):
            price.loc[bar, row.symbol] = float(row.fill_price)
        if not pd.isna(row.fill_time_ms):
            fill_time.loc[bar, row.symbol] = float(row.fill_time_ms)
    # A coin not held needs no price. The backtest engine would read a missing
    # price as a gap in a held coin, so give it a neutral one.
    unheld = weight.eq(0.0) & weight.shift(1, fill_value=0.0).eq(0.0)
    price = price.mask(unheld & price.isna(), price.ffill().bfill()).mask(unheld & price.isna(), 1.0)
    # Funding row i+1 holds what was settled while the position from row i was
    # held, which is where simulate() charges it.
    funding = pd.DataFrame(0.0, index=bars, columns=symbols, dtype=float)
    for i in range(len(bars) - 1):
        for column, symbol in enumerate(symbols):
            if weight.iat[i, column] == 0.0:
                continue
            start, end = fill_time.iat[i, column], fill_time.iat[i + 1, column]
            paid = None if pd.isna(start) or pd.isna(end) else trial._funding_sum(symbol, int(start), int(end))
            funding.iat[i + 1, column] = np.nan if paid is None else float(paid)
    return {"price": price, "weight": weight, "funding": funding, "fill_time": fill_time}


def _replay_on_fills(trial: Any, panels: Mapping[str, pd.DataFrame]) -> pd.DataFrame:
    if len(panels["price"]) < 2:
        return pd.DataFrame(columns=list(_PARTS))
    return simulate(panels["weight"], panels["price"], panels["funding"], trial.costs, settlements={})


def _row(frame: pd.DataFrame, key: int) -> Optional[Dict[str, float]]:
    if frame is None or frame.empty or key not in frame.index:
        return None
    return {part: float(frame.loc[key, part]) for part in _PARTS}


def _annualized(net: List[float], held_ms: float) -> Optional[float]:
    if not net or held_ms <= 0:
        return None
    growth = float(np.prod([1.0 + n for n in net]))
    if growth <= 0:
        return -100.0
    return (growth ** (_YEAR_MS / held_ms) - 1.0) * 100.0


def _research(trial: Any, first_bar: Optional[int]) -> Dict[str, Any]:
    """The rule as researched on daily closes, flat before the trial's first decision."""
    close, funding = load_panel(trial.store, trial.exchange, list(trial.spec.symbols), trial.spec.signal_timeframe)
    if close.empty or first_bar is None:
        return {"weights": pd.DataFrame(), "frame": pd.DataFrame(), "close": close}
    weights = rule_weights(trial.spec.rule, trial.spec.params, with_settlements(close),
                           funding.reindex(close.index))
    flat_before = weights.copy()
    flat_before.loc[flat_before.index < first_bar] = 0.0
    return {"weights": weights, "frame": simulate(flat_before, close, funding, trial.costs), "close": close}


def _weight_mismatches(paper: pd.DataFrame, research: pd.DataFrame) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for bar in paper.index:
        if research.empty or int(bar) not in research.index:
            out.append({"signal_bar_ms": int(bar), "reason": "signal_bar_not_in_data"})
            continue
        expected = research.loc[int(bar)].reindex(paper.columns).fillna(0.0)
        gap = float((expected - paper.loc[bar]).abs().max())
        if gap > TOLERANCE:
            out.append({"signal_bar_ms": int(bar), "max_abs_difference": gap})
    return out


def _backtest_period(frame: pd.DataFrame, opened: int, closed: int, bar_ms: int) -> Optional[Dict[str, float]]:
    """The researched backtest over the bars one paper period was held, if every bar is known."""
    bars = int((closed - opened) // bar_ms)
    if frame.empty or bars <= 0:
        return None
    rows = frame.loc[(frame.index >= opened) & (frame.index < closed)]
    if len(rows) != bars or bool(rows["exit_price_missing"].any()):
        return None
    if "unpriced_held" in rows and bool((rows["unpriced_held"] > 0).any()):
        return None  # still holding a coin whose exit has no price (R1b-2)
    if "funding_pending" in rows and bool((rows["funding_pending"] > 0).any()):
        return None  # a held coin's funding is unknown (R1a): never summed as zero
    out: Dict[str, Any] = {part: float(rows[part].sum()) for part in ("gross", "funding", "cost", "turnover")}
    out["net"] = float(np.prod(1.0 + rows["net"].to_numpy()) - 1.0)  # compounded over the bars
    out["bars"] = bars
    return out


def _book(gross: float, turnover: float, funding: float, net: float, costs: Costs) -> Dict[str, float]:
    return {"gross": gross, "traded_value": turnover, "fee": turnover * costs.fee_bps_per_side / 10_000.0,
            "slippage": turnover * costs.slippage_bps_per_side / 10_000.0, "funding": funding, "net": net}


def _breakdown(trial: Any, panels: Mapping[str, pd.DataFrame], research: Mapping[str, Any],
               paper: Mapping[str, Optional[float]], backtest: Mapping[str, Any], opened: int, closed: int,
               bar_ms: int) -> Optional[Dict[str, Any]]:
    """Both books of one settled period, per coin and per part, and the net difference by cause."""
    close, weights = research["close"], research["weights"]
    symbols = list(panels["weight"].columns)
    if close.empty or opened not in close.index or closed not in close.index or opened not in weights.index:
        return None
    w_paper = panels["weight"].loc[opened].astype(float)
    w_back = weights.loc[opened].reindex(symbols).fillna(0.0).astype(float)
    signal_close = close.loc[opened].reindex(symbols)
    exit_close = close.loc[closed].reindex(symbols)
    move_close = (exit_close / signal_close - 1.0)
    held = (w_paper != 0.0) | (w_back != 0.0)
    if bool(move_close[held].isna().any()):
        return None  # a held coin has no daily close at one end: nothing to compare against
    move_close = move_close.where(held, 0.0)
    entry, exit_ = panels["price"].loc[opened], panels["price"].loc[closed]
    move_fill = (exit_ / entry - 1.0).where(w_paper != 0.0, 0.0)
    positions: Dict[str, Any] = {}
    paper_windows: Dict[str, Any] = {}
    for symbol in symbols:
        entry_ms, exit_ms = panels["fill_time"].at[opened, symbol], panels["fill_time"].at[closed, symbol]
        row = {"paper_weight": float(w_paper[symbol]), "backtest_weight": float(w_back[symbol]),
               "signal_close": _finite(signal_close[symbol]), "exit_close": _finite(exit_close[symbol])}
        if w_paper[symbol] != 0.0:
            row.update({"entry_fill_price": _finite(entry[symbol]), "exit_fill_price": _finite(exit_[symbol]),
                        "entry_fill_ms": int(entry_ms), "exit_fill_ms": int(exit_ms),
                        "entry_fill_delay_ms": int(entry_ms) - (opened + bar_ms),
                        "exit_fill_delay_ms": int(exit_ms) - (closed + bar_ms)})
            if row["signal_close"] and row["exit_close"]:
                row["entry_fill_vs_close_pct"] = (row["entry_fill_price"] / row["signal_close"] - 1.0) * 100.0
                row["exit_fill_vs_close_pct"] = (row["exit_fill_price"] / row["exit_close"] - 1.0) * 100.0
            paper_windows[symbol] = {"after_ms": int(entry_ms), "until_ms": int(exit_ms)}
        positions[symbol] = row
    costs = trial.costs
    paper_book = _book(paper["gross"], paper["turnover"], paper["funding"], paper["net"], costs)
    back_book = _book(backtest["gross"], backtest["turnover"], backtest["funding"], backtest["net"], costs)
    back_book["bars"] = backtest["bars"]
    held_on_closes = float((w_back * move_close).sum())
    causes = {
        "position": float(((w_paper - w_back) * move_close).sum()),
        "fill_timing_and_price": float((w_paper * (move_fill - move_close)).sum()),
        "rebalancing": held_on_closes - back_book["gross"],
        "funding": paper_book["funding"] - back_book["funding"],
        "fee": back_book["fee"] - paper_book["fee"],
        "slippage": back_book["slippage"] - paper_book["slippage"],
        "compounding": (back_book["gross"] + back_book["funding"] - backtest["cost"]) - back_book["net"],
    }
    difference = paper_book["net"] - back_book["net"]
    return {"positions": positions, "paper": paper_book, "backtest": back_book,
            "funding_windows": {"paper": paper_windows,
                                "backtest": {"after_ms": opened + bar_ms, "until_ms": closed + bar_ms}},
            "difference_net": difference, "difference_by_cause": causes,
            "unexplained": difference - sum(causes.values())}


def reconcile(trial: Any) -> Dict[str, Any]:
    """Compare every closed paper period with the backtest on the same data."""
    bar_ms = timeframe_to_milliseconds(trial.spec.signal_timeframe)
    periods = trial.periods()
    panels = _paper_panels(trial)
    replay = _replay_on_fills(trial, panels)
    first_bar = int(panels["weight"].index.min()) if len(panels["weight"]) else None
    research = _research(trial, first_bar)
    records: List[Dict[str, Any]] = []
    for period in ([] if periods.empty else periods.to_dict("records")):
        opened, closed_bar = int(period["opened_signal_bar_ms"]), int(period["closed_signal_bar_ms"])
        paper = {part: _finite(period.get(part)) for part in _PARTS}
        settled = period["status"] == "settled"
        replayed = _row(replay, opened)
        backtest = _backtest_period(research["frame"], opened, closed_bar, bar_ms)
        record: Dict[str, Any] = {
            "opened_signal_bar_ms": opened, "closed_signal_bar_ms": closed_bar,
            "paper_status": period["status"],
            "skipped_signal_bars": max(0, int((closed_bar - opened) // bar_ms) - 1),
            "held_ms": int(period["exit_decision_ms"]) - int(period["entry_decision_ms"]),
            "paper": paper, "replay_on_paper_fills": replayed, "backtest": backtest,
            "accounting_ok": None,  # None: nothing settled to compare yet
        }
        if settled and replayed is not None:
            diff = {part: replayed[part] - paper[part] for part in _PARTS if paper[part] is not None}
            record["accounting_difference"] = diff
            record["accounting_ok"] = all(abs(v) <= TOLERANCE for v in diff.values())
        record["breakdown"], record["breakdown_missing"] = None, None
        if settled and backtest is not None and paper["net"] is not None:
            record["timing_difference_net"] = paper["net"] - backtest["net"]
            record["breakdown"] = _breakdown(trial, panels, research, paper, backtest, opened, closed_bar, bar_ms)
            if record["breakdown"] is None:
                record["breakdown_missing"] = "close_missing"
        else:
            record["breakdown_missing"] = "paper_not_settled" if not settled else "backtest_unknown"
        records.append(record)

    settled = [r for r in records if r["paper_status"] == "settled"]
    compared = [r for r in settled if r["accounting_ok"] is not None]
    timed = [r for r in settled if r["backtest"] is not None]
    mismatches = _weight_mismatches(panels["weight"], research["weights"])
    paper_held = float(sum(r["held_ms"] for r in settled))
    broken = [r["breakdown"] for r in settled if r["breakdown"] is not None]
    by_cause = {cause: float(sum(b["difference_by_cause"][cause] for b in broken)) for cause in CAUSES}
    summary: Dict[str, Any] = {
        "periods_closed": len(records), "periods_settled": len(settled), "periods_compared": len(compared),
        "accounting_ok": bool(compared) and all(r["accounting_ok"] for r in compared),
        "accounting_failures": [r["opened_signal_bar_ms"] for r in compared if not r["accounting_ok"]],
        "max_accounting_difference": max((abs(v) for r in compared for v in r["accounting_difference"].values()),
                                         default=None),
        "weights_match": not mismatches, "weight_mismatches": mismatches,
        "skipped_signal_bars": int(sum(r["skipped_signal_bars"] for r in records)),
        "paper_held_days": paper_held / 86_400_000,
        "paper_annualized_return_pct": _annualized([r["paper"]["net"] for r in settled], paper_held),
        "backtest_annualized_return_pct": _annualized([r["backtest"]["net"] for r in timed],
                                                      float(sum(r["held_ms"] for r in timed))),
        "timing_difference_net_total": float(sum(r["timing_difference_net"] for r in timed)) if timed else None,
        "periods_broken_down": len(broken),
        "difference_by_cause": by_cause if broken else None,
        "largest_cause": max(CAUSES, key=lambda c: abs(by_cause[c])) if broken else None,
        "max_unexplained": max((abs(b["unexplained"]) for b in broken), default=None),
        "explanations": dict(EXPLANATIONS),
        "opening_cost": {"paper": records[0]["paper"]["cost"] if records else None,
                         "backtest": (records[0]["backtest"] or {}).get("cost") if records else None},
        "closing_cost": _closing_costs(trial, panels, research["weights"]),
    }
    return {"version": RECONCILE_VERSION, "trial_id": trial.spec.trial_id, "tolerance": TOLERANCE,
            "summary": summary, "periods": records}


def _closing_costs(trial: Any, panels: Mapping[str, pd.DataFrame],
                   research_weights: pd.DataFrame) -> Dict[str, Optional[float]]:
    """Cost of closing the latest weights now, on each path. Neither path books it."""
    per_unit = trial.costs.per_unit_turnover
    weight = panels["weight"]
    paper = float(weight.iloc[-1].abs().sum() * per_unit) if len(weight) else None
    latest = research_weights.dropna(how="all")
    backtest = float(latest.iloc[-1].fillna(0.0).abs().sum() * per_unit) if len(latest) else None
    return {"paper": paper, "backtest": backtest}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m learning.research.paper_backtest_reconcile",
                                     description="Reconcile a rule-paper trial with the backtest, period by period")
    parser.add_argument("--trial-id", required=True)
    parser.add_argument("--db", help="learning database path (default: the scanner's)")
    parser.add_argument("--json", dest="json_path")
    args = parser.parse_args(argv)
    from learning.store import LearningStore

    if args.db:
        store = LearningStore(args.db)
    else:
        from config import LEARNING

        store = LearningStore(LEARNING.database_path)
    report = reconcile(trial_from_store(store, args.trial_id))
    text = json.dumps(report, indent=2, default=str)
    if args.json_path:
        with open(args.json_path, "w", encoding="utf-8") as handle:
            handle.write(text)
    print(json.dumps(report["summary"], indent=2, default=str))
    return 0 if report["summary"]["accounting_ok"] or not report["summary"]["periods_compared"] else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
