"""Out-of-sample research on simple multi-coin portfolio rules.

The direction model found no edge, so this asks a different question with the
same honesty: do well-known, simple rules on a fixed basket of USD-M
perpetuals make money after fees, slippage and real funding?

Rules (each a family with a small parameter grid):

* ``tsmom``  time-series momentum: long a coin whose N-bar return is positive,
  short it when negative, equal gross weight.
* ``xsmom``  cross-sectional momentum: long the k best N-bar performers, short
  the k worst, market neutral.
* ``xsrev``  cross-sectional reversal: the opposite of ``xsmom``.
* ``carry``  funding carry: short the k coins with the highest mean funding over
  the last N bars, long the k lowest, market neutral.
* ``hold``   equal-weight long of the basket, the benchmark.

Timing: weights are set from data known at the close of bar t and earn the
return from t to t+1. Funding settled in (t, t+1] is charged to longs and paid
to shorts. Turnover pays ``fee_bps + slippage_bps`` per unit of weight traded.

Selection: each family's parameters are chosen by Sharpe on the in-sample
period only; the chosen rule is then run unchanged on the out-of-sample period,
which is the only number that counts. Research only: no orders, no keys.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from learning.evaluation.robustness import bootstrap_expectancy, max_drawdown_pct

# 2: parameter selection uses only rows whose outcome (next bar's close and
# funding) is known before the split; the boundary row is embargoed. Adds CAGR
# next to the arithmetic annualized mean.
# 4: a held contract with a sourced delisting settlement exits at that price
# (delisting-settlement-v1); an unknown exit is also scored in a separate
# adverse scenario, which never certifies.
# 6: R1a review. A bar is complete only once the settlement due after the last
# stored one is in (P1-1); research is measured inside a data-coverage window, so it
# concludes on the complete part (P1-2); a certain NO_GO is not hidden behind
# PENDING_DATA; missing bars are reported; rows out of time order are an error.
# 7: R1b-1. load_panel reads the contract's funding schedule (funding-schedule-v1),
# as labels and the paper ledger do: a disputed settlement or listed life is
# unknown, observed intervals and the listed life decide which settlements were due.
# 8: R1b-2. A bar's holdings, cost and result never read a later price; a held
# coin with no later close leaves its bars unknown.
# 9: R1b-3 (1/3), PR #140: the verdict covers the period asked for.
# 10: R1b-3 (2/3). A held coin with no price at the end of a bar inside the period
# (its mark carried forward) keeps GO out, like a pending funding bar; an early
# NO_GO still lists what waits; Markdown marks the known part and says why.
RULE_PORTFOLIO_VERSION = 10
PRICE_GAP_RULE = "held-price-gap-v1"
# Adverse scenario for an exit that is still unknown: a long settles at 0 and a
# short at twice its last price, so each loses its whole weight.
UNKNOWN_EXIT_ADVERSE_MOVE = 1.0
_YEAR_MS = 365 * 86_400_000
# Funding schedule read from the stored history: neighbours compared on each side
# of a step, and how far a settlement timestamp may sit from the exact time (the
# same two minutes funding_schedule.SAME_SETTLEMENT_MS allows).
_SCHEDULE_STEPS = 5
_SETTLEMENT_TOLERANCE_MS = 120_000
# Whole stored history of a contract's schedule (funding-schedule-v1 takes a range).
_SCHEDULE_UPPER_MS = 2 ** 62


@dataclass(frozen=True)
class Costs:
    fee_bps_per_side: float = 5.0
    slippage_bps_per_side: float = 2.0

    @property
    def per_unit_turnover(self) -> float:
        return (self.fee_bps_per_side + self.slippage_bps_per_side) / 10_000.0


def load_panel(store: Any, exchange: str, symbols: Sequence[str], timeframe: str
               ) -> Tuple[pd.DataFrame, pd.DataFrame]:
    """Close prices and summed funding per bar, indexed by bar open time (ms).

    Funding in row t is the sum of settlements in (open_t, open_{t+1}], that is,
    those paid while bar t is open; it is known at the close of bar t. Bars after
    a contract's last archived settlement, the bar holding it while the next one
    due in that bar is not stored, bars before its first one and across a gap in
    its settlement history are NaN, not zero.

    The contract's funding schedule (funding-schedule-v1, ``learning.funding_schedule``),
    which labels and the paper ledger already read, decides the rest (R1b-1): a
    bar holding a settlement that sources dispute (rate, interval, or one stored
    after delisting) is NaN, never the first stored value; a listed life that
    sources disagree on leaves the whole column NaN; a settlement whose observed
    interval does not lead back to the stored one before it marks the bars
    between them NaN; no settlement is due before listing or after delisting,
    so bars outside the listed life owe nothing, and the edge bars are complete
    when the first (last) stored settlement is the one due after listing (before
    delisting). ``close.attrs["funding_conflicts"]`` lists the disputed
    settlements per contract and ``close.attrs["funding_lifecycle_conflicts"]``
    the contracts whose listed life is disputed.

    Sourced delisting settlements (``learning.portfolio.contract_settlement``) are put in
    ``close.attrs["contract_settlements"]`` for ``simulate``; conflicting ones in
    ``close.attrs["contract_settlement_conflicts"]``. For a settled contract no
    funding is owed after the settlement, and none between its last archived
    settlement and the delisting when that is shorter than one funding interval.
    """
    from learning.sources import funding_schedule
    from learning.portfolio.contract_settlement import settlements_for
    from learning.storage.helpers import _canonical_contract_symbol

    closes: Dict[str, pd.Series] = {}
    schedules: Dict[str, Dict[str, Any]] = {}
    reasons: Dict[str, Dict[int, Dict[str, Any]]] = {}
    off_schedule: Dict[str, List[int]] = {}
    funding_rows: Dict[str, pd.Series] = {}
    with store._connect() as conn:
        for symbol in symbols:
            rows = conn.execute(
                "SELECT event_time_ms, close FROM bars WHERE exchange=? AND symbol=? AND timeframe=? "
                "ORDER BY event_time_ms", (exchange, symbol, timeframe)).fetchall()
            if not rows:
                continue
            closes[symbol] = pd.Series([float(r[1]) for r in rows], index=[int(r[0]) for r in rows])
            settled = conn.execute(
                "SELECT funding_time_ms, funding_rate FROM funding_rates WHERE exchange=? AND symbol=? "
                "ORDER BY funding_time_ms", (exchange, _canonical_contract_symbol(symbol))).fetchall()
            funding_rows[symbol] = pd.Series([float(r[1]) for r in settled],
                                             index=[int(r[0]) for r in settled], dtype=float)
        for symbol in closes:
            schedules[symbol] = funding_schedule.schedule_for(conn, exchange, [symbol], 0, _SCHEDULE_UPPER_MS)
            if schedules[symbol]["conflict_ms"]:
                reasons[symbol] = _conflict_reasons(conn, exchange, symbol)
        found = settlements_for(conn, exchange, list(closes))
    close = pd.DataFrame(closes).sort_index()
    funding = pd.DataFrame(index=close.index, columns=close.columns, dtype=float)
    edges = close.index.to_numpy(dtype=np.int64)
    # The last bar closes one timeframe after it opens (R1b-3). Leaving its close
    # open-ended made its funding unknown even when the settlement at its close was
    # stored, so the move into the last bar was never measured.
    from learning.storage.data_quality import timeframe_to_milliseconds
    last_close = int(edges[-1]) + int(timeframe_to_milliseconds(timeframe)) if len(edges) else 0
    opens, closes_at = edges, np.append(edges[1:], last_close).astype(np.int64)
    raw: Dict[str, np.ndarray] = {}
    trailing: Dict[str, np.ndarray] = {}
    for symbol, series in funding_rows.items():
        if series.empty:
            continue
        # Settlement at time s belongs to the bar whose open o satisfies o < s <= next open.
        stamps = series.index.to_numpy(dtype=np.int64)
        position = np.searchsorted(edges, stamps, side="left") - 1
        valid = (position >= 0) & (stamps <= last_close)
        summed = pd.Series(series.to_numpy()[valid]).groupby(position[valid]).sum()
        column = np.zeros(len(edges))
        column[summed.index.to_numpy()] = summed.to_numpy()
        raw[symbol] = column
        last = int(stamps[-1])
        if len(stamps) < 2:
            # One settlement shows no schedule: no bar can be shown complete.
            funding[symbol] = np.nan
            continue
        steps = np.diff(stamps).astype(float)
        sched = schedules.get(symbol) or {}
        spans = _observed_spans(stamps, sched.get("intervals") or {})
        # A bar is complete only when the settlement due after the last stored one
        # falls after the bar closes (R1a review, P1-1). BTC's November file ends at
        # 30/11 16:00, so the 30/11 bar, which also owns 01/12 00:00, is unknown until
        # that settlement is loaded. The step is the observed interval of the last
        # settlement when a source gave one (R1b-1), else the latest step (an
        # interval can change); a timestamp may sit a little off the exact second.
        if np.isnan(spans[-1]):
            step = min(float(steps[-1]), float(np.median(steps[-_SCHEDULE_STEPS:])))
        else:
            step = float(spans[-1])
        tail = (opens >= last) | (closes_at >= last + step - _SETTLEMENT_TOLERANCE_MS)
        # Before the first stored settlement and across a gap in the history,
        # funding is unknown, not zero. A gap is a step much longer than the steps
        # on both sides of it, so a schedule that moves from 4 h to 8 h is not one;
        # with observed intervals, also a step their schedule does not explain.
        first_step = float(spans[0]) if not np.isnan(spans[0]) else float(np.median(steps[:_SCHEDULE_STEPS]))
        head = opens < stamps[0] - 1.5 * first_step
        listed = sched.get("listed_at_ms")
        if listed is not None and stamps[0] - int(listed) <= first_step + _SETTLEMENT_TOLERANCE_MS:
            head[:] = False  # the first stored settlement is the first one due after listing
        unknown = head
        early, late = _off_observed(stamps, spans)
        if late.any():
            off_schedule[symbol] = [int(stamps[i]) for i in np.flatnonzero(late)]
        for i in np.flatnonzero(_gap_steps(steps) | early | late):
            unknown |= (closes_at > stamps[i]) & (opens < stamps[i + 1])
        trailing[symbol] = tail & ~unknown
        funding[symbol] = np.where(unknown | tail, np.nan, column)
        if listed is not None:
            funding.loc[closes_at <= int(listed), symbol] = 0.0  # nothing was payable before listing
        delisted = sched.get("delisted_at_ms")
        if delisted is not None:
            if int(delisted) - last < step - _SETTLEMENT_TOLERANCE_MS:
                # No settlement was due between the last stored one and the delisting.
                restore = trailing[symbol]
                funding.loc[restore, symbol] = column[restore]
            funding.loc[opens >= int(delisted), symbol] = 0.0  # nothing is owed after delisting
    known = {symbol: item for symbol, item in found.items() if item["status"] == "known"}
    for symbol, item in known.items():
        series = funding_rows.get(symbol)
        if series is None or len(series) < 2:
            continue  # no schedule to tell whether a settlement was due before delisting
        stamps = series.index.to_numpy(dtype=np.int64)
        interval = float(np.median(np.diff(stamps)))
        settled_at = int(item["settled_at_ms"])
        if settled_at - int(stamps[-1]) <= interval:
            # No settlement was due between the last archived one and the delisting,
            # so the bars after it are complete: they hold what was stored, or nothing.
            restore = trailing[symbol]
            funding.loc[restore, symbol] = raw[symbol][restore]
        funding.loc[opens >= settled_at, symbol] = 0.0  # nothing is owed after settlement
    # Disputed data goes last, so nothing above restores a value sources disagree on.
    conflicts: Dict[str, List[Dict[str, Any]]] = {}
    lifecycle_conflicts: List[str] = []
    for symbol in funding.columns:
        sched = schedules.get(symbol) or {}
        if sched.get("lifecycle_conflict"):
            funding[symbol] = np.nan
            lifecycle_conflicts.append(str(symbol))
        disputed = sorted(set(int(t) for t in sched.get("conflict_ms") or ()) | set(off_schedule.get(symbol, [])))
        for moment in disputed:
            # The bar that owns it, and its neighbour when it sits within the
            # timestamp tolerance of the edge (it cannot be ordered against it).
            funding.loc[(opens < moment + _SETTLEMENT_TOLERANCE_MS)
                        & (closes_at > moment - _SETTLEMENT_TOLERANCE_MS), symbol] = np.nan
        if disputed:
            known_reasons = reasons.get(symbol, {})
            # funding_rates keeps no source: the stored side of a dispute is named by
            # the sources that reported an interval for that settlement.
            observed = _observed_sources(store, exchange, symbol, disputed)
            entries = []
            for moment in disputed:
                entry = dict(known_reasons.get(moment) or {
                    "reason": _unexplained_reason(moment, sched, off_schedule.get(symbol, [])),
                    "sources": []})
                entry["sources"] = sorted(set(entry["sources"]) | set(observed.get(moment, [])))
                entries.append({"funding_time_ms": moment, "status": "conflicting", **entry})
            conflicts[str(symbol)] = entries
    close.attrs["funding_conflicts"] = conflicts
    close.attrs["funding_lifecycle_conflicts"] = lifecycle_conflicts
    close.attrs["contract_settlements"] = {
        symbol: {"settled_at_ms": int(item["settled_at_ms"]), "price": float(item["price"]),
                 "sources": [s["source"] for s in item["sources"]]} for symbol, item in known.items()}
    close.attrs["contract_settlement_conflicts"] = sorted(
        symbol for symbol, item in found.items() if item["status"] == "conflicting")
    return close, funding


def check_panel(close: pd.DataFrame, funding: pd.DataFrame) -> None:
    """Refuse a panel whose rows are out of time order, duplicated, or whose funding
    has a row with no price bar.

    Returns are taken from one row to the next, so rows out of order or repeated
    give wrong numbers with no sign (seen in review, older than R1a). A funding row
    with no bar would be dropped by the alignment, which books it as nothing.
    """
    for name, frame in (("close", close), ("funding", funding)):
        if not (frame.index.is_monotonic_increasing and frame.index.is_unique):
            raise ValueError(f"{name} rows must be in strict time order: sorted, no duplicate bar times")
    extra = funding.index.difference(close.index)
    if len(extra):
        raise ValueError(f"funding has {len(extra)} rows with no price bar (first at {int(extra[0])} ms); "
                         "they would be dropped, not charged")


def missing_bars(index: pd.Index, bar_ms: int) -> Dict[str, Any]:
    """Whole bars absent from the panel: a row is followed by one more than a bar later."""
    times = index.to_numpy(dtype=np.int64)
    steps = np.diff(times)
    gaps = np.flatnonzero(steps > 1.5 * bar_ms)
    count = int(sum(int(round(steps[i] / bar_ms)) - 1 for i in gaps))
    return {"missing_bars": count,
            "first_missing_bar_ms": int(times[gaps[0]] + bar_ms) if len(gaps) else None,
            "bar_ms": int(bar_ms)}


def evaluation_window(close: pd.DataFrame, funding: pd.DataFrame) -> Dict[str, Any]:
    """The part of the panel whose funding coverage lets a verdict be reached (data-coverage-v1).

    Decided from which data exist, never from weights or results, so every rule
    and parameter is measured on the same rows:

    * a coin whose prices start before its first known funding is tradable only
      from that funding on (as ``trend_research.tradable_panel`` does); a coin
      with no known funding at all is not tradable;
    * the window ends at the last bar whose funding is known for every coin still
      trading at the end of the panel. Funding archives are monthly and klines
      daily, so prices usually run past the funding.

    A hole inside the window is not cut: a held coin's unknown funding there stays
    pending and blocks GO.
    """
    funding = funding.reindex(index=close.index, columns=close.columns)
    has_price = close.notna().to_numpy()
    known = funding.notna().to_numpy()
    tradable_from: Dict[str, Optional[int]] = {}
    any_price = np.flatnonzero(has_price.any(axis=1))
    last_row = int(any_price[-1]) if len(any_price) else len(close) - 1
    end_row = last_row
    for j, symbol in enumerate(close.columns):
        prices, coverage = has_price[:, j], known[:, j]
        if not prices.any():
            continue
        if not coverage.any():
            tradable_from[str(symbol)] = None
            continue
        first_known = int(np.argmax(coverage))
        if first_known > int(np.argmax(prices)):
            tradable_from[str(symbol)] = int(close.index[first_known])
        last_price = int(np.flatnonzero(prices)[-1])
        last_known = int(np.flatnonzero(coverage)[-1])
        if last_price == last_row and last_known < last_row:
            end_row = min(end_row, last_known)
    end_ms = int(close.index[end_row]) if len(close) else None
    return {"rule": "data-coverage-v1", "tradable_from_ms": tradable_from, "end_ms": end_ms,
            "rows_after_end": int(len(close) - 1 - end_row) if len(close) else 0}


MEASUREMENT_SCOPE_RULE = "measurement-scope-v1"


def cut_to_end(close: pd.DataFrame, funding: pd.DataFrame, end_ms: Optional[int]
               ) -> Tuple[pd.DataFrame, pd.DataFrame, int]:
    """Rows up to the stated last bar ``end_ms`` (its open time), and how many were left out."""
    if end_ms is None:
        return close, funding, 0
    keep = close.index <= int(end_ms)
    cut_close = close.loc[keep].copy()
    cut_close.attrs = dict(close.attrs)
    return cut_close, funding.loc[funding.index <= int(end_ms)], int((~keep).sum())


def measurement_scope(close: pd.DataFrame, window: Mapping[str, Any], *, bar_ms: int,
                      requested_start_ms: Optional[int] = None, end_ms: Optional[int] = None,
                      end_stated: bool = False, rows_after_requested_end: int = 0) -> Dict[str, Any]:
    """What was asked, what was measured and what keeps a verdict from GO (R1b-3).

    The period runs from the first bar (or ``requested_start_ms``) to ``end_ms``,
    or to the panel's last row when no end is given. Every bar of that period on
    the ``bar_ms`` calendar must be in the panel with a price for some coin; one
    that is absent, or present with no price at all, is a missing bar. A verdict
    over fewer bars than asked is not the verdict on the period: a profitable run
    of 198 bars does not stand in for 199 when the 199th lost 40%.

    The window may end before the period only where a cutoff was stated
    (``end_stated``); a cut that ``evaluation_window`` made at the funding archive
    is named, with the end that would state it (``suggested_end_ms``), and blocks
    GO until it is stated. Blockers:

    * ``missing_bars``: a bar of the period is absent or has no price;
    * ``cutoff_not_stated``: the funding archive ends before the panel, no end stated;
    * ``requested_end_after_known_funding``: the stated end is after the last bar
      whose funding is known for the coins still trading.
    """
    times = close.index.to_numpy(dtype=np.int64)
    out: Dict[str, Any] = {"rule": MEASUREMENT_SCOPE_RULE, "bar_ms": int(bar_ms),
                           "requested_start_ms": None, "requested_end_ms": int(end_ms) if end_stated else None,
                           "end_stated": bool(end_stated), "expected_last_bar_ms": None,
                           "measured_from_ms": None, "measured_to_ms": window.get("end_ms"),
                           "excluded": {"after_requested_end": int(rows_after_requested_end),
                                        "funding_not_known_at_end": int(window.get("rows_after_end") or 0),
                                        "before_first_known_funding": dict(window.get("tradable_from_ms") or {})},
                           "missing_bars": 0, "first_missing_bar_ms": None, "last_missing_bar_ms": None,
                           "unsettled_funding_bars": {}, "suggested_end_ms": None, "blockers": []}
    if not len(times):
        return out
    start = int(requested_start_ms) if requested_start_ms is not None else int(times[0])
    start = max(start, int(times[0]))
    last = int(end_ms) if end_ms is not None else int(times[-1])
    if last >= start:
        last = start + (last - start) // int(bar_ms) * int(bar_ms)
    calendar = start + np.arange(max(0, (last - start) // int(bar_ms) + 1), dtype=np.int64) * int(bar_ms)
    priced = times[close.notna().any(axis=1).to_numpy()]
    # Bars that ``trend_research.tradable_panel`` blanked still had a price.
    blanked = np.asarray(close.attrs.get("priced_bar_ms") or [], dtype=np.int64)
    priced = np.union1d(priced, blanked[np.isin(blanked, times)])
    absent = calendar[~np.isin(calendar, priced)]
    out.update(requested_start_ms=start, expected_last_bar_ms=last,
               measured_from_ms=int(priced[0]) if len(priced) else None,
               missing_bars=int(len(absent)),
               first_missing_bar_ms=int(absent[0]) if len(absent) else None,
               last_missing_bar_ms=int(absent[-1]) if len(absent) else None)
    # Rows past the window that have prices: their funding is not known yet.
    # Rows past it with no price are missing bars, not a funding tail.
    window_end = window.get("end_ms")
    tail = int(np.sum((priced > int(window_end)) & (priced <= last))) if window_end is not None else 0
    out["excluded"]["funding_not_known_at_end"] = tail
    blockers: List[str] = []
    if len(absent):
        blockers.append("missing_bars")
    if tail:
        out["suggested_end_ms"] = window.get("end_ms")
        blockers.append("requested_end_after_known_funding" if end_stated else "cutoff_not_stated")
    out["blockers"] = blockers
    return out


def scoped_verdict(verdict: str, certain: Sequence[str], scope: Mapping[str, Any]) -> str:
    """A family's verdict once the period is checked: a blocker keeps it from GO.

    A failure no missing bar can change stays ``NO_GO``; otherwise the verdict
    waits for the period to be complete (``PENDING_DATA``).
    """
    if verdict in ("BENCHMARK",) or not scope.get("blockers"):
        return verdict
    return "NO_GO" if certain else "PENDING_DATA"


def within_window(close: pd.DataFrame, window: Mapping[str, Any]) -> pd.DataFrame:
    """Closes blanked before each coin's first known funding, attrs kept for ``simulate``."""
    out = close.copy()
    for symbol, start in window["tradable_from_ms"].items():
        column = out.columns[[str(c) == symbol for c in out.columns]][0]
        out.loc[out.index < (start if start is not None else np.iinfo(np.int64).max), column] = np.nan
    out.attrs = dict(close.attrs)
    return out


