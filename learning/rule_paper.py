"""Forward paper trial for one fixed portfolio rule. No orders, no keys.

A backtest can be tuned after the fact; a forward trial cannot. Each ``step``
records the rule's target weights from the latest closed signal bar, together
with a paper fill price per coin: the close of the newest 1h bar already in the
store when the decision is recorded. P&L is then measured from one recorded
fill to the next, with fee and slippage on traded weight and the real funding
settled while the position was held.

Rules that keep this honest:

* The rule, its parameters, the basket and the start date are fixed when the
  trial is created and cannot change under the same trial id.
* A decision is only ever recorded for the newest closed signal bar. Bars
  missed while the server was down are skipped, never backfilled.
* A fill price must be fresh (the 1h bar closed at most ``max_price_age_ms``
  before the decision); a coin without one is held flat for that period.
* Funding not yet in the store makes the period ``funding_pending``: it is
  reported, but left out of the totals until the funding arrives.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence

import numpy as np
import pandas as pd

from learning.data_quality import timeframe_to_milliseconds
from learning.robustness import max_drawdown_pct
from learning.rule_portfolio import Costs, load_panel, rule_weights

RULE_PAPER_VERSION = 1
_HOUR_MS = 3_600_000

SCHEMA = """
CREATE TABLE IF NOT EXISTS rule_paper_trials (
    trial_id TEXT PRIMARY KEY,
    rule TEXT NOT NULL,
    params_json TEXT NOT NULL,
    symbols_json TEXT NOT NULL,
    signal_timeframe TEXT NOT NULL,
    start_ms INTEGER NOT NULL,
    created_at_ms INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS rule_paper_decisions (
    trial_id TEXT NOT NULL,
    signal_bar_ms INTEGER NOT NULL,
    symbol TEXT NOT NULL,
    weight REAL NOT NULL,
    fill_price REAL,
    fill_time_ms INTEGER,
    recorded_at_ms INTEGER NOT NULL,
    PRIMARY KEY (trial_id, signal_bar_ms, symbol)
);
"""


@dataclass(frozen=True)
class TrialSpec:
    trial_id: str
    rule: str
    params: Mapping[str, int]
    symbols: Sequence[str]
    signal_timeframe: str = "1d"
    start_ms: int = 0


def existing_start_ms(store: Any, trial_id: str) -> Optional[int]:
    """Start date of a trial already registered in the store, if any."""
    with store._connect() as conn:
        conn.executescript(SCHEMA)
        row = conn.execute("SELECT start_ms FROM rule_paper_trials WHERE trial_id=?", (trial_id,)).fetchone()
    return None if row is None else int(row[0])


def first_decision_ms(store: Any, trial_id: str) -> Optional[int]:
    """Signal bar of the trial's first recorded forward decision, if any."""
    with store._connect() as conn:
        conn.executescript(SCHEMA)
        row = conn.execute("SELECT MIN(signal_bar_ms) FROM rule_paper_decisions WHERE trial_id=?",
                           (trial_id,)).fetchone()
    return None if row is None or row[0] is None else int(row[0])


class RulePaperTrial:
    def __init__(self, store: Any, spec: TrialSpec, *, exchange: str = "binance",
                 costs: Costs = Costs(), price_timeframe: str = "1h",
                 max_price_age_ms: int = 2 * _HOUR_MS):
        self.store = store
        self.spec = spec
        self.exchange = exchange
        self.costs = costs
        self.price_timeframe = price_timeframe
        self.max_price_age_ms = int(max_price_age_ms)
        with store._connect() as conn:
            conn.executescript(SCHEMA)
        self._register()

    def _register(self) -> None:
        spec = self.spec
        row = (spec.trial_id, spec.rule, json.dumps(dict(spec.params), sort_keys=True),
               json.dumps(list(spec.symbols)), spec.signal_timeframe, int(spec.start_ms))
        with self.store._connect() as conn:
            existing = conn.execute(
                "SELECT rule, params_json, symbols_json, signal_timeframe, start_ms "
                "FROM rule_paper_trials WHERE trial_id=?", (spec.trial_id,)).fetchone()
            if existing is None:
                conn.execute("INSERT INTO rule_paper_trials VALUES (?, ?, ?, ?, ?, ?, ?)",
                             (*row, int(time.time() * 1000)))
            elif tuple(existing) != row[1:]:
                raise ValueError(f"trial {spec.trial_id!r} already exists with different settings; "
                                 "start a new trial id instead of changing a running one")

    # -- recording -----------------------------------------------------------------
    def _latest_prices(self, now_ms: int) -> Dict[str, Dict[str, float]]:
        interval = timeframe_to_milliseconds(self.price_timeframe)
        prices: Dict[str, Dict[str, float]] = {}
        with self.store._connect() as conn:
            for symbol in self.spec.symbols:
                row = conn.execute(
                    "SELECT event_time_ms, close FROM bars WHERE exchange=? AND symbol=? AND timeframe=? "
                    "AND event_time_ms + ? <= ? ORDER BY event_time_ms DESC LIMIT 1",
                    (self.exchange, symbol, self.price_timeframe, interval, int(now_ms))).fetchone()
                if row is None:
                    continue
                close_ms = int(row[0]) + interval
                if now_ms - close_ms <= self.max_price_age_ms:
                    prices[symbol] = {"price": float(row[1]), "time_ms": close_ms}
        return prices

    def step(self, now_ms: Optional[int] = None) -> Dict[str, Any]:
        """Record a decision for the newest closed signal bar, if not recorded yet."""
        now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
        interval = timeframe_to_milliseconds(self.spec.signal_timeframe)
        close, funding = load_panel(self.store, self.exchange, list(self.spec.symbols),
                                    self.spec.signal_timeframe)
        close = close.loc[close.index + interval <= now_ms]
        if close.empty:
            return {"status": "no_closed_signal_bar"}
        signal_bar = int(close.index.max())
        if signal_bar < self.spec.start_ms:
            return {"status": "before_start", "signal_bar_ms": signal_bar}
        with self.store._connect() as conn:
            done = conn.execute("SELECT 1 FROM rule_paper_decisions WHERE trial_id=? AND signal_bar_ms=? LIMIT 1",
                                (self.spec.trial_id, signal_bar)).fetchone()
            last = conn.execute("SELECT MAX(signal_bar_ms) FROM rule_paper_decisions WHERE trial_id=?",
                                (self.spec.trial_id,)).fetchone()[0]
        if done:
            return {"status": "already_recorded", "signal_bar_ms": signal_bar}
        if last is not None and signal_bar < int(last):
            return {"status": "older_than_recorded", "signal_bar_ms": signal_bar}
        weights = rule_weights(self.spec.rule, self.spec.params, close,
                               funding.reindex(close.index)).iloc[-1]
        prices = self._latest_prices(now_ms)
        rows = []
        for symbol in self.spec.symbols:
            weight = float(weights.get(symbol, 0.0) or 0.0)
            fill = prices.get(symbol)
            if fill is None:
                weight = 0.0  # no fresh price: stay flat rather than invent a fill
            rows.append((self.spec.trial_id, signal_bar, symbol, weight,
                         fill["price"] if fill else None, fill["time_ms"] if fill else None, now_ms))
        with self.store._connect() as conn:
            conn.executemany("INSERT INTO rule_paper_decisions VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
        skipped = 0 if last is None else max(0, int((signal_bar - int(last)) // interval) - 1)
        return {"status": "recorded", "signal_bar_ms": signal_bar, "recorded_at_ms": now_ms,
                "gross_exposure": float(sum(abs(r[3]) for r in rows)),
                "coins_without_fresh_price": [r[2] for r in rows if r[4] is None],
                "missed_signal_bars": skipped}

    # -- reporting -----------------------------------------------------------------
    def decisions(self) -> pd.DataFrame:
        with self.store._connect() as conn:
            rows = conn.execute(
                "SELECT signal_bar_ms, symbol, weight, fill_price, fill_time_ms, recorded_at_ms "
                "FROM rule_paper_decisions WHERE trial_id=? ORDER BY signal_bar_ms, symbol",
                (self.spec.trial_id,)).fetchall()
        return pd.DataFrame([dict(r) for r in rows],
                            columns=["signal_bar_ms", "symbol", "weight", "fill_price", "fill_time_ms",
                                     "recorded_at_ms"])

    def _funding_sum(self, symbol: str, start_ms: int, end_ms: int) -> Optional[float]:
        from learning._store_helpers import _canonical_contract_symbol

        with self.store._connect() as conn:
            covered = conn.execute("SELECT MAX(funding_time_ms) FROM funding_rates WHERE exchange=? AND symbol=?",
                                   (self.exchange, _canonical_contract_symbol(symbol))).fetchone()[0]
            if covered is None or int(covered) < end_ms - 9 * _HOUR_MS:
                return None
            total = conn.execute(
                "SELECT COALESCE(SUM(funding_rate), 0) FROM funding_rates WHERE exchange=? AND symbol=? "
                "AND funding_time_ms>? AND funding_time_ms<=?",
                (self.exchange, _canonical_contract_symbol(symbol), int(start_ms), int(end_ms))).fetchone()[0]
        return float(total)

    def periods(self) -> pd.DataFrame:
        """One row per closed holding period: from one recorded decision to the next."""
        frame = self.decisions()
        if frame.empty:
            return pd.DataFrame()
        per_bar = {bar: group.set_index("symbol") for bar, group in frame.groupby("signal_bar_ms")}
        bars = sorted(per_bar)
        records = []
        previous_weights = pd.Series(0.0, index=list(self.spec.symbols))
        for open_bar, close_bar in zip(bars, bars[1:]):
            entry, exit_ = per_bar[open_bar], per_bar[close_bar]
            weights = entry["weight"].reindex(self.spec.symbols).fillna(0.0)
            returns = (exit_["fill_price"] / entry["fill_price"] - 1.0).reindex(self.spec.symbols)
            held = weights.where(returns.notna(), 0.0)
            gross = float((held * returns.fillna(0.0)).sum())
            turnover = float((weights - previous_weights).abs().sum())
            funding_total, pending = 0.0, False
            for symbol, weight in held.items():
                if weight == 0.0:
                    continue
                paid = self._funding_sum(symbol, int(entry.loc[symbol, "fill_time_ms"]),
                                         int(exit_.loc[symbol, "fill_time_ms"]))
                if paid is None:
                    pending = True
                    continue
                funding_total -= weight * paid
            cost = turnover * self.costs.per_unit_turnover
            records.append({
                "opened_signal_bar_ms": int(open_bar), "closed_signal_bar_ms": int(close_bar),
                "entry_time_ms": int(entry["recorded_at_ms"].max()), "exit_time_ms": int(exit_["recorded_at_ms"].max()),
                "gross": gross, "funding": funding_total, "cost": cost, "net": gross + funding_total - cost,
                "turnover": turnover, "funding_pending": pending,
            })
            # Weights drift with prices until the next rebalance.
            drifted = held * (1.0 + returns.fillna(0.0))
            previous_weights = drifted / (1.0 + gross)
        return pd.DataFrame(records)

    def report(self, backtest_reference: Optional[Mapping[str, Any]] = None,
               now_ms: Optional[int] = None) -> Dict[str, Any]:
        periods = self.periods()
        decisions = self.decisions()
        settled = periods.loc[~periods["funding_pending"]] if not periods.empty else periods
        net = settled["net"].to_numpy(dtype=float) if not settled.empty else np.array([])
        summary: Dict[str, Any] = {
            "periods_closed": int(len(periods)),
            "periods_settled": int(len(settled)),
            "periods_funding_pending": int(periods["funding_pending"].sum()) if not periods.empty else 0,
        }
        if len(net):
            summary.update({
                "total_return_pct": float((np.prod(1.0 + net) - 1.0) * 100.0),
                "mean_pct_per_period": float(net.mean() * 100.0),
                "win_rate": float((net > 0).mean()),
                "max_drawdown_pct": max_drawdown_pct(net * 100.0),
                "gross_pct": float(settled["gross"].sum() * 100.0),
                "funding_pct": float(settled["funding"].sum() * 100.0),
                "cost_pct": float(settled["cost"].sum() * 100.0),
            })
            if len(net) >= 2 and net.std(ddof=1) > 0:
                summary["sharpe_annualized"] = float(net.mean() / net.std(ddof=1) * np.sqrt(365.0))
        current = {}
        if not decisions.empty:
            latest = decisions.loc[decisions["signal_bar_ms"] == decisions["signal_bar_ms"].max()]
            current = {"signal_bar_ms": int(latest["signal_bar_ms"].iloc[0]),
                       "positions": {r.symbol: round(float(r.weight), 4) for r in latest.itertuples() if r.weight}}
        return {
            "version": RULE_PAPER_VERSION,
            "trial_id": self.spec.trial_id, "rule": self.spec.rule, "params": dict(self.spec.params),
            "symbols": list(self.spec.symbols), "start_ms": int(self.spec.start_ms),
            "decisions_recorded": int(decisions["signal_bar_ms"].nunique()) if not decisions.empty else 0,
            "forward": summary, "current_target": current,
            "backtest_reference": dict(backtest_reference or {}),
            "paper_only": True,
            "generated_at_ms": int(time.time() * 1000) if now_ms is None else int(now_ms),
        }


def render_paper_markdown(report: Mapping[str, Any]) -> str:
    forward = report["forward"]
    reference = report.get("backtest_reference") or {}

    def fmt(value, digits=2):
        return "n/a" if value is None else f"{value:.{digits}f}"

    lines = [f"# Paper trial `{report['trial_id']}`: {report['rule']} {report['params']}", "",
             f"Decisions recorded: {report['decisions_recorded']}. Closed periods: {forward['periods_closed']} "
             f"({forward['periods_funding_pending']} waiting for funding data).", "",
             "| | Forward paper | Backtest 2026 (reference) |", "|---|---|---|",
             f"| Total return % | {fmt(forward.get('total_return_pct'))} | {fmt(reference.get('total_return_pct'))} |",
             f"| Mean % per day | {fmt(forward.get('mean_pct_per_period'), 3)} | {fmt(reference.get('mean_pct_per_bar'), 3)} |",
             f"| Sharpe (annualized) | {fmt(forward.get('sharpe_annualized'))} | {fmt(reference.get('sharpe'))} |",
             f"| Max drawdown % | {fmt(forward.get('max_drawdown_pct'))} | {fmt(reference.get('max_drawdown_pct'))} |",
             "", f"Paid so far: costs {fmt(forward.get('cost_pct'))}%, funding {fmt(forward.get('funding_pct'))}% "
             f"(negative funding is a cost).", "",
             "Paper only: no order was sent. A few weeks of forward results are noise; judge after at least "
             "90 settled days, and compare against the backtest's spread, not just its mean."]
    current = report.get("current_target") or {}
    if current.get("positions"):
        lines += ["", "Current paper target weights: " + ", ".join(
            f"{symbol.split('/')[0]} {weight:+.3f}" for symbol, weight in sorted(current["positions"].items()))]
    return "\n".join(lines) + "\n"
