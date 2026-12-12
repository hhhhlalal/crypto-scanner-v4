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
RULE_PORTFOLIO_VERSION = 3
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
    """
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


def simulate(weights: pd.DataFrame, close: pd.DataFrame, funding: pd.DataFrame,
             costs: Costs) -> pd.DataFrame:
    """Per-bar net return of holding ``weights`` (set at close t) over bar t+1.

    A missing close inside a coin's history is a gap, not cash: the position is
    kept at the weight it had before the gap (no trade at a price that does not
    exist), it is marked at the last real close, and the move across the gap is
    booked when the next real close arrives. ``stale_marks`` counts held coins
    whose end-of-bar mark was carried forward. A held coin with no later price at
    all sets ``exit_price_missing``: its exit is unknown, so the row cannot be
    certified.
    """
    later = close.bfill().notna()
    valued = close.ffill().where(later)
    gap = close.isna() & valued.notna()
    # Cannot trade where there is no price: hold the weight from before the gap.
    target = weights.reindex(index=close.index, columns=close.columns).astype(float)
    target = target.mask(gap).ffill().fillna(0.0)
    asset_return = valued.shift(-1) / valued - 1.0
    # Funding settled during the next bar is paid by longs, received by shorts.
    next_funding = funding.shift(-1)
    held = target.where(asset_return.notna(), 0.0)
    gross = (held * asset_return.fillna(0.0)).sum(axis=1)
    funding_pnl = -(held * next_funding.fillna(0.0)).sum(axis=1)
    # Before rebalancing, last bar's weights have drifted with prices.
    previous = held.shift(1)
    drifted = (previous * (1.0 + asset_return.shift(1).fillna(0.0))).div(1.0 + gross.shift(1), axis=0)
    turnover = (held - drifted.fillna(0.0)).abs().where(~gap, 0.0).sum(axis=1)
    cost = turnover * costs.per_unit_turnover
    frame = pd.DataFrame({"gross": gross, "funding": funding_pnl, "cost": cost,
                          "turnover": turnover})
    frame["net"] = frame["gross"] + frame["funding"] - frame["cost"]
    frame["stale_marks"] = ((held != 0.0) & gap.shift(-1, fill_value=False)).sum(axis=1).astype(int)
    frame["exit_price_missing"] = ((target != 0.0) & valued.notna() & asset_return.isna()).any(axis=1)
    # The last bar has no next return; funding coverage ends where the archive does.
    # A coin that no longer trades (delisted) needs no funding; a live one does.
    funding_known = next_funding.notna() | close.shift(-1).isna()
    complete = asset_return.notna().any(axis=1) & funding_known.all(axis=1)
    return frame.loc[complete]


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


def evaluate_rules(close: pd.DataFrame, funding: pd.DataFrame, *, split_ms: int, bar_ms: int,
                   costs: Costs = Costs(), grid: Optional[Mapping[str, Sequence[Mapping[str, int]]]] = None,
                   criteria: GoCriteria = GoCriteria()) -> Dict[str, Any]:
    """Pick each family's parameters in-sample (< split_ms), report them out of sample."""
    grid = grid or DEFAULT_GRID
    bars_per_year = _YEAR_MS / bar_ms
    families: Dict[str, Any] = {}
    for name, options in grid.items():
        scored = []
        for params in options:
            result = simulate(rule_weights(name, params, close, funding), close, funding, costs)
            ins = summarize(selection_slice(result, close.index, split_ms=split_ms)["net"], bars_per_year)
            oos_frame = result.loc[result.index >= split_ms]
            scored.append((ins.get("sharpe", -np.inf), dict(params), ins, oos_frame))
        best = max(scored, key=lambda item: item[0])
        _, params, ins, oos_frame = best
        oos = summarize(oos_frame["net"], bars_per_year)
        oos["gross_mean_pct_per_bar"] = float(oos_frame["gross"].mean() * 100.0) if len(oos_frame) else None
        oos["funding_mean_pct_per_bar"] = float(oos_frame["funding"].mean() * 100.0) if len(oos_frame) else None
        oos["cost_mean_pct_per_bar"] = float(oos_frame["cost"].mean() * 100.0) if len(oos_frame) else None
        oos["stale_marks"] = int(oos_frame["stale_marks"].sum()) if len(oos_frame) else 0
        oos["exit_price_missing_bars"] = int(oos_frame["exit_price_missing"].sum()) if len(oos_frame) else 0
        passed = (oos["exit_price_missing_bars"] == 0
                  and oos.get("bars", 0) >= criteria.min_oos_bars
                  and (oos.get("sharpe") or 0.0) >= criteria.min_oos_sharpe
                  and (oos.get("bootstrap_mean_low_pct") or -1.0) > 0.0)
        families[name] = {"chosen_params": params, "grid_size": len(options),
                          "in_sample": ins, "out_of_sample": oos,
                          "all_out_of_sample_sharpes": [
                              {"params": p, "sharpe": summarize(f["net"], bars_per_year).get("sharpe")}
                              for _, p, _, f in scored],
                          "verdict": "GO" if passed and name != "hold" else ("BENCHMARK" if name == "hold" else "NO_GO")}
    verdict = "GO" if any(f["verdict"] == "GO" for f in families.values()) else "NO_GO"
    return {"version": RULE_PORTFOLIO_VERSION, "verdict": verdict, "split_ms": int(split_ms),
            "selection": "outcome_known_before_split",
            "symbols": list(close.columns), "costs": {"fee_bps_per_side": costs.fee_bps_per_side,
                                                      "slippage_bps_per_side": costs.slippage_bps_per_side},
            "criteria": {"min_oos_bars": criteria.min_oos_bars, "min_oos_sharpe": criteria.min_oos_sharpe,
                         "bootstrap_mean_low_above_zero": True},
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
              "A GO earns a forward paper trial, not real money."]
    return "\n".join(lines) + "\n"