def window_rows(result: pd.DataFrame, close_index: pd.Index, window: Mapping[str, Any], *,
                from_ms: Optional[int] = None) -> pd.DataFrame:
    """Rows from ``from_ms`` on whose outcome (next bar) falls inside the window."""
    end = window.get("end_ms")
    mask = np.ones(len(result), dtype=bool) if end is None else \
        outcome_known_before(result.index, close_index, int(end) + 1)
    if from_ms is not None:
        mask &= result.index.to_numpy() >= int(from_ms)
    return result.loc[mask]


def _observed_spans(stamps: np.ndarray, intervals: Mapping[int, float]) -> np.ndarray:
    """Observed period length (ms) of each stored settlement, NaN where no source gave one.

    A source's timestamp may sit a little off the stored one, so the nearest
    observation within the settlement tolerance counts.
    """
    spans = np.full(len(stamps), np.nan)
    if not intervals:
        return spans
    times = np.array(sorted(int(t) for t in intervals), dtype=np.int64)
    hours = np.array([float(intervals[int(t)]) for t in times])
    after = np.searchsorted(times, stamps)
    for candidate in (np.clip(after - 1, 0, len(times) - 1), np.clip(after, 0, len(times) - 1)):
        near = (np.abs(times[candidate] - stamps) <= _SETTLEMENT_TOLERANCE_MS) & (hours[candidate] > 0)
        spans = np.where(np.isnan(spans) & near, hours[candidate] * 3_600_000.0, spans)
    return spans


