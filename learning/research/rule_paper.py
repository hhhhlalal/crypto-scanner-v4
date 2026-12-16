"""Forward paper trial for one fixed portfolio rule. No orders, no keys.

A backtest can be tuned after the fact; a forward trial cannot. Each ``step``
records the rule's target weights from the latest closed signal bar and the
moment the decision was made. The paper fill is the open of the first price
bar that starts at or after the decision plus a fixed latency: a price that
could still be traded when the decision was made, never one from before it.
That bar is often not in the store yet, so a fill can be pending.

P&L is measured from one fill to the next, with fee and slippage on traded
weight and the real funding settled while the position was held.

Rules that keep this honest (rule-paper v2):

* Every setting that changes a result (rule, parameters, basket, start, exchange,
  timeframes, price source, fill rule, latency, maximum price age, costs, the
  code version) is locked by a hash when the trial is created. Changing any of
  them needs a new trial id.
* A decision is only ever recorded for the newest closed signal bar. Bars
  missed while the server was down are skipped, never backfilled. Recording is
  idempotent: a restart never adds a second decision, trade or cost.
* A missing price never turns a position into cash. The target weight is kept;
  a period whose entry or exit fill is missing is ``price_pending`` and is left
  out of the totals until the price arrives, and the next period's trading cost
  (which depends on how the pending period drifted) is ``cost_pending``.
* Funding is summed only when every settlement the schedule expects in the
  holding window is stored (``funding_coverage``); a missing one anywhere in
  the window, or one not yet archived, makes the period ``funding_pending``.
* A contract delisted with a sourced settlement (``learning.portfolio.contract_settlement``,
  delisting-settlement-v1) fills at the settlement price at the settlement time
  for any fill due at or after it; without one the fill stays pending. Only fills
  that were pending forever change, so running trials keep their lock.
* Trials recorded by rule-paper v1 (fills from the close before the decision,
  weights zeroed on a missing price) are kept as they are but cannot be
  continued; start a new trial id.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence

import numpy as np
import pandas as pd

from learning.storage.data_quality import timeframe_to_milliseconds
from learning.evaluation.robustness import max_drawdown_pct
from learning.portfolio.contract_settlement import DELISTING_SETTLEMENT_VERSION, settlements_for
from learning.research.rule_portfolio import (Costs, KNOWN_PART_NOTE, funding_coverage, known_part_stats, load_panel,
                                     price_gap_summary, price_gap_text, rule_weights, selection_slice, summarize,
                                     with_settlements)

RULE_PAPER_VERSION = 2
FILL_RULE = "open_of_first_bar_starting_at_or_after_decision_plus_latency"
_HOUR_MS = 3_600_000

SCHEMA = """
CREATE TABLE IF NOT EXISTS rule_paper_v2_trials (
    trial_id TEXT PRIMARY KEY,
    version INTEGER NOT NULL,
    config_json TEXT NOT NULL,
    config_hash TEXT NOT NULL,
    start_ms INTEGER NOT NULL,
    created_at_ms INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS rule_paper_v2_decisions (
    trial_id TEXT NOT NULL,
    signal_bar_ms INTEGER NOT NULL,
    symbol TEXT NOT NULL,
    weight REAL NOT NULL,
    signal_ready_ms INTEGER NOT NULL,
    decision_ms INTEGER NOT NULL,
    fill_due_ms INTEGER NOT NULL,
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


def _table_exists(conn: Any, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def legacy_trial_version(store: Any, trial_id: str) -> Optional[int]:
    """1 if ``trial_id`` was recorded by rule-paper v1 (old tables), else None."""
    with store._connect() as conn:
        if not _table_exists(conn, "rule_paper_trials"):
            return None
        row = conn.execute("SELECT 1 FROM rule_paper_trials WHERE trial_id=?", (trial_id,)).fetchone()
    return None if row is None else 1


def existing_start_ms(store: Any, trial_id: str) -> Optional[int]:
    """Start date of a trial already registered in the store, if any."""
    with store._connect() as conn:
        conn.executescript(SCHEMA)
        row = conn.execute("SELECT start_ms FROM rule_paper_v2_trials WHERE trial_id=?", (trial_id,)).fetchone()
        if row is None and _table_exists(conn, "rule_paper_trials"):
            row = conn.execute("SELECT start_ms FROM rule_paper_trials WHERE trial_id=?", (trial_id,)).fetchone()
    return None if row is None else int(row[0])


def first_decision_ms(store: Any, trial_id: str) -> Optional[int]:
    """Signal bar of the trial's first recorded forward decision, if any."""
    with store._connect() as conn:
        conn.executescript(SCHEMA)
        row = conn.execute("SELECT MIN(signal_bar_ms) FROM rule_paper_v2_decisions WHERE trial_id=?",
                           (trial_id,)).fetchone()
    return None if row is None or row[0] is None else int(row[0])


def _code_hash() -> str:
    """Hash of the code that turns prices into weights; editing it needs a new trial."""
    return hashlib.sha256(inspect.getsource(rule_weights).encode("utf-8")).hexdigest()[:16]


class RulePaperTrial:
    def __init__(self, store: Any, spec: TrialSpec, *, exchange: str = "binance",
                 costs: Costs = Costs(), price_timeframe: str = "1h",
                 max_price_age_ms: int = 2 * _HOUR_MS, latency_ms: int = 60_000,
                 funding_interval_hours: float = 8.0):
        if latency_ms < 1:
            raise ValueError("latency_ms must be at least 1 ms, so the fill comes after the decision")
        self.store = store
        self.spec = spec
        self.exchange = exchange
        self.costs = costs
        self.price_timeframe = price_timeframe
        self.max_price_age_ms = int(max_price_age_ms)
        self.latency_ms = int(latency_ms)
        self.funding_interval_hours = float(funding_interval_hours)
        if legacy_trial_version(store, spec.trial_id):
            raise ValueError(f"trial {spec.trial_id!r} was recorded by rule-paper v1, whose fills used prices "
                             "from before the decision; its rows are kept, but start a new trial id to continue")
        with store._connect() as conn:
            conn.executescript(SCHEMA)
        self._register()

    def config(self) -> Dict[str, Any]:
        spec = self.spec
        return {
            "version": RULE_PAPER_VERSION, "rule": spec.rule, "params": dict(sorted(dict(spec.params).items())),
            "symbols": list(spec.symbols), "signal_timeframe": spec.signal_timeframe,
            "start_ms": int(spec.start_ms), "exchange": self.exchange, "price_timeframe": self.price_timeframe,
            "price_source": "bars.open", "fill_rule": FILL_RULE, "latency_ms": self.latency_ms,
            "max_price_age_ms": self.max_price_age_ms, "funding_interval_hours": self.funding_interval_hours,
            "funding_check": "funding_coverage_v1",
            "fee_bps_per_side": float(self.costs.fee_bps_per_side),
            "slippage_bps_per_side": float(self.costs.slippage_bps_per_side),
            "sizing": "rule_weights", "schedule": "once_per_closed_signal_bar", "code_hash": _code_hash(),
        }

    def config_hash(self) -> str:
        return hashlib.sha256(json.dumps(self.config(), sort_keys=True).encode("utf-8")).hexdigest()

    def _register(self) -> None:
        config = self.config()
        digest = self.config_hash()
        with self.store._connect() as conn:
            existing = conn.execute("SELECT config_json, config_hash FROM rule_paper_v2_trials WHERE trial_id=?",
                                    (self.spec.trial_id,)).fetchone()
            if existing is None:
                conn.execute("INSERT OR IGNORE INTO rule_paper_v2_trials VALUES (?, ?, ?, ?, ?, ?)",
                             (self.spec.trial_id, RULE_PAPER_VERSION, json.dumps(config, sort_keys=True), digest,
                              int(self.spec.start_ms), int(time.time() * 1000)))
                existing = conn.execute("SELECT config_json, config_hash FROM rule_paper_v2_trials "
                                        "WHERE trial_id=?", (self.spec.trial_id,)).fetchone()
            if existing[1] != digest:
                stored = json.loads(existing[0])
                changed = sorted(key for key in set(stored) | set(config) if stored.get(key) != config.get(key))
                raise ValueError(f"trial {self.spec.trial_id!r} already exists with different settings "
                                 f"({', '.join(changed)}); start a new trial id instead of changing a running one")

    # -- recording -----------------------------------------------------------------
    def step(self, now_ms: Optional[int] = None) -> Dict[str, Any]:
        """Record a decision for the newest closed signal bar, if not recorded yet."""
        now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
        interval = timeframe_to_milliseconds(self.spec.signal_timeframe)
        close, funding = load_panel(self.store, self.exchange, list(self.spec.symbols),
                                    self.spec.signal_timeframe)
        close = with_settlements(close)
        close = close.loc[close.index + interval <= now_ms]
        if close.empty:
            return {"status": "no_closed_signal_bar"}
        signal_bar = int(close.index.max())
        if signal_bar < self.spec.start_ms:
            return {"status": "before_start", "signal_bar_ms": signal_bar}
        with self.store._connect() as conn:
            done = conn.execute("SELECT 1 FROM rule_paper_v2_decisions WHERE trial_id=? AND signal_bar_ms=? "
                                "LIMIT 1", (self.spec.trial_id, signal_bar)).fetchone()
            last = conn.execute("SELECT MAX(signal_bar_ms) FROM rule_paper_v2_decisions WHERE trial_id=?",
                                (self.spec.trial_id,)).fetchone()[0]
        if done:
            return {"status": "already_recorded", "signal_bar_ms": signal_bar}
        if last is not None and signal_bar < int(last):
            return {"status": "older_than_recorded", "signal_bar_ms": signal_bar}
        funding = funding.reindex(close.index)
        if self.spec.rule == "carry" and len(close) >= 2:
            # A funding signal needs the signal day's funding complete. That day is
            # unknown until the settlement due at its close is stored (R1a review,
            # P1-1); wait for it rather than record a decision on a partial day.
            # A coin whose funding was already unknown the day before is not waited for.
            latest, before = funding.iloc[-1], funding.iloc[-2]
            waiting = sorted(str(s) for s in close.columns
                             if pd.notna(close[s].iloc[-1]) and pd.isna(latest[s]) and pd.notna(before[s]))
            if waiting:
                return {"status": "signal_funding_pending", "signal_bar_ms": signal_bar, "symbols": waiting}
        weights = rule_weights(self.spec.rule, self.spec.params, close, funding).iloc[-1]
        due = now_ms + self.latency_ms
        rows = [(self.spec.trial_id, signal_bar, symbol, float(weights.get(symbol, 0.0) or 0.0),
                 signal_bar + interval, now_ms, due) for symbol in self.spec.symbols]
        with self.store._connect() as conn:
            # The primary key makes a second writer for the same bar a no-op, never a second trade.
            conn.executemany("INSERT OR IGNORE INTO rule_paper_v2_decisions VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
        skipped = 0 if last is None else max(0, int((signal_bar - int(last)) // interval) - 1)
        return {"status": "recorded", "signal_bar_ms": signal_bar, "recorded_at_ms": now_ms,
                "fill_due_ms": due, "gross_exposure": float(sum(abs(r[3]) for r in rows)),
                "missed_signal_bars": skipped}

    # -- reporting -----------------------------------------------------------------
    def decisions(self) -> pd.DataFrame:
        columns = ["signal_bar_ms", "symbol", "weight", "signal_ready_ms", "decision_ms", "fill_due_ms"]
        with self.store._connect() as conn:
            rows = conn.execute(
                f"SELECT {', '.join(columns)} FROM rule_paper_v2_decisions WHERE trial_id=? "
                "ORDER BY signal_bar_ms, symbol", (self.spec.trial_id,)).fetchall()
        return pd.DataFrame([dict(r) for r in rows], columns=columns)

    def _fill(self, conn: Any, symbol: str, due_ms: int,
              settlement: Optional[Mapping[str, Any]] = None) -> Optional[Dict[str, Any]]:
        """Open of the first stored bar starting at or after ``due_ms``, if it is not too late.

        A contract settled at or before ``due_ms`` cannot be traded then: its fill
        is the sourced settlement price at the settlement time.
        """
        if settlement is not None and settlement.get("status") == "known" \
                and int(settlement["settled_at_ms"]) <= int(due_ms):
            return {"fill_price": float(settlement["price"]), "fill_time_ms": int(settlement["settled_at_ms"]),
                    "fill_source": "settlement"}
        row = conn.execute(
            "SELECT event_time_ms, open FROM bars WHERE exchange=? AND symbol=? AND timeframe=? "
            "AND event_time_ms >= ? ORDER BY event_time_ms LIMIT 1",
            (self.exchange, symbol, self.price_timeframe, int(due_ms))).fetchone()
        if row is None or row[1] is None or int(row[0]) - int(due_ms) > self.max_price_age_ms:
            return None  # not in the store yet, or a gap: wait rather than use another price
        return {"fill_price": float(row[1]), "fill_time_ms": int(row[0]), "fill_source": "bar_open"}

    def fills(self) -> pd.DataFrame:
        """Decisions with their paper fill; price and time are empty while the fill is pending."""
        frame = self.decisions()
        prices: List[Optional[float]] = []
        times: List[Optional[int]] = []
        sources: List[Optional[str]] = []
        with self.store._connect() as conn:
            settled = settlements_for(conn, self.exchange, list(self.spec.symbols))
            for row in frame.itertuples():
                fill = self._fill(conn, row.symbol, int(row.fill_due_ms), settled.get(row.symbol))
                prices.append(None if fill is None else fill["fill_price"])
                times.append(None if fill is None else fill["fill_time_ms"])
                sources.append(None if fill is None else fill["fill_source"])
        frame["fill_price"] = pd.Series(prices, index=frame.index, dtype=float)
        frame["fill_time_ms"] = pd.Series(times, index=frame.index, dtype="Int64")
        frame["fill_source"] = pd.Series(sources, index=frame.index, dtype=object)
        return frame

    def _funding_sum(self, symbol: str, start_ms: int, end_ms: int) -> Optional[float]:
        """Long funding settled in (start, end], or None until every settlement is stored.

        A hold that ended at a delisting settlement needs no funding settlement
        after it: recording the settlement also records the delisting time in the
        contract's funding schedule (funding-schedule-v1).
        """
        from learning.storage.datasets import realized_funding_between

        return realized_funding_between(self.store, self.exchange, symbol, int(start_ms), int(end_ms),
                                        self.funding_interval_hours)

    def periods(self) -> pd.DataFrame:
        """One row per closed holding period: from one recorded decision to the next.

        ``status`` is ``settled``, ``price_pending`` (a held coin lacks its entry or
        exit fill), ``cost_pending`` (the trading cost depends on how a pending
        period drifted) or ``funding_pending``. Only ``settled`` rows count in totals.
        """
        frame = self.fills()
        if frame.empty:
            return pd.DataFrame()
        symbols = list(self.spec.symbols)
        per_bar = {bar: group.set_index("symbol") for bar, group in frame.groupby("signal_bar_ms")}
        bars = sorted(per_bar)
        records = []
        previous_weights: Optional[pd.Series] = pd.Series(0.0, index=symbols)
        for open_bar, close_bar in zip(bars, bars[1:]):
            entry, exit_ = per_bar[open_bar], per_bar[close_bar]
            weights = entry["weight"].reindex(symbols).fillna(0.0)
            entry_price = entry["fill_price"].reindex(symbols)
            exit_price = exit_["fill_price"].reindex(symbols)
            held = weights != 0.0
            missing = sorted(s for s in symbols if held[s] and (pd.isna(entry_price[s]) or pd.isna(exit_price[s])))
            record: Dict[str, Any] = {
                "opened_signal_bar_ms": int(open_bar), "closed_signal_bar_ms": int(close_bar),
                "entry_decision_ms": int(entry["decision_ms"].max()), "exit_decision_ms": int(exit_["decision_ms"].max()),
                "gross": np.nan, "funding": np.nan, "cost": np.nan, "net": np.nan, "turnover": np.nan,
                "status": "price_pending", "funding_pending": False, "missing_prices": missing,
                "settled_exits": sorted(s for s in symbols if held[s]
                                        and exit_["fill_source"].reindex(symbols).get(s) == "settlement"),
            }
            if missing:
                records.append(record)
                previous_weights = None  # how this period drifted is unknown
                continue
            returns = (exit_price / entry_price - 1.0).where(held, 0.0).fillna(0.0)
            gross = float((weights * returns).sum())
            funding_total, pending = 0.0, False
            for symbol in symbols:
                if not held[symbol]:
                    continue
                paid = self._funding_sum(symbol, int(entry.loc[symbol, "fill_time_ms"]),
                                         int(exit_.loc[symbol, "fill_time_ms"]))
                if paid is None:
                    pending = True
                    continue
                funding_total -= weights[symbol] * paid
            record.update({"gross": gross, "funding": funding_total, "funding_pending": pending})
            if previous_weights is None:
                record["status"] = "cost_pending"
            else:
                turnover = float((weights - previous_weights).abs().sum())
                cost = turnover * self.costs.per_unit_turnover
                record.update({"turnover": turnover, "cost": cost, "net": gross + funding_total - cost,
                               "status": "funding_pending" if pending else "settled"})
            records.append(record)
            # Weights drift with prices until the next rebalance.
            previous_weights = weights * (1.0 + returns) / (1.0 + gross)
        return pd.DataFrame(records)

    def report(self, backtest_reference: Optional[Mapping[str, Any]] = None,
               now_ms: Optional[int] = None) -> Dict[str, Any]:
        periods = self.periods()
        decisions = self.decisions()
        status = periods["status"] if not periods.empty else pd.Series(dtype=str)
        settled = periods.loc[status == "settled"] if not periods.empty else periods
        net = settled["net"].to_numpy(dtype=float) if not settled.empty else np.array([])
        summary: Dict[str, Any] = {
            "periods_closed": int(len(periods)),
            "periods_settled": int(len(settled)),
            "periods_price_pending": int((status == "price_pending").sum()),
            "periods_cost_pending": int((status == "cost_pending").sum()),
            "periods_funding_pending": int((status == "funding_pending").sum()),
            # "incomplete" means some P&L is not known yet; it is never reported as 0.
            "status": "complete" if len(periods) and len(settled) == len(periods) else
                      ("no_closed_period" if not len(periods) else "incomplete"),
            "total_return_pct": None,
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
            "version": RULE_PAPER_VERSION, "config_hash": self.config_hash(), "fill_rule": FILL_RULE,
            "settlement_rule": DELISTING_SETTLEMENT_VERSION,
            "latency_ms": self.latency_ms,
            "trial_id": self.spec.trial_id, "rule": self.spec.rule, "params": dict(self.spec.params),
            "symbols": list(self.spec.symbols), "start_ms": int(self.spec.start_ms),
            "decisions_recorded": int(decisions["signal_bar_ms"].nunique()) if not decisions.empty else 0,
            "forward": summary, "current_target": current,
            "backtest_reference": dict(backtest_reference or {}),
            "paper_only": True,
            "generated_at_ms": int(time.time() * 1000) if now_ms is None else int(now_ms),
        }


# R1b-3 (2/3), P2-3: a reference that waits for funding shows its known part,
# labelled, and the reason; it was "n/a" in every cell with no reason before.
REFERENCE_RULE = "known-part-reference-v1"


def backtest_reference(result: pd.DataFrame, close_index: pd.Index, *, reference_start_ms: int,
                       forward_start_ms: int, bars_per_year: float = 365.0) -> Dict[str, Any]:
    """Backtest statistics for the rows whose outcome was known before the first forward decision.

    With every bar known this is ``summarize`` of the net series, as before. When a
    held coin's funding is pending, ``status`` stays ``pending_data`` and the known
    part (price moves, costs and the funding that is known) is added under
    ``known_part``, labelled, with the pending bars and coins. Held coins whose
    mark was carried forward over a missing price are counted too.
    """
    rows = selection_slice(result, close_index, split_ms=int(forward_start_ms), start_ms=int(reference_start_ms))
    out = summarize(rows["net"], bars_per_year)
    if out.get("status") == "pending_data":
        out["known_part"] = known_part_stats(rows, bars_per_year)
        out.update(funding_coverage(rows))
    out.update(price_gap_summary(rows))
    out["exit_price_missing_bars"] = int(rows["exit_price_missing"].sum()) if len(rows) else 0
    out["reference_rule"] = REFERENCE_RULE
    out["window"] = {"start_ms": int(reference_start_ms), "end_before_ms": int(forward_start_ms),
                     "rule": "outcome_known_before_first_forward_decision"}
    return out


def _day(ms: Optional[int]) -> str:
    if ms is None:
        return "?"
    return pd.Timestamp(int(ms), unit="ms", tz="UTC").strftime("%Y-%m-%d")


def render_paper_markdown(report: Mapping[str, Any]) -> str:
    forward = report["forward"]
    reference = report.get("backtest_reference") or {}
    waiting = reference.get("status") == "pending_data"
    shown = (reference.get("known_part") or {}) if waiting else reference
    star = "*" if waiting else ""

    def fmt(value, digits=2):
        return "n/a" if value is None else f"{value:.{digits}f}"

    def ref(key, digits=2):
        value = shown.get(key)
        return "n/a" if value is None else f"{value:.{digits}f}{star}"

    lines = [f"# Paper trial `{report['trial_id']}`: {report['rule']} {report['params']}", "",
             f"Decisions recorded: {report['decisions_recorded']}. Closed periods: {forward['periods_closed']} "
             f"({forward['periods_settled']} settled, {forward.get('periods_price_pending', 0)} waiting for prices, "
             f"{forward.get('periods_cost_pending', 0)} waiting on an earlier price, "
             f"{forward['periods_funding_pending']} waiting for funding data).", "",
             "| | Forward paper | Backtest 2026 (reference) |", "|---|---|---|",
             f"| Total return % | {fmt(forward.get('total_return_pct'))} | {ref('total_return_pct')} |",
             f"| Mean % per day | {fmt(forward.get('mean_pct_per_period'), 3)} | {ref('mean_pct_per_bar', 3)} |",
             f"| Sharpe (annualized) | {fmt(forward.get('sharpe_annualized'))} | {ref('sharpe')} |",
             f"| Max drawdown % | {fmt(forward.get('max_drawdown_pct'))} | {ref('max_drawdown_pct')} |"]
    if waiting:
        symbols = ", ".join(str(s).split("/")[0] for s in reference.get("funding_pending_symbols") or [])
        lines += ["", f"Backtest reference waits for funding on {reference.get('funding_pending_bars', 0)} of "
                      f"{reference.get('bars', 0)} bars ({symbols or 'held coins'}, first on "
                      f"{_day(reference.get('first_funding_pending_ms'))}); it settles when that funding is loaded.",
                  KNOWN_PART_NOTE]
    elif reference.get("status") == "insufficient_bars":
        lines += ["", f"Backtest reference has {reference.get('bars', 0)} bar(s) before the trial started: "
                      "too few for statistics."]
    if reference.get("stale_marks"):
        lines += ["", f"In the backtest reference, "
                      f"{price_gap_text(reference.get('stale_mark_symbols') or [], int(reference['stale_marks']))}: "
                      "the mark was carried forward and the move booked when the price came back."]
    if reference.get("exit_price_missing_bars"):
        lines += ["", f"In the backtest reference, a held coin's exit price is unknown on "
                      f"{reference['exit_price_missing_bars']} bar(s)."]
    lines += ["", f"Paid so far: costs {fmt(forward.get('cost_pct'))}%, funding {fmt(forward.get('funding_pct'))}% "
             f"(negative funding is a cost).", "",
             "Paper only: no order was sent. A few weeks of forward results are noise; judge after at least "
             "90 settled days, and compare against the backtest's spread, not just its mean."]
    current = report.get("current_target") or {}
    if current.get("positions"):
        lines += ["", "Current paper target weights: " + ", ".join(
            f"{symbol.split('/')[0]} {weight:+.3f}" for symbol, weight in sorted(current["positions"].items()))]
    return "\n".join(lines) + "\n"
