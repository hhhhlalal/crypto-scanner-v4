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
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from learning.robustness import bootstrap_expectancy, max_drawdown_pct

# 2: parameter selection uses only rows whose outcome (next bar's close and
# funding) is known before the split; the boundary row is embargoed. Adds CAGR
# next to the arithmetic annualized mean.
# 4: a held contract with a sourced delisting settlement exits at that price
# (delisting-settlement-v1); an unknown exit is also scored in a separate
# adverse scenario, which never certifies.
RULE_PORTFOLIO_VERSION = 5
# Adverse scenario for an exit that is still unknown: a long settles at 0 and a
# short at twice its last price, so each loses its whole weight.
UNKNOWN_EXIT_ADVERSE_MOVE = 1.0
_YEAR_MS = 365 * 86_400_000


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
    a contract's last archived settlement, before its first one, and across a gap
    in its settlement history are NaN, not zero.

    Sourced delisting settlements (``learning.contract_settlement``) are put in
    ``close.attrs["contract_settlements"]`` for ``simulate``; conflicting ones in
    ``close.attrs["contract_settlement_conflicts"]``. For a settled contract no
    funding is owed after the settlement, and none between its last archived
    settlement and the delisting when that is shorter than one funding interval.
    """
    from learning.contract_settlement import settlements_for
    from learning._store_helpers import _canonical_contract_symbol

    closes: Dict[str, pd.Series] = {}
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
        found = settlements_for(conn, exchange, list(closes))
    close = pd.DataFrame(closes).sort_index()
    funding = pd.DataFrame(index=close.index, columns=close.columns, dtype=float)
    edges = close.index.to_numpy(dtype=np.int64)
    for symbol, series in funding_rows.items():
        if series.empty:
            continue
        # Settlement at time s belongs to the bar whose open o satisfies o < s <= next open.
        position = np.searchsorted(edges, series.index.to_numpy(dtype=np.int64), side="left") - 1
        valid = position >= 0
        summed = pd.Series(series.to_numpy()[valid]).groupby(position[valid]).sum()
        column = np.zeros(len(edges))
        column[summed.index.to_numpy()] = summed.to_numpy()
        funding[symbol] = column
        last = int(series.index.max())
        funding.loc[funding.index >= last, symbol] = np.nan  # not archived yet
        # A gap in the settlement history is unknown funding, not zero funding. The
        # schedule is read from the history itself (its typical spacing).
        stamps = series.index.to_numpy(dtype=np.int64)
        if len(stamps) >= 2:
            interval = float(np.median(np.diff(stamps)))
            opens, closes_at = edges, np.append(edges[1:], np.iinfo(np.int64).max)
            unknown = opens < stamps[0] - 1.5 * interval  # before the first stored settlement
            for left, right in zip(stamps[:-1], stamps[1:]):
                if right - left > 1.5 * interval:
                    unknown |= (closes_at > left) & (opens < right)
            funding.loc[unknown, symbol] = np.nan
    known = {symbol: item for symbol, item in found.items() if item["status"] == "known"}
    for symbol, item in known.items():
        series = funding_rows.get(symbol)
        if series is None or len(series) < 2:
            continue  # no schedule to tell whether a settlement was due before delisting
        stamps = series.index.to_numpy(dtype=np.int64)
        interval = float(np.median(np.diff(stamps)))
        settled_at = int(item["settled_at_ms"])
        opens = close.index.to_numpy(dtype=np.int64)
        if settled_at - int(stamps[-1]) <= interval:
            # No settlement was due between the last archived one and the delisting.
            after_last = (opens >= int(stamps[-1])) & funding[symbol].isna().to_numpy()
            funding.loc[after_last, symbol] = 0.0
        funding.loc[opens >= settled_at, symbol] = 0.0  # nothing is owed after settlement
    close.attrs["contract_settlements"] = {
        symbol: {"settled_at_ms": int(item["settled_at_ms"]), "price": float(item["price"]),
                 "sources": [s["source"] for s in item["sources"]]} for symbol, item in known.items()}
    close.attrs["contract_settlement_conflicts"] = sorted(
        symbol for symbol, item in found.items() if item["status"] == "conflicting")
    return close, funding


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
    whose end-of-bar mark was carried forward. A held coin with no later price at
    all sets ``exit_price_missing``: its exit is unknown, so the row cannot be
    certified.

    A contract with a sourced delisting settlement (``settlements``, or
    ``close.attrs["contract_settlements"]`` from ``load_panel``) exits at the
    settlement price on the bar it settled in; it cannot be held from that bar on,
    and closing it pays the usual cost per unit traded. ``unknown_exit_move`` is the
    adverse scenario for exits that stay unknown: held weight loses that fraction
    (longs fall, shorts rise). Those rows keep ``exit_price_missing``.
    """
    if settlements is None:
        settlements = close.attrs.get("contract_settlements")
    close, closed, settled = apply_settlements(close, settlements)
    later = close.bfill().notna()
    valued = close.ffill().where(later)
    gap = close.isna() & valued.notna()
    # Cannot trade where there is no price: hold the weight from before the gap.
    target = weights.reindex(index=close.index, columns=close.columns).astype(float)
    target = target.mask(gap).ffill().fillna(0.0)
    target = target.mask(closed, 0.0)  # a settled contract can no longer be held
    asset_return = valued.shift(-1) / valued - 1.0
    exit_missing = (target != 0.0) & valued.notna() & asset_return.isna()
    if unknown_exit_move is not None:
        move = abs(float(unknown_exit_move))
        adverse = pd.DataFrame(np.where(target > 0.0, -move, move), index=target.index, columns=target.columns)
        asset_return = asset_return.mask(exit_missing, adverse)
    # Funding settled during the next bar is paid by longs, received by shorts.
    next_funding = funding.reindex(index=close.index, columns=close.columns).shift(-1)
    held = target.where(asset_return.notna(), 0.0)
    gross = (held * asset_return.fillna(0.0)).sum(axis=1)
    # Funding is owed only on what is held over the bar. A coin not held owes
    # nothing, whatever its funding data says; a held coin whose funding is
    # unknown leaves that bar pending (R1a), never charged as zero.
    pending = (held != 0.0) & next_funding.isna()
    funding_known_part = -(held * next_funding.fillna(0.0)).sum(axis=1)
    pending_count = pending.sum(axis=1).astype(int)
    funding_pnl = funding_known_part.where(pending_count == 0)
    # Before rebalancing, last bar's weights have drifted with prices.
    previous = held.shift(1)
    drifted = (previous * (1.0 + asset_return.shift(1).fillna(0.0))).div(1.0 + gross.shift(1), axis=0)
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
    frame["net_known_part"] = frame["gross"] + funding_known_part - frame["cost"]
    frame["stale_marks"] = ((held != 0.0) & gap.shift(-1, fill_value=False)).sum(axis=1).astype(int)
    frame["exit_price_missing"] = exit_missing.any(axis=1)
    frame["settled_exits"] = (closed & ~closed.shift(1, fill_value=False)
                              & drifted.fillna(0.0).ne(0.0)).sum(axis=1).astype(int)
    frame.attrs["settled_contracts"] = settled
    # Only rows with no next return at all (the last bar, by design) are left out.
    # Missing funding no longer removes a row: before R1a one unknown cell in any
    # coin, held or not, dropped the whole bar and could drop a loss day.
    result = frame.loc[asset_return.notna().any(axis=1)]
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
                   criteria: GoCriteria = GoCriteria()) -> Dict[str, Any]:
    """Pick each family's parameters in-sample (< split_ms), report them out of sample.

    A held coin's unknown funding keeps its bar, with the known price move and
    cost, and marks it pending. A family with a pending bar in sample cannot pick
    parameters (they would come from a cut sample), and one with a pending bar out
    of sample cannot pass; both read ``PENDING_DATA``, which is never ``GO``.
    """
    grid = grid or DEFAULT_GRID
    bars_per_year = _YEAR_MS / bar_ms
    close = with_settlements(close)
    families: Dict[str, Any] = {}
    for name, options in grid.items():
        scored = []
        for params in options:
            result = simulate(rule_weights(name, params, close, funding), close, funding, costs)
            ins = known_part_stats(selection_slice(result, close.index, split_ms=split_ms), bars_per_year)
            oos_frame = result.loc[result.index >= split_ms]
            scored.append((ins.get("sharpe", -np.inf), dict(params), ins, oos_frame))
        best = max(scored, key=lambda item: item[0])
        _, params, ins, oos_frame = best
        blocked = [p for _, p, i, _ in scored if i["funding_pending_bars"]]
        oos = known_part_stats(oos_frame, bars_per_year)
        oos["gross_mean_pct_per_bar"] = float(oos_frame["gross"].mean() * 100.0) if len(oos_frame) else None
        oos["funding_mean_pct_per_bar"] = float(oos_frame["funding_known_part"].mean() * 100.0) \
            if len(oos_frame) else None
        oos["cost_mean_pct_per_bar"] = float(oos_frame["cost"].mean() * 100.0) if len(oos_frame) else None
        oos["stale_marks"] = int(oos_frame["stale_marks"].sum()) if len(oos_frame) else 0
        oos["exit_price_missing_bars"] = int(oos_frame["exit_price_missing"].sum()) if len(oos_frame) else 0
        adverse = None
        if oos["exit_price_missing_bars"]:
            adverse_frame = simulate(rule_weights(name, params, close, funding), close, funding, costs,
                                     unknown_exit_move=UNKNOWN_EXIT_ADVERSE_MOVE)
            adverse = adverse_frame.loc[adverse_frame.index >= split_ms]
        oos.update(settlement_summary(oos_frame, adverse, bars_per_year, close))
        pending = bool(oos["funding_pending_bars"]) or bool(blocked)
        passed = (not pending
                  and oos["exit_price_missing_bars"] == 0
                  and oos.get("bars", 0) >= criteria.min_oos_bars
                  and (oos.get("sharpe") or 0.0) >= criteria.min_oos_sharpe
                  and (oos.get("bootstrap_mean_low_pct") or -1.0) > 0.0)
        if name == "hold":
            verdict = "BENCHMARK"
        elif pending:
            verdict = "PENDING_DATA"
        else:
            verdict = "GO" if passed else "NO_GO"
        selection_blocked = bool(blocked) and name != "hold"
        families[name] = {"chosen_params": None if selection_blocked else params, "grid_size": len(options),
                          "in_sample": ins, "out_of_sample": oos,
                          "selection_blocked": selection_blocked,
                          "params_with_pending_in_sample": blocked,
                          "best_on_known_part": params,
                          "all_out_of_sample_sharpes": [
                              {"params": p, "sharpe": known_part_stats(f, bars_per_year).get("sharpe")}
                              for _, p, _, f in scored],
                          "verdict": verdict}
    verdicts = [f["verdict"] for f in families.values()]
    verdict = "GO" if "GO" in verdicts else ("PENDING_DATA" if "PENDING_DATA" in verdicts else "NO_GO")
    return {"version": RULE_PORTFOLIO_VERSION, "verdict": verdict, "split_ms": int(split_ms),
            "selection": "outcome_known_before_split",
            "funding_rule": "held_coins_only_pending_not_zero",
            "contract_settlements": dict(close.attrs.get("contract_settlements", {})),
            "bars_after_settlement": dict(close.attrs.get("bars_after_settlement", {})),
            "symbols": list(close.columns), "costs": {"fee_bps_per_side": costs.fee_bps_per_side,
                                                      "slippage_bps_per_side": costs.slippage_bps_per_side},
            "criteria": {"min_oos_bars": criteria.min_oos_bars, "min_oos_sharpe": criteria.min_oos_sharpe,
                         "bootstrap_mean_low_above_zero": True, "funding_known_for_held_coins": True},
            "families": families}