def _off_observed(stamps: np.ndarray, spans: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Steps where a settlement's observed period does not lead back to the stored one before it.

    Returns two masks over the steps. ``early``: the period is shorter, so a
    settlement in between is missing (incomplete). ``late``: it is longer, so the
    earlier stored settlement is off the schedule the source reports, which
    funding-schedule-v1 calls a conflict. Either way the bars between the two are
    not known. Same rule as ``_store_datasets._observed_coverage``.
    """
    if len(stamps) < 2:
        return np.zeros(0, dtype=bool), np.zeros(0, dtype=bool)
    expected = stamps[1:] - spans[1:]
    seen = ~np.isnan(spans[1:])
    early = seen & (expected > stamps[:-1] + _SETTLEMENT_TOLERANCE_MS)
    late = seen & (expected < stamps[:-1] - _SETTLEMENT_TOLERANCE_MS)
    return early, late


def _unexplained_reason(moment: int, schedule: Mapping[str, Any], off_schedule: Sequence[int]) -> str:
    """Why a settlement with no stored conflict row is disputed, read from the schedule itself."""
    from learning.sources import funding_schedule

    listed, delisted = schedule.get("listed_at_ms"), schedule.get("delisted_at_ms")
    if (listed is not None and moment <= int(listed)) or (
            delisted is not None and moment > int(delisted) + funding_schedule.SAME_SETTLEMENT_MS):
        return "settled_outside_listed_life"
    if moment in off_schedule:
        return "settlement_off_observed_schedule"
    return "schedule_conflict"


def _observed_sources(store: Any, exchange: str, symbol: str, moments: Sequence[int]) -> Dict[int, List[str]]:
    """Sources that reported an interval for each of ``moments`` (the funding rows keep no source)."""
    from learning.sources import funding_schedule
    from learning.sources.funding_schedule import canonical

    names = sorted({canonical(symbol), str(symbol)})
    found: Dict[int, List[str]] = {}
    with store._connect() as conn:
        for moment in moments:
            rows = conn.execute(
                f"SELECT DISTINCT source FROM funding_interval_observations WHERE exchange=? "
                f"AND symbol IN ({','.join('?' for _ in names)}) AND ABS(funding_time_ms-?)<=? ORDER BY source",
                (exchange, *names, int(moment), funding_schedule.SAME_SETTLEMENT_MS)).fetchall()
            found[int(moment)] = [str(r[0]) for r in rows]
    return found


def _conflict_reasons(conn: Any, exchange: str, symbol: str) -> Dict[int, Dict[str, Any]]:
    """Why each disputed settlement of one contract is disputed, and which sources said so."""
    import json

    from learning.sources.funding_schedule import canonical

    names = sorted({canonical(symbol), str(symbol)})
    marks = ",".join("?" for _ in names)
    found: Dict[int, Dict[str, Any]] = {}
    for at, kind, detail in conn.execute(
            f"SELECT funding_time_ms, kind, detail_json FROM funding_conflicts "
            f"WHERE exchange=? AND symbol IN ({marks}) ORDER BY funding_time_ms, kind",
            (exchange, *names)).fetchall():
        data = json.loads(detail) if detail else {}
        entry = found.setdefault(int(at), {"reason": str(kind), "sources": []})
        if str(kind) not in entry["reason"].split(","):
            entry["reason"] += f",{kind}"
        for key in ("stored_source", "source"):
            if data.get(key) and data[key] not in entry["sources"]:
                entry["sources"].append(str(data[key]))
        for key in ("stored_rate", "incoming_rate", "stored_hours", "incoming_hours"):
            if key in data:
                entry[key] = data[key]
    return found


def _gap_steps(steps: np.ndarray) -> np.ndarray:
    """Steps between stored settlements that are gaps in the history.

    A step is a gap when it is more than 1.5 times the typical step both before
    and after it (the median of up to ``_SCHEDULE_STEPS`` neighbours on each side).
    A side needs two steps to judge; with one such side it decides alone, with
    none nothing does.
    """
    series = pd.Series(steps)
    before = series.rolling(_SCHEDULE_STEPS, min_periods=2).median().shift(1)
    after = series[::-1].rolling(_SCHEDULE_STEPS, min_periods=2).median().shift(1)[::-1]
    long_before = before.isna() | (series > 1.5 * before)
    long_after = after.isna() | (series > 1.5 * after)
    return (long_before & long_after & ~(before.isna() & after.isna())).to_numpy()


def _equal(mask: pd.DataFrame, sign: float) -> pd.DataFrame:
    count = mask.sum(axis=1).replace(0, np.nan)
    return mask.astype(float).div(count, axis=0).fillna(0.0) * sign


def _rank_long_short(score: pd.DataFrame, k: int, sign: float) -> pd.DataFrame:
    ready = score.notna().sum(axis=1) >= 2 * k
    ranks = score.rank(axis=1, method="first")
    count = score.notna().sum(axis=1)
    top = ranks.gt(count - k, axis=0) & ready.to_numpy()[:, None]
    bottom = ranks.le(k) & ready.to_numpy()[:, None]
    weights = top.astype(float) * (0.5 / k) - bottom.astype(float) * (0.5 / k)
    return weights * sign


def rule_weights(name: str, params: Mapping[str, int], close: pd.DataFrame,
                 funding: pd.DataFrame) -> pd.DataFrame:
    """Target weights decided at the close of each bar from data up to that close."""
    if name == "hold":
        return _equal(close.notna(), 1.0)
    if name == "tsmom":
        past = close / close.shift(int(params["lookback"])) - 1.0
        signs = np.sign(past)
        live = past.notna().sum(axis=1).replace(0, np.nan)
        return signs.div(live, axis=0).fillna(0.0)
    if name in ("xsmom", "xsrev"):
        past = close / close.shift(int(params["lookback"])) - 1.0
        return _rank_long_short(past, int(params["k"]), 1.0 if name == "xsmom" else -1.0)
    if name == "carry":
        # Funding row t settles during bar t, so it is known at the close of bar t.
        trailing = funding.rolling(int(params["lookback"]), min_periods=int(params["lookback"])).mean()
        return _rank_long_short(trailing, int(params["k"]), -1.0)
    raise ValueError(f"unknown rule {name!r}")


def apply_settlements(close: pd.DataFrame, settlements: Optional[Mapping[str, Mapping[str, Any]]]
                      ) -> Tuple[pd.DataFrame, pd.DataFrame, List[str]]:
    """Put each sourced settlement price on the bar during which the contract settled.

    Bars are indexed by open time; the settlement at ``s`` closes the bar with the
    last open before ``s``. That bar's close becomes the settlement price and later
    bars are empty: the archive keeps publishing flat, untraded klines for some
    settled contracts, and none of them is a price anyone could trade at. Returns
    the new closes, a mask of bars at and after settlement (no position may be held
    there) and the columns settled. ``close.attrs["bars_after_settlement"]`` counts
    the bars dropped per contract, so a relisting under the same name shows up.
    """
    close = close.copy()
    close.attrs = {key: value for key, value in close.attrs.items() if key != "bars_after_settlement"}
    closed = pd.DataFrame(False, index=close.index, columns=close.columns)
    applied: List[str] = []
    opens = close.index.to_numpy(dtype=np.int64)
    for symbol, item in (settlements or {}).items():
        if symbol not in close.columns:
            continue
        settled_at = int(item["settled_at_ms"])
        row = int(np.searchsorted(opens, settled_at, side="left")) - 1
        if row < 0:
            continue
        column = close.columns.get_loc(symbol)
        dropped = int(close[symbol].iloc[row + 1:].notna().sum())
        if dropped:
            close.attrs.setdefault("bars_after_settlement", {})[str(symbol)] = dropped
        close.iloc[row + 1:, column] = np.nan
        close.iloc[row, column] = float(item["price"])
        closed.iloc[row:, closed.columns.get_loc(symbol)] = True
        applied.append(str(symbol))
    return close, closed, applied


def with_settlements(close: pd.DataFrame) -> pd.DataFrame:
    """Closes with ``close.attrs["contract_settlements"]`` applied, for computing weights.

    Rules must not see the untraded bars after a settlement as prices, or a
    benchmark keeps a slot for a contract that no longer exists.
    """
    return apply_settlements(close, close.attrs.get("contract_settlements"))[0]


def simulate(weights: pd.DataFrame, close: pd.DataFrame, funding: pd.DataFrame,
             costs: Costs, *, settlements: Optional[Mapping[str, Mapping[str, Any]]] = None,
             unknown_exit_move: Optional[float] = None) -> pd.DataFrame:
    """Per-bar net return of holding ``weights`` (set at close t) over bar t+1.

    A missing close inside a coin's history is a gap, not cash: the position is
    kept at the weight it had before the gap (no trade at a price that does not
    exist), it is marked at the last real close, and the move across the gap is
    booked when the next real close arrives. ``stale_marks`` counts held coins
    whose end-of-bar mark was carried forward.

    Nothing booked for a bar reads a price after it (R1b-2). Holdings, turnover
    and cost come from prices up to the bar, so adding later prices never changes
    a value already known. A held coin with no later price yet cannot be marked:
    the bar's ``gross`` and ``net`` are unknown (NaN), ``net_known_part`` keeps
    what is known, and ``unpriced_held`` counts such coins. The position stays
    held (it cannot be sold without a price), so every following bar stays
    unknown until a price, or a sourced settlement, arrives.
    ``exit_price_missing`` marks the first of those bars for each coin: the exit
    whose price is missing.

    A contract with a sourced delisting settlement (``settlements``, or
    ``close.attrs["contract_settlements"]`` from ``load_panel``) exits at the
    settlement price on the bar it settled in; it cannot be held from that bar on,
    and closing it pays the usual cost per unit traded. ``unknown_exit_move`` is the
    adverse scenario for exits that stay unknown: held weight loses that fraction
    (longs fall, shorts rise) on the first unknown bar and is gone after it. Those
    rows keep ``exit_price_missing``.
    """
    check_panel(close, funding)
    if settlements is None:
        settlements = close.attrs.get("contract_settlements")
    close, closed, settled = apply_settlements(close, settlements)
    valued = close.ffill()           # the last real close, never a later one
    listed = valued.notna()
    gap = close.isna() & listed
    # Cannot trade where there is no price: hold the weight from before the gap.
    target = weights.reindex(index=close.index, columns=close.columns).astype(float)
    target = target.mask(gap).ffill().fillna(0.0)
    target = target.mask(closed, 0.0)  # a settled contract can no longer be held
    # A mark carried past the coin's last real close in the data says nothing
    # about the move: which marks those are is known only once a later price
    # exists, so they never carry a value (a later price turns them into an
    # ordinary gap whose move is booked when it arrives).
    unpriced_mark = gap & close.bfill().isna()
    asset_return = (valued.shift(-1) / valued - 1.0).mask(unpriced_mark.shift(-1, fill_value=False))
    if unknown_exit_move is not None:
        # Adverse scenario: the coin is sold on its first unknown bar at an adverse
        # price and is not held after it.
        target = target.mask(unpriced_mark, 0.0)
    exit_missing = (target != 0.0) & listed & asset_return.isna()
    if unknown_exit_move is not None:
        move = abs(float(unknown_exit_move))
        adverse = pd.DataFrame(np.where(target > 0.0, -move, move), index=target.index, columns=target.columns)
        asset_return = asset_return.mask(exit_missing, adverse)
    # Funding settled during the next bar is paid by longs, received by shorts.
    next_funding = funding.reindex(index=close.index, columns=close.columns).shift(-1)
    held = target.where(listed, 0.0)
    unknown_move = (held != 0.0) & asset_return.isna()
    first_unknown = unknown_move & ~unknown_move.shift(1, fill_value=False)
    gross_known = (held * asset_return.fillna(0.0)).sum(axis=1)
    gross = gross_known.where(~unknown_move.any(axis=1))
    # Funding is owed only on what is held over the bar. A coin not held owes
    # nothing, whatever its funding data says; a held coin whose funding is
    # unknown leaves that bar pending (R1a), never charged as zero.
    pending = (held != 0.0) & next_funding.isna()
    funding_known_part = -(held * next_funding.fillna(0.0)).sum(axis=1)
    pending_count = pending.sum(axis=1).astype(int)
    funding_pnl = funding_known_part.where(pending_count == 0)
    # Before rebalancing, last bar's weights have drifted with prices. A move that
    # is not known yet does not drift its weight.
    previous = held.shift(1)
    drifted = (previous * (1.0 + asset_return.shift(1).fillna(0.0))).div(1.0 + gross_known.shift(1), axis=0)
    turnover = (held - drifted.fillna(0.0)).abs().where(~gap, 0.0).sum(axis=1)
    cost = turnover * costs.per_unit_turnover
    frame = pd.DataFrame({"gross": gross, "funding": funding_pnl, "cost": cost,
                          "turnover": turnover})
    frame["net"] = frame["gross"] + frame["funding"] - frame["cost"]
    frame["funding_pending"] = pending_count
    frame["funding_pending_symbols"] = [",".join(str(c) for c in pending.columns[row]) for row in pending.to_numpy()]
    # What is known on a pending bar: price move, cost and the funding of the
    # other held coins. Never a substitute for ``net`` in a verdict.
    frame["funding_known_part"] = funding_known_part
    frame["net_known_part"] = gross_known + funding_known_part - frame["cost"]
    stale = (held != 0.0) & gap.shift(-1, fill_value=False)
    frame["stale_marks"] = stale.sum(axis=1).astype(int)
    frame["stale_mark_symbols"] = [",".join(str(c) for c in stale.columns[row]) for row in stale.to_numpy()]
    frame["exit_price_missing"] = first_unknown.any(axis=1)
    frame["unpriced_held"] = unknown_move.sum(axis=1).astype(int)
    frame["settled_exits"] = (closed & ~closed.shift(1, fill_value=False)
                              & drifted.fillna(0.0).ne(0.0)).sum(axis=1).astype(int)
    frame.attrs["settled_contracts"] = settled
    # Only rows with no next mark at all (the last bar, by design) are left out.
    # Missing funding no longer removes a row: before R1a one unknown cell in any
    # coin, held or not, dropped the whole bar and could drop a loss day. A row
    # whose held coin cannot be marked stays, flagged (R1b-2).
    has_next_bar = pd.Series(np.arange(len(frame)) < len(frame) - 1, index=frame.index)
    result = frame.loc[asset_return.notna().any(axis=1) | (unknown_move.any(axis=1) & has_next_bar)]
    result.attrs["settled_contracts"] = settled
    return result


def settlement_summary(frame: pd.DataFrame, adverse: Optional[pd.DataFrame], bars_per_year: float,
                       close: pd.DataFrame) -> Dict[str, Any]:
    """What the out-of-sample rows say about delisted contracts, for the report."""
    out: Dict[str, Any] = {
        "settlement_rule": "delisting-settlement-v1",
        "settled_exits": int(frame["settled_exits"].sum()) if len(frame) and "settled_exits" in frame else 0,
        "settlement_conflicts": list(close.attrs.get("contract_settlement_conflicts", [])),
    }
    if adverse is not None and len(frame) and bool(frame["exit_price_missing"].any()):
        stats = summarize(adverse["net_known_part"], bars_per_year)
        # Diagnostic only: an unknown exit never certifies, whatever this shows.
        out["unknown_exit_adverse"] = {"move": UNKNOWN_EXIT_ADVERSE_MOVE, **{
            k: stats.get(k) for k in ("bars", "sharpe", "total_return_pct", "max_drawdown_pct",
                                      "annualized_return_pct")}}
    return out


def outcome_known_before(result_index: pd.Index, close_index: pd.Index, cutoff_ms: int) -> np.ndarray:
    """Rows whose outcome is known before ``cutoff_ms``.

    ``simulate`` row t holds weights set at close t over the next bar, so its
    return needs the close (and funding) of the *next* row in ``close_index``.
    Gaps (missing bars) are respected: the outcome time is the next index that
    exists, not ``t + bar``. The row whose next close is at or after the cutoff
    straddles the boundary and belongs to neither side.
    """
    positions = close_index.get_indexer(result_index)
    following = np.full(len(close_index), np.iinfo(np.int64).max, dtype=np.int64)
    if len(close_index) > 1:
        following[:-1] = close_index.to_numpy(dtype=np.int64)[1:]
    return following[positions] < int(cutoff_ms)


def selection_slice(result: pd.DataFrame, close_index: pd.Index, *, split_ms: int,
                    start_ms: Optional[int] = None) -> pd.DataFrame:
    """In-sample rows for choosing parameters: start <= t and outcome known before split."""
    mask = outcome_known_before(result.index, close_index, split_ms)
    if start_ms is not None:
        mask &= result.index.to_numpy() >= int(start_ms)
    return result.loc[mask]


def summarize(returns: pd.Series, bars_per_year: float) -> Dict[str, Any]:
    values = returns.to_numpy(dtype=float)
    unknown = int(np.isnan(values).sum())
    if unknown:
        # A bar whose return is not known yet (funding pending) is not dropped and
        # not zero: there are no statistics until it is known.
        return {"bars": int(len(values)), "pending_bars": unknown, "status": "pending_data"}
    if len(values) < 2:
        return {"bars": int(len(values)), "status": "insufficient_bars"}
    std = float(values.std(ddof=1))
    mean = float(values.mean())
    sharpe = mean / std * math.sqrt(bars_per_year) if std > 0 else 0.0
    pct = values * 100.0
    boot = bootstrap_expectancy(pct, block_length=5)
    return {
        "bars": int(len(values)),
        "mean_pct_per_bar": mean * 100.0,
        # Arithmetic: mean per bar times bars per year. Not an account growth rate.
        "annualized_return_pct": mean * bars_per_year * 100.0,
        "arithmetic_annualized_return_pct": mean * bars_per_year * 100.0,
        "cagr_pct": _cagr_pct(values, bars_per_year),
        "years": float(len(values) / bars_per_year),
        "sharpe": sharpe,
        "total_return_pct": float((np.prod(1.0 + values) - 1.0) * 100.0),
        "max_drawdown_pct": max_drawdown_pct(pct),
        "bootstrap_mean_low_pct": boot.get("interval_low_pct"),
        "bootstrap_mean_high_pct": boot.get("interval_high_pct"),
        "share_mean_not_positive": boot.get("share_mean_not_positive"),
    }


def _cagr_pct(values: np.ndarray, bars_per_year: float) -> Optional[float]:
    growth = float(np.prod(1.0 + values))
    if len(values) == 0 or growth <= 0:
        return None if len(values) == 0 else -100.0
    return float((growth ** (bars_per_year / len(values)) - 1.0) * 100.0)


DEFAULT_GRID: Dict[str, List[Dict[str, int]]] = {
    "hold": [{}],
    "tsmom": [{"lookback": n} for n in (5, 10, 20, 40, 60)],
    "xsmom": [{"lookback": n, "k": k} for n in (5, 10, 20, 40) for k in (3, 5)],
    "xsrev": [{"lookback": n, "k": k} for n in (1, 3, 5) for k in (3, 5)],
    "carry": [{"lookback": n, "k": k} for n in (3, 9, 21) for k in (3, 5)],
}


@dataclass(frozen=True)
class GoCriteria:
    min_oos_bars: int = 120
    min_oos_sharpe: float = 0.5


def funding_coverage(frame: pd.DataFrame) -> Dict[str, Any]:
    """Bars whose funding is pending for a held coin, shown before any statistic."""
    if not len(frame) or "funding_pending" not in frame:
        return {"funding_pending_bars": 0, "first_funding_pending_ms": None, "last_funding_pending_ms": None,
                "funding_pending_symbols": []}
    rows = frame.loc[frame["funding_pending"] > 0]
    symbols = sorted({s for text in rows["funding_pending_symbols"] for s in text.split(",") if s})
    return {"funding_pending_bars": int(len(rows)),
            "first_funding_pending_ms": int(rows.index.min()) if len(rows) else None,
            "last_funding_pending_ms": int(rows.index.max()) if len(rows) else None,
            "funding_pending_symbols": symbols}


def price_gap_summary(frame: pd.DataFrame) -> Dict[str, Any]:
    """Held coins whose end-of-bar mark was carried forward (no price that bar)."""
    if not len(frame) or "stale_marks" not in frame:
        return {"stale_marks": 0, "stale_mark_bars": 0, "stale_mark_symbols": [], "first_stale_mark_ms": None}
    rows = frame.loc[frame["stale_marks"] > 0]
    symbols = set()
    if "stale_mark_symbols" in rows:
        symbols = {s for text in rows["stale_mark_symbols"] for s in str(text).split(",") if s}
    return {"stale_marks": int(rows["stale_marks"].sum()), "stale_mark_bars": int(len(rows)),
            "stale_mark_symbols": sorted(symbols),
            "first_stale_mark_ms": int(rows.index.min()) if len(rows) else None}


def price_gap_text(symbols: Sequence[str], count: int) -> str:
    names = ", ".join(str(s).split("/")[0] for s in symbols) or "a held coin"
    noun = "bar" if count == 1 else "bars"
    verb = "has" if len(symbols) <= 1 else "have"
    return f"{names} {verb} no price for {count} {noun}" + ("" if len(symbols) <= 1 else " in total")


_CERTAIN_TEXT = {"oos_bars": "too few out-of-sample bars",
                 "exit_price_missing": "a held coin's exit price is unknown",
                 "oos_exit_prices_known": "a held coin's exit price is unknown"}


def verdict_note(family: Mapping[str, Any]) -> str:
    """Why a family is NO_GO early or waits, in a few words, for both Markdown reports."""
    oos = family.get("out_of_sample") or {}
    parts = [_CERTAIN_TEXT.get(c, c) for c in family.get("certain_failures") or []]
    reasons = family.get("pending_reasons") or []
    waiting = int(oos.get("funding_pending_bars") or 0)
    if waiting:
        parts.append(f"{waiting} bar waits for funding" if waiting == 1 else f"{waiting} bars wait for funding")
    if "funding_pending_in_sample" in reasons:
        parts.append("in-sample funding pending, no parameters picked")
    if "exit_price_missing_in_sample" in reasons:
        parts.append("an in-sample exit price is unknown, no parameters picked")
    if oos.get("stale_marks"):
        parts.append(price_gap_text(oos.get("stale_mark_symbols") or [], int(oos["stale_marks"])))
    return "; ".join(parts)


def known_part_stats(frame: pd.DataFrame, bars_per_year: float) -> Dict[str, Any]:
    """Statistics of the known part of each bar, labelled as such when funding is pending.

    With nothing pending this is the ordinary net series. With a pending bar it
    still shows the price moves and costs that are known, but it cannot pass a
    gate: the caller marks the result ``PENDING_DATA``.
    """
    coverage = funding_coverage(frame)
    stats = summarize(frame["net_known_part"] if len(frame) else pd.Series(dtype=float), bars_per_year)
    stats.update(coverage)
    stats["net_basis"] = "known_part" if coverage["funding_pending_bars"] else "net"
    return stats


def evaluate_rules(close: pd.DataFrame, funding: pd.DataFrame, *, split_ms: int, bar_ms: int,
                   costs: Costs = Costs(), grid: Optional[Mapping[str, Sequence[Mapping[str, int]]]] = None,
                   criteria: GoCriteria = GoCriteria(), end_ms: Optional[int] = None,
                   end_stated: Optional[bool] = None) -> Dict[str, Any]:
    """Pick each family's parameters in-sample (< split_ms), report them out of sample.

    Everything is measured inside ``evaluation_window``: the part of the panel
    whose funding is known, decided from the data alone (R1a review, P1-2). A
    held coin's unknown funding inside it keeps its bar, with the known price move
    and cost, and marks it pending. A family with a pending bar in sample cannot
    pick parameters (they would come from a cut sample), and one with a pending
    bar out of sample cannot pass; both read ``PENDING_DATA``, which is never
    ``GO``, unless a check that no funding value can change has already failed:
    then the family is ``NO_GO`` and still shows what is pending (P2).

    ``end_ms`` is the last bar of the period (its open time); ``end_stated``
    (default: an end was given) says it was chosen, so a window that stops there
    is a stated cutoff. ``measurement_scope`` checks the whole period; any of its
    blockers keeps every family from GO (R1b-3).
    """
    stated = end_ms is not None if end_stated is None else bool(end_stated)
    close, funding, after_end = cut_to_end(close, funding, end_ms)
    check_panel(close, funding)
    grid = grid or DEFAULT_GRID
    bars_per_year = _YEAR_MS / bar_ms
    close = with_settlements(close)
    window = evaluation_window(close, funding)
    scope = measurement_scope(close, window, bar_ms=bar_ms, end_ms=end_ms, end_stated=stated,
                              rows_after_requested_end=after_end)
    close = within_window(close, window)
    selection_end = min(int(split_ms), int(window["end_ms"]) + 1) if window["end_ms"] is not None else split_ms
    families: Dict[str, Any] = {}
    for name, options in grid.items():
        scored = []
        for params in options:
            result = simulate(rule_weights(name, params, close, funding), close, funding, costs)
            ins_frame = selection_slice(result, close.index, split_ms=selection_end)
            ins = known_part_stats(ins_frame, bars_per_year)
            ins["exit_price_missing_bars"] = int(ins_frame["exit_price_missing"].sum()) if len(ins_frame) else 0
            ins["unpriced_held_bars"] = int((ins_frame["unpriced_held"] > 0).sum()) if len(ins_frame) else 0
            oos_frame = window_rows(result, close.index, window, from_ms=split_ms)
            scored.append((ins.get("sharpe", -np.inf), dict(params), ins, oos_frame))
        best = max(scored, key=lambda item: item[0])
        _, params, ins, oos_frame = best
        pending_funding = [p for _, p, i, _ in scored if i["funding_pending_bars"]]
        # A position held in sample whose exit has no price yet: its in-sample
        # result is not known, so neither is the choice made on it (R1b-2).
        unpriced_exit = [p for _, p, i, _ in scored if i["unpriced_held_bars"]]
        blocked = [p for _, p, _, _ in scored if p in pending_funding or p in unpriced_exit]
        oos = known_part_stats(oos_frame, bars_per_year)
        oos["gross_mean_pct_per_bar"] = float(oos_frame["gross"].mean() * 100.0) if len(oos_frame) else None
        oos["funding_mean_pct_per_bar"] = float(oos_frame["funding_known_part"].mean() * 100.0) \
            if len(oos_frame) else None
        oos["funding_basis"] = oos["net_basis"]  # funding of held coins that is known
        oos["cost_mean_pct_per_bar"] = float(oos_frame["cost"].mean() * 100.0) if len(oos_frame) else None
        oos.update(price_gap_summary(oos_frame))
        oos["exit_price_missing_bars"] = int(oos_frame["exit_price_missing"].sum()) if len(oos_frame) else 0
        # Bars held through an exit with no price: their result is unknown (R1b-2).
        oos["unpriced_held_bars"] = int((oos_frame["unpriced_held"] > 0).sum()) if len(oos_frame) else 0
        adverse = None
        if oos["exit_price_missing_bars"]:
            adverse_frame = simulate(rule_weights(name, params, close, funding), close, funding, costs,
                                     unknown_exit_move=UNKNOWN_EXIT_ADVERSE_MOVE)
            adverse = window_rows(adverse_frame, close.index, window, from_ms=split_ms)
        oos.update(settlement_summary(oos_frame, adverse, bars_per_year, close))
        # What keeps GO out until data arrives: a held coin's funding (out of
        # sample, or in sample where it blocks the choice), an in-sample exit with
        # no price (R1b-2, it blocks the choice too), or a held coin's price
        # at the end of a bar inside the period (R1b-3, P2-2).
        pending_reasons = []
        if oos["funding_pending_bars"]:
            pending_reasons.append("funding_pending_out_of_sample")
        if pending_funding:
            pending_reasons.append("funding_pending_in_sample")
        if unpriced_exit:
            pending_reasons.append("exit_price_missing_in_sample")
        if oos["stale_marks"]:
            pending_reasons.append("held_price_missing")
        pending = bool(pending_reasons)
        selection_blocked = bool(blocked) and name != "hold"
        # Checks no funding value can change. The out-of-sample row count is the
        # same for every parameter; an unknown exit belongs to the chosen one, so
        # it is certain only when the choice itself is not blocked.
        certain = []
        if oos.get("bars", 0) < criteria.min_oos_bars:
            certain.append("oos_bars")
        if oos["exit_price_missing_bars"] and not selection_blocked:
            certain.append("exit_price_missing")
        passed = (not pending
                  and oos["exit_price_missing_bars"] == 0
                  and oos["unpriced_held_bars"] == 0
                  and oos.get("bars", 0) >= criteria.min_oos_bars
                  and (oos.get("sharpe") or 0.0) >= criteria.min_oos_sharpe
                  and (oos.get("bootstrap_mean_low_pct") or -1.0) > 0.0)
        if name == "hold":
            verdict = "BENCHMARK"
        elif certain:
            verdict = "NO_GO"
        elif pending:
            verdict = "PENDING_DATA"
        else:
            verdict = "GO" if passed else "NO_GO"
        verdict = scoped_verdict(verdict, certain, scope)
        if name != "hold" and oos["funding_pending_bars"]:
            scope["unsettled_funding_bars"][name] = int(oos["funding_pending_bars"])
        families[name] = {"chosen_params": None if selection_blocked else params, "grid_size": len(options),
                          "in_sample": ins, "out_of_sample": oos,
                          "selection_blocked": selection_blocked,
                          "params_with_pending_in_sample": pending_funding,
                          "params_with_unpriced_exit_in_sample": unpriced_exit,
                          "best_on_known_part": params,
                          "certain_failures": certain,
                          "pending_reasons": pending_reasons,
                          "all_out_of_sample_sharpes": [
                              {"params": p, **{k: v for k, v in known_part_stats(f, bars_per_year).items()
                                               if k in ("sharpe", "net_basis", "funding_pending_bars")}}
                              for _, p, _, f in scored],
                          "verdict": verdict}
    verdicts = [f["verdict"] for f in families.values()]
    verdict = "GO" if "GO" in verdicts else ("PENDING_DATA" if "PENDING_DATA" in verdicts else "NO_GO")
    return {"version": RULE_PORTFOLIO_VERSION, "verdict": verdict, "split_ms": int(split_ms),
            "selection": "outcome_known_before_split",
            "funding_rule": "held_coins_only_pending_not_zero",
            "price_gap_rule": PRICE_GAP_RULE,
            "evaluation_window": window,
            "measurement": scope,
            "data_quality": missing_bars(close.index, bar_ms),
            **funding_schedule_report(close),
            "contract_settlements": dict(close.attrs.get("contract_settlements", {})),
            "bars_after_settlement": dict(close.attrs.get("bars_after_settlement", {})),
            "symbols": list(close.columns), "costs": {"fee_bps_per_side": costs.fee_bps_per_side,
                                                      "slippage_bps_per_side": costs.slippage_bps_per_side},
            "criteria": {"min_oos_bars": criteria.min_oos_bars, "min_oos_sharpe": criteria.min_oos_sharpe,
                         "bootstrap_mean_low_above_zero": True, "funding_known_for_held_coins": True},
            "families": families}


def funding_schedule_report(close: pd.DataFrame) -> Dict[str, Any]:
    """Disputed funding that ``load_panel`` left unknown, for both reports (R1b-1)."""
    return {"funding_schedule": "funding-schedule-v1",
            "funding_conflicts": {k: [dict(item) for item in v]
                                  for k, v in close.attrs.get("funding_conflicts", {}).items()},
            "funding_lifecycle_conflicts": list(close.attrs.get("funding_lifecycle_conflicts", []))}


KNOWN_PART_NOTE = ("* known part only: price moves, costs and the funding that is known. Bars waiting for "
                   "funding count with their known part; the number changes when that funding is loaded.")
PENDING_TEXT = ("PENDING_DATA means some data a held coin needs is missing inside the period: its funding for a "
                "bar, or its price at the end of a bar (the mark is carried forward and the move booked when the "
                "price is back). The statistics show the known part and no GO is possible until the data is in, "
                "unless a check no missing value can change has already failed (NO_GO, which still lists what "
                "waits). No funding cap is assumed for a pending bar.")


def _day(ms: Optional[int]) -> str:
    if ms is None:
        return "n/a"
    return pd.Timestamp(int(ms), unit="ms", tz="UTC").strftime("%Y-%m-%d %H:%M")


_BLOCKER_TEXT = {
    "missing_bars": "bars of the period are missing or have no price",
    "cutoff_not_stated": "the funding archive ends before the prices and no end was stated",
    "requested_end_after_known_funding": "the stated end is after the last bar with known funding",
}


def scope_lines(report: Mapping[str, Any]) -> List[str]:
    """The requested and measured period, what was left out and what blocks GO."""
    scope = report.get("measurement") or {}
    if not scope:
        return []
    asked = _day(scope.get("requested_end_ms")) if scope.get("end_stated") else \
        f"not stated (last expected bar {_day(scope.get('expected_last_bar_ms'))})"
    lines = [f"Requested period: from {_day(scope.get('requested_start_ms'))}, end {asked}. "
             f"Measured: {_day(scope.get('measured_from_ms'))} to {_day(scope.get('measured_to_ms'))}."]
    excluded = scope.get("excluded") or {}
    if excluded.get("after_requested_end"):
        lines.append(f"Left out: {excluded['after_requested_end']} bars after the stated end.")
    if scope.get("missing_bars"):
        lines.append(f"Missing bars: {scope['missing_bars']} ({_day(scope.get('first_missing_bar_ms'))} to "
                     f"{_day(scope.get('last_missing_bar_ms'))}).")
    unsettled = scope.get("unsettled_funding_bars") or {}
    if unsettled:
        lines.append("Bars whose funding is not settled for a held coin: "
                     + ", ".join(f"{k} {v}" for k, v in sorted(unsettled.items())) + ".")
    blockers = scope.get("blockers") or []
    if blockers:
        text = "; ".join(_BLOCKER_TEXT.get(b, b) for b in blockers)
        line = f"No family can be GO for this period: {text}."
        if scope.get("suggested_end_ms") is not None:
            line += f" To measure up to the known funding, state --end {_day(scope['suggested_end_ms'])[:10]}."
        lines.append(line)
    return lines


def coverage_lines(report: Mapping[str, Any]) -> List[str]:
    """Plain lines on the evaluation window and missing bars, for both reports."""
    lines: List[str] = scope_lines(report)
    window = report.get("evaluation_window") or {}
    if window.get("rows_after_end"):
        lines.append(f"Measured up to the bar opening at {window['end_ms']} ms: the last "
                     f"{window['rows_after_end']} bars have no known funding for a coin still trading and are "
                     "left out until it is loaded.")
    late = window.get("tradable_from_ms") or {}
    if late:
        parts = ", ".join(f"{k} from {v} ms" if v is not None else f"{k} never (no known funding)"
                          for k, v in sorted(late.items()))
        lines.append(f"Coins tradable only once their funding is known: {parts}.")
    disputed = report.get("funding_conflicts") or {}
    if disputed:
        parts = ", ".join(f"{k} ({len(v)})" for k, v in sorted(disputed.items()))
        lines.append(f"Funding settlements that sources disagree on are unknown, not the first stored value: "
                     f"{parts}. A held coin's bar there is pending until the dispute is settled.")
    life = report.get("funding_lifecycle_conflicts") or []
    if life:
        lines.append(f"Sources disagree on the listed life of {', '.join(sorted(life))}: "
                     "their funding is unknown throughout.")
    quality = report.get("data_quality") or {}
    if quality.get("missing_bars"):
        lines.append(f"{quality['missing_bars']} whole bars are missing from the prices (first at "
                     f"{quality['first_missing_bar_ms']} ms); the move across each is booked on the bar before.")
    return lines


def render_markdown(report: Mapping[str, Any]) -> str:
    lines = [f"# Rule portfolio research: {report['verdict']}", "",
             "Each rule's parameters were picked on in-sample rows whose outcome was known before the split; "
             "numbers below are out of sample, per bar, after fees, slippage and real funding. "
             "Ann. return is the arithmetic mean per bar times bars per year, not account growth (see CAGR).", "",
             "| Rule | Params | OOS Sharpe | OOS ann. return % | OOS max DD % | Mean CI low % | Verdict |",
             "|---|---|---|---|---|---|---|"]
    marked = False
    for name, family in report["families"].items():
        oos = family["out_of_sample"]
        star = "*" if oos.get("net_basis") == "known_part" else ""
        marked = marked or bool(star)

        def fmt(value, digits=2):
            return "n/a" if value is None else f"{value:.{digits}f}{star}"
        note = verdict_note(family)
        lines.append(f"| {name} | {family['chosen_params'] or '-'} | {fmt(oos.get('sharpe'))} | "
                     f"{fmt(oos.get('annualized_return_pct'), 1)} | {fmt(oos.get('max_drawdown_pct'), 1)} | "
                     f"{fmt(oos.get('bootstrap_mean_low_pct'), 3)} | "
                     f"{family['verdict']}{f' ({note})' if note else ''} |")
    if marked:
        lines += ["", KNOWN_PART_NOTE]
    lines += ["", "GO needs at least "
              f"{report['criteria']['min_oos_bars']} out-of-sample bars, Sharpe >= "
              f"{report['criteria']['min_oos_sharpe']} and a bootstrap lower bound on the mean above zero. "
              "A GO earns a forward paper trial, not real money.",
              PENDING_TEXT]
    lines += coverage_lines(report)
    return "\n".join(lines) + "\n"