def render_markdown(report: Mapping[str, Any]) -> str:
    lines = [f"# Rule portfolio research: {report['verdict']}", "",
             "Each rule's parameters were picked on in-sample rows whose outcome was known before the split; "
             "numbers below are out of sample, per bar, after fees, slippage and real funding. "
             "Ann. return is the arithmetic mean per bar times bars per year, not account growth (see CAGR).", "",
             "| Rule | Params | OOS Sharpe | OOS ann. return % | OOS max DD % | Mean CI low % | Verdict |",
             "|---|---|---|---|---|---|---|"]
    for name, family in report["families"].items():
        oos = family["out_of_sample"]
        def fmt(value, digits=2):
            return "n/a" if value is None else f"{value:.{digits}f}"
        lines.append(f"| {name} | {family['chosen_params'] or '-'} | {fmt(oos.get('sharpe'))} | "
                     f"{fmt(oos.get('annualized_return_pct'), 1)} | {fmt(oos.get('max_drawdown_pct'), 1)} | "
                     f"{fmt(oos.get('bootstrap_mean_low_pct'), 3)} | {family['verdict']} |")
    lines += ["", "GO needs at least "
              f"{report['criteria']['min_oos_bars']} out-of-sample bars, Sharpe >= "
              f"{report['criteria']['min_oos_sharpe']} and a bootstrap lower bound on the mean above zero. "
              "A GO earns a forward paper trial, not real money.",
              "PENDING_DATA means a held coin's funding is not known for some bar: the bar is kept with its "
              "known price move and cost, the statistics show that known part, and no GO is possible until "
              "the funding is known."]
    return "\n".join(lines) + "\n"
