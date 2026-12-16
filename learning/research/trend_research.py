"""Out-of-sample research on volatility-managed trend and banded funding carry.

Ideas taken from public research and repositories reviewed on 2026-12-12:

* ``donchian`` is the "Combo" model of Zarattini, Pagani and Barbon, *Catching
  Crypto Trends: A Tactical Approach for Bitcoin and Altcoins*, as specified by
  the MIT-licensed replication LineGM/catching_crypto_trends: several close-based
  Donchian channels, each entering at its upper band with a trailing stop at the
  channel midpoint that can only move up; the submodels are averaged, sized to a
  target volatility with a per-coin cap, and volatility-only resizes are skipped
  unless they change the holding by more than a relative band. Written here from
  the paper's description; no code was copied.
* ``tsmom_vol`` is time-series momentum (Moskowitz, Ooi and Pedersen, 2012) with
  inverse-volatility sizing, the same band and an optional BTC trend filter.
* ``carry_band`` is the funding carry of ``learning.rule_portfolio`` with rank
  hysteresis (enter in the top k, leave only outside the top 2k), the turnover
  control suggested by a public walk-forward study of carry on Binance perps whose
  carry Sharpe fell below zero at 10 bps per turnover.

Evaluation adds the Probabilistic and Deflated Sharpe ratios of Bailey and Lopez
de Prado (2012, 2014), so picking the best of many in-sample trials is judged
against the best Sharpe that the same number of skill-less trials would show,
plus a per-year out-of-sample breakdown and a cost-stress rerun.

Research only: weights, returns and reports. No orders, no keys.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import NormalDist
from typing import Any, Dict, List, Mapping, Optional, Sequence

import numpy as np
import pandas as pd

from learning.research.rule_portfolio import (Costs, KNOWN_PART_NOTE, PENDING_TEXT, PRICE_GAP_RULE,
                                     UNKNOWN_EXIT_ADVERSE_MOVE, check_panel, coverage_lines,
                                     price_gap_summary, verdict_note,
                                     cut_to_end, measurement_scope, scoped_verdict,
                                     evaluation_window, funding_schedule_report, known_part_stats, missing_bars,
                                     rule_weights, window_rows, within_window,
                                     selection_slice, settlement_summary, simulate,
                                     with_settlements)

# 2: selection rows need their outcome known before the split (see
# rule_portfolio.selection_slice).
# 5: sourced delisting settlements close held contracts at the settlement price
# (delisting-settlement-v1); an unknown exit gets a separate adverse scenario.
# 6: a held coin's unknown funding keeps its bar as pending and blocks GO; a coin
# not held never removes a bar (R1a).
# 7: R1a review. Measured inside the same data-coverage window as rule research; a
# certain NO_GO is not hidden behind PENDING_DATA; side numbers carry their basis;
# missing bars are reported; rows out of time order are an error.
# 8: R1b-1. Funding comes from load_panel with the contract's schedule; disputed
# settlements are unknown and listed in the report (funding_conflicts).
# 9: R1b-2. In-sample exits with no price keep the choice unknown.
# 10: R1b-3 (1/3), PR #140: same period rules as rule research.
# 11: R1b-3 (2/3). A held coin with no price at the end of a bar inside the period
# keeps GO out (oos_prices_known, PENDING_DATA); Markdown marks the known part and
# says why a family waits or failed early.
TREND_RESEARCH_VERSION = 11
_DAY_MS = 86_400_000
_YEAR_MS = 365 * _DAY_MS
_EULER_GAMMA = 0.5772156649015329
_NORMAL = NormalDist()

PAPER_HORIZONS = (5, 10, 20, 30, 60, 90, 150, 250, 360)
SHORT_HORIZONS = (5, 10, 20, 30, 60, 90)


# --------------------------------------------------------------------------- signals

def donchian_state(close: pd.Series, window: int, *, allow_short: bool = False) -> pd.Series:
    """+1/-1/0 state of one close-based Donchian submodel, known at each close.

    Long: enter when close >= highest close of the last ``window`` bars (today
    included); the stop starts at the channel midpoint and only rises. Exit when a
    close is at or below the stop fixed before that bar. Short mirrors it.
    """
    values = close.to_numpy(dtype=float)
    upper = close.rolling(window, min_periods=window).max().to_numpy(dtype=float)
    lower = close.rolling(window, min_periods=window).min().to_numpy(dtype=float)
    middle = 0.5 * (upper + lower)
    state = np.zeros(len(values))
    side = 0
    stop = np.nan
    for i, price in enumerate(values):
        if not (np.isfinite(price) and np.isfinite(upper[i]) and np.isfinite(lower[i])):
            side, stop = 0, np.nan
            continue
        if side == 0:
            if price >= upper[i]:
                side, stop = 1, middle[i]
            elif allow_short and price <= lower[i]:
                side, stop = -1, middle[i]
            state[i] = side
            continue
        if (side == 1 and price <= stop) or (side == -1 and price >= stop):
            side, stop = 0, np.nan
            state[i] = 0
            continue
        state[i] = side
        stop = max(stop, middle[i]) if side == 1 else min(stop, middle[i])
    return pd.Series(state, index=close.index)


def realized_vol(close: pd.DataFrame, window: int, bars_per_year: float) -> pd.DataFrame:
    returns = close / close.shift(1) - 1.0
    return returns.rolling(window, min_periods=window).std() * math.sqrt(bars_per_year)


class MissingRegimeInput(ValueError):
    """A required filter input (the BTC regime) is not in the panel."""


def apply_band(target: pd.DataFrame, signal: pd.DataFrame, close: pd.DataFrame, band: float) -> pd.DataFrame:
    """Skip volatility-only resizes smaller than ``band`` relative to the current holding.

    One shared account: every leg drifts as its value divided by the same account
    value, ``w_j (1 + r_j) / (1 + sum_k w_k r_k)``. A signal change trades at once.
    Otherwise a leg keeps its drifted weight unless the new target differs from it
    by more than ``band`` times that weight. A missing price is no return for the bar.
    """
    if band <= 0:
        return target
    returns = (close / close.shift(1) - 1.0).fillna(0.0).to_numpy(dtype=float)
    goal = np.nan_to_num(target.to_numpy(dtype=float), nan=0.0)
    sig = signal.to_numpy(dtype=float)
    out = np.zeros_like(goal)
    held = np.zeros(goal.shape[1])
    last_signal = np.full(goal.shape[1], np.nan)
    for i in range(goal.shape[0]):
        r = returns[i]
        account = 1.0 + float(np.dot(held, r))
        drifted = held * (1.0 + r) / account if account > 1e-12 else np.zeros_like(held)
        desired = goal[i]
        changed = ~(sig[i] == last_signal)
        breach = np.abs(desired - drifted) > band * np.abs(drifted)
        held = np.where(changed | (np.abs(drifted) <= 1e-12) | breach, desired, drifted)
        out[i] = held
        last_signal = sig[i]
    return pd.DataFrame(out, index=target.index, columns=target.columns)


def _is_btc(column: Any) -> bool:
    base = str(column).upper().split(":")[0].split("/")[0]
    return base in ("BTC", "BTCUSDT")


def _btc_filter(close: pd.DataFrame, sma: int) -> pd.Series:
    """1.0 where BTC closes above its ``sma``-bar average, else 0.0 (also while unknown)."""
    btc = next((c for c in close.columns if _is_btc(c)), None)
    if btc is None:
        raise MissingRegimeInput(f"btc_sma={sma} needs a BTC contract in the panel; none of "
                                 f"{[str(c) for c in close.columns][:5]} is BTC")
    series = close[btc]
    return (series > series.rolling(sma, min_periods=sma).mean()).astype(float)


def _vol_sized(direction: pd.DataFrame, close: pd.DataFrame, params: Mapping[str, Any],
               bars_per_year: float, universe: Optional[pd.DataFrame] = None) -> pd.DataFrame:
    vol = realized_vol(close, int(params.get("vol_window", 90)), bars_per_year)
    scalar = (float(params.get("target_vol", 0.25)) / vol.replace(0.0, np.nan)).clip(
        lower=0.0, upper=float(params.get("max_exposure", 2.0)))
    if universe is not None:
        direction = direction.where(universe, 0.0)
        sleeves = universe.sum(axis=1).replace(0, np.nan)
    else:
        sleeves = close.notna().sum(axis=1).replace(0, np.nan)
    target = (direction * scalar).div(sleeves, axis=0).fillna(0.0)
    regime = params.get("btc_sma")
    if regime:
        # Longs only while BTC is known to be above its average: a short or stale BTC
        # history blocks longs, and no BTC at all is refused, never silently skipped.
        on = _btc_filter(close, int(regime))
        longs = target.clip(lower=0.0).mul(on.fillna(0.0), axis=0)
        target = longs + target.clip(upper=0.0)
    return apply_band(target, direction, close, float(params.get("band", 0.2)))


def trend_weights(name: str, params: Mapping[str, Any], close: pd.DataFrame, funding: pd.DataFrame,
                  *, bars_per_year: float = 365.0, universe: Optional[pd.DataFrame] = None) -> pd.DataFrame:
    """Target weights decided at the close of each bar from data up to that close.

    ``universe`` (booleans, same shape as ``close``) limits which coins may be held
    on each bar; signals still use every coin's full price history.
    """
    if universe is not None:
        universe = universe.reindex_like(close).fillna(False).astype(bool) & close.notna()
    if name == "donchian":
        horizons = tuple(params.get("horizons", PAPER_HORIZONS))
        allow_short = bool(params.get("allow_short", False))
        fraction = pd.DataFrame(0.0, index=close.index, columns=close.columns)
        for symbol in close.columns:
            states = [donchian_state(close[symbol], int(n), allow_short=allow_short) for n in horizons]
            fraction[symbol] = sum(states) / len(horizons)
        return _vol_sized(fraction, close, params, bars_per_year, universe)
    if name == "tsmom_vol":
        past = close / close.shift(int(params["lookback"])) - 1.0
        direction = np.sign(past)
        if not params.get("allow_short", True):
            direction = direction.clip(lower=0.0)
        return _vol_sized(direction.fillna(0.0), close, params, bars_per_year, universe)
    eligible = close if universe is None else close.where(universe)
    if name == "carry_band":
        k = int(params["k"])
        lookback = int(params["lookback"])
        trailing = funding.rolling(lookback, min_periods=lookback).mean().where(eligible.notna())
        ranks_high = trailing.rank(axis=1, ascending=False, method="first")
        ranks_low = trailing.rank(axis=1, ascending=True, method="first")
        ready = (trailing.notna().sum(axis=1) >= 4 * k).to_numpy()
        hi, lo = ranks_high.to_numpy(), ranks_low.to_numpy()
        state = np.zeros(hi.shape)
        current = np.zeros(hi.shape[1])
        for i in range(hi.shape[0]):
            if not ready[i]:
                current = np.zeros(hi.shape[1])
            else:
                keep_short = (current < 0) & (hi[i] <= 2 * k)
                keep_long = (current > 0) & (lo[i] <= 2 * k)
                current = np.where(keep_short, -1.0, np.where(keep_long, 1.0, 0.0))
                for side, ranks in ((-1.0, hi[i]), (1.0, lo[i])):
                    held = int((current == side).sum())
                    for col in np.argsort(np.nan_to_num(ranks, nan=np.inf)):
                        if held >= k or not np.isfinite(ranks[col]) or ranks[col] > k:
                            break
                        if current[col] == 0.0:
                            current[col] = side
                            held += 1
            state[i] = current
        frame = pd.DataFrame(state, index=close.index, columns=close.columns)
        longs = (frame > 0).sum(axis=1).replace(0, np.nan)
        shorts = (frame < 0).sum(axis=1).replace(0, np.nan)
        return (frame.clip(lower=0).div(longs, axis=0) * 0.5
                + frame.clip(upper=0).div(shorts, axis=0) * 0.5).fillna(0.0)
    return rule_weights(name, params, eligible, funding).fillna(0.0)


def load_dollar_volume(store: Any, exchange: str, symbols: Sequence[str], timeframe: str = "1d") -> pd.DataFrame:
    """Base volume times close per bar (quote volume proxy), indexed by bar open time."""
    series: Dict[str, pd.Series] = {}
    with store._connect() as conn:
        for symbol in symbols:
            rows = conn.execute(
                "SELECT event_time_ms, close * volume FROM bars WHERE exchange=? AND symbol=? AND timeframe=? "
                "ORDER BY event_time_ms", (exchange, symbol, timeframe)).fetchall()
            if rows:
                series[symbol] = pd.Series([float(r[1]) for r in rows], index=[int(r[0]) for r in rows])
    return pd.DataFrame(series).sort_index()


def tradable_panel(close: pd.DataFrame, funding: pd.DataFrame,
                   dollar_volume: Optional[pd.DataFrame] = None) -> pd.DataFrame:
    """Close prices with untradable bars blanked out.

    data.binance.vision keeps publishing flat, zero-volume klines for some settled
    contracts (FTM, FTT, WAVES after June 2025), and a few live contracts have no
    archived funding after a date. A bar with zero volume or unknown funding is not
    held: funding cannot be charged on it and its price is not a market price.
    """
    clean = close.where(funding.reindex_like(close).notna())
    if dollar_volume is not None:
        clean = clean.where(dollar_volume.reindex_like(close).fillna(0.0) > 0.0)
    clean.attrs = dict(close.attrs)  # keep load_panel's settlements for simulate
    # R1b-3: a bar blanked here had a price; it is not a missing bar of the period.
    clean.attrs["priced_bar_ms"] = [int(t) for t in close.index[close.notna().any(axis=1).to_numpy()]]
    return clean


def point_in_time_universe(close: pd.DataFrame, dollar_volume: pd.DataFrame, *, top: int,
                           volume_window: int = 30, min_history: int = 90,
                           excluded: Sequence[str] = ()) -> pd.DataFrame:
    """Top ``top`` coins by trailing median dollar volume, re-ranked on each month's first bar.

    The ranking on the first bar of a month uses only bars up to the previous close,
    so a coin that was later delisted is still eligible while it traded. This limits
    the survivorship bias of a basket chosen from today's listings.
    """
    volume = dollar_volume.reindex_like(close)
    median = volume.rolling(volume_window, min_periods=volume_window).median().shift(1)
    history = close.notna().cumsum().shift(1)
    median = median.where(history >= min_history)
    for name in excluded:
        if name in median.columns:
            median[name] = np.nan
    months = pd.to_datetime(close.index, unit="ms").to_period("M")
    first = pd.Series(months, index=close.index).ne(pd.Series(months, index=close.index).shift(1)).to_numpy()
    chosen = pd.DataFrame(np.nan, index=close.index, columns=close.columns)
    ranks = median.rank(axis=1, ascending=False, method="first")
    chosen.loc[first] = (ranks.loc[first] <= top).astype(float).where(median.loc[first].notna(), 0.0)
    return chosen.ffill().fillna(0.0).astype(bool) & close.notna()


# ----------------------------------------------------------------- multiple testing

def _moments(values: np.ndarray) -> tuple:
    mean = float(values.mean())
    std = float(values.std(ddof=1))
    if std <= 0:
        return mean, std, 0.0, 3.0
    z = (values - mean) / std
    return mean, std, float((z ** 3).mean()), float((z ** 4).mean())


def probabilistic_sharpe(returns: Sequence[float], benchmark_sr: float = 0.0) -> Optional[float]:
    """P(true per-bar Sharpe > benchmark), corrected for skew and fat tails."""
    values = np.asarray(returns, dtype=float)
    values = values[np.isfinite(values)]
    if len(values) < 3:
        return None
    mean, std, skew, kurt = _moments(values)
    if std <= 0:
        return None
    sr = mean / std
    denominator = 1.0 - skew * sr + (kurt - 1.0) / 4.0 * sr * sr
    if denominator <= 0:
        return None
    return float(_NORMAL.cdf((sr - benchmark_sr) * math.sqrt(len(values) - 1) / math.sqrt(denominator)))


def expected_max_sharpe(trial_sharpes: Sequence[float], n_trials: int) -> float:
    """Per-bar Sharpe that the best of ``n_trials`` skill-less trials would show."""
    values = np.asarray([s for s in trial_sharpes if s is not None and np.isfinite(s)], dtype=float)
    if n_trials < 2 or len(values) < 2:
        return 0.0
    spread = float(values.std(ddof=1))
    return spread * ((1.0 - _EULER_GAMMA) * _NORMAL.inv_cdf(1.0 - 1.0 / n_trials)
                     + _EULER_GAMMA * _NORMAL.inv_cdf(1.0 - 1.0 / (n_trials * math.e)))


def deflated_sharpe(returns: Sequence[float], trial_sharpes: Sequence[float], n_trials: int) -> Optional[float]:
    return probabilistic_sharpe(returns, expected_max_sharpe(trial_sharpes, n_trials))


def _per_bar_sharpe(values: pd.Series) -> Optional[float]:
    array = values.to_numpy(dtype=float)
    if len(array) < 3 or array.std(ddof=1) <= 0:
        return None
    return float(array.mean() / array.std(ddof=1))


# ------------------------------------------------------------------------ evaluation

def default_grid() -> Dict[str, List[Dict[str, Any]]]:
    grid: Dict[str, List[Dict[str, Any]]] = {"hold": [{}]}
    grid["donchian"] = [
        {"horizons": horizons, "allow_short": short, "btc_sma": regime,
         "target_vol": 0.25, "vol_window": 90, "max_exposure": 2.0, "band": 0.2}
        for horizons in (PAPER_HORIZONS, SHORT_HORIZONS)
        for short in (False, True)
        for regime in (None, 200)
    ]
    grid["tsmom_vol"] = [
        {"lookback": n, "allow_short": short, "btc_sma": regime,
         "target_vol": 0.25, "vol_window": 90, "max_exposure": 2.0, "band": 0.2}
        for n in (20, 60, 120)
        for short in (False, True)
        for regime in (None, 200)
    ]
    grid["carry_band"] = [{"lookback": n, "k": k} for n in (3, 9, 21) for k in (2, 3)]
    return grid


@dataclass(frozen=True)
class TrendGoCriteria:
    """Fixed before any result was seen."""
    min_oos_bars: int = 365
    min_oos_sharpe: float = 0.5
    min_deflated_sharpe: float = 0.95
    min_positive_year_share: float = 2.0 / 3.0
    min_stress_sharpe: float = 0.0


def _yearly(frame: pd.DataFrame, bars_per_year: float) -> List[Dict[str, Any]]:
    if frame.empty:
        return []
    years = pd.to_datetime(frame.index, unit="ms", utc=True).year
    rows = []
    for year in sorted(set(years)):
        stats = known_part_stats(frame[years == year], bars_per_year)
        rows.append({"year": int(year), "bars": stats.get("bars"), "sharpe": stats.get("sharpe"),
                     "return_pct": stats.get("total_return_pct"),
                     "max_drawdown_pct": stats.get("max_drawdown_pct"), "net_basis": stats["net_basis"]})
    return rows


def evaluate_trend_rules(close: pd.DataFrame, funding: pd.DataFrame, *, split_ms: int, bar_ms: int = _DAY_MS,
                         measure_from_ms: Optional[int] = None, costs: Costs = Costs(),
                         stress_multiplier: float = 2.0, prior_trials: int = 25,
                         universe: Optional[pd.DataFrame] = None,
                         grid: Optional[Mapping[str, Sequence[Mapping[str, Any]]]] = None,
                         criteria: TrendGoCriteria = TrendGoCriteria(), end_ms: Optional[int] = None,
                         end_stated: Optional[bool] = None) -> Dict[str, Any]:
    """Choose each family in-sample [measure_from_ms, split_ms), report it out of sample.

    ``prior_trials`` counts rule trials already run on this data by earlier research
    (the 25 of ``rule_portfolio.DEFAULT_GRID``), so the Deflated Sharpe ratio charges
    for them too.

    ``end_ms`` and ``end_stated`` state the period as in
    ``rule_portfolio.evaluate_rules``; its ``measurement_scope`` blockers keep
    every family from GO (R1b-3).
    """
    stated = end_ms is not None if end_stated is None else bool(end_stated)
    close, funding, after_end = cut_to_end(close, funding, end_ms)
    if universe is not None and end_ms is not None:
        universe = universe.loc[universe.index <= int(end_ms)]
    check_panel(close, funding)
    grid = grid or default_grid()
    bars_per_year = _YEAR_MS / bar_ms
    stress = Costs(costs.fee_bps_per_side * stress_multiplier, costs.slippage_bps_per_side * stress_multiplier)
    start = measure_from_ms if measure_from_ms is not None else int(close.index.min())
    close = with_settlements(close)
    window = evaluation_window(close, funding)
    scope = measurement_scope(close, window, bar_ms=bar_ms, requested_start_ms=start, end_ms=end_ms,
                              end_stated=stated, rows_after_requested_end=after_end)
    close = within_window(close, window)
    selection_end = min(int(split_ms), int(window["end_ms"]) + 1) if window["end_ms"] is not None else split_ms
    runs: Dict[str, List[Dict[str, Any]]] = {}
    skipped: Dict[str, List[Dict[str, Any]]] = {}
    in_sample_sharpes: List[float] = []
    for name, options in grid.items():
        runs[name] = []
        skipped.setdefault(name, [])
        for params in options:
            try:
                weights = trend_weights(name, params, close, funding, bars_per_year=bars_per_year,
                                        universe=universe)
            except MissingRegimeInput:
                skipped[name].append({"params": dict(params), "reason": "btc_filter_needs_btc"})
                continue
            frame = simulate(weights, close, funding, costs)
            ins = selection_slice(frame, close.index, split_ms=selection_end, start_ms=start)
            per_bar = _per_bar_sharpe(ins["net_known_part"])
            if name != "hold" and per_bar is not None:
                in_sample_sharpes.append(per_bar)
            runs[name].append({"params": dict(params), "weights": weights, "frame": frame, "ins": ins,
                               "per_bar_sharpe": per_bar,
                               "ins_pending_bars": int((ins["funding_pending"] > 0).sum()),
                               "ins_exit_missing_bars": int((ins["unpriced_held"] > 0).sum())})
    n_trials = prior_trials + sum(len(v) for k, v in grid.items() if k != "hold")
    families: Dict[str, Any] = {}
    for name, options in runs.items():
        if not options:
            families[name] = {"chosen_params": None, "grid_size": len(grid[name]), "verdict": "INSUFFICIENT_DATA",
                              "skipped": skipped.get(name, [])}
            continue
        best = max(options, key=lambda r: -np.inf if r["per_bar_sharpe"] is None else r["per_bar_sharpe"])
        frame = best["frame"]
        oos_frame = window_rows(frame, close.index, window, from_ms=split_ms)
        ins_stats = known_part_stats(best["ins"], bars_per_year)
        ins_stats["deflated_sharpe"] = deflated_sharpe(best["ins"]["net_known_part"], in_sample_sharpes, n_trials)
        ins_stats["probabilistic_sharpe"] = probabilistic_sharpe(best["ins"]["net_known_part"])
        pending_funding = [r["params"] for r in options if r["ins_pending_bars"]]
        # An in-sample exit with no price yet: that run's result is unknown (R1b-2).
        unpriced_exit = [r["params"] for r in options if r["ins_exit_missing_bars"]]
        blocked = [r["params"] for r in options if r["ins_pending_bars"] or r["ins_exit_missing_bars"]]
        oos = known_part_stats(oos_frame, bars_per_year)
        for part, column in (("gross", "gross"), ("funding", "funding_known_part"), ("cost", "cost")):
            oos[f"{part}_annual_pct"] = float(oos_frame[column].mean() * bars_per_year * 100.0) \
                if len(oos_frame) else None
        oos["funding_basis"] = oos["net_basis"]  # funding of held coins that is known
        oos["turnover_per_year"] = float(oos_frame["turnover"].mean() * bars_per_year) if len(oos_frame) else None
        oos["avg_gross_exposure"] = float(best["weights"].loc[oos_frame.index].abs().sum(axis=1).mean()) \
            if len(oos_frame) else None
        oos["probabilistic_sharpe"] = probabilistic_sharpe(oos_frame["net_known_part"])
        stressed = simulate(best["weights"], close, funding, stress)
        stress_oos = known_part_stats(window_rows(stressed, close.index, window, from_ms=split_ms), bars_per_year)
        # Diagnostic, not a gate: the same weights traded one bar late.
        late = simulate(best["weights"].shift(1).fillna(0.0), close, funding, costs)
        late_oos = known_part_stats(window_rows(late, close.index, window, from_ms=split_ms), bars_per_year)
        years = _yearly(oos_frame, bars_per_year)
        oos.update(price_gap_summary(oos_frame))
        positive_share = (sum(1 for y in years if (y["sharpe"] or 0.0) > 0) / len(years)) if years else 0.0
        checks = {
            "oos_bars": (oos.get("bars", 0), criteria.min_oos_bars, oos.get("bars", 0) >= criteria.min_oos_bars),
            "oos_sharpe": (oos.get("sharpe"), criteria.min_oos_sharpe,
                           (oos.get("sharpe") or -9.0) >= criteria.min_oos_sharpe),
            "oos_bootstrap_mean_low_pct": (oos.get("bootstrap_mean_low_pct"), 0.0,
                                           (oos.get("bootstrap_mean_low_pct") or -1.0) > 0.0),
            "in_sample_deflated_sharpe": (ins_stats["deflated_sharpe"], criteria.min_deflated_sharpe,
                                          (ins_stats["deflated_sharpe"] or 0.0) >= criteria.min_deflated_sharpe),
            "oos_positive_year_share": (positive_share, criteria.min_positive_year_share,
                                        positive_share >= criteria.min_positive_year_share - 1e-9),
            "oos_sharpe_at_double_costs": (stress_oos.get("sharpe"), criteria.min_stress_sharpe,
                                           (stress_oos.get("sharpe") or -9.0) > criteria.min_stress_sharpe),
            # A held coin whose exit price is unknown cannot be scored, so it cannot pass.
            "oos_exit_prices_known": (int(oos_frame["exit_price_missing"].sum()) if len(oos_frame) else 0, 0,
                                      not bool(len(oos_frame) and oos_frame["exit_price_missing"].any())),
            # A held coin with no price at the end of a bar inside the period: its mark
            # was carried forward, so the bar split of the move is unknown (R1b-3, P2-2).
            "oos_prices_known": (oos["stale_marks"], 0, oos["stale_marks"] == 0),
            # A held coin's unknown funding: the bar is kept but cannot be scored.
            "oos_funding_known": (oos["funding_pending_bars"], 0, oos["funding_pending_bars"] == 0),
            # Parameters picked on a sample with pending bars would come from a cut sample.
            "in_sample_funding_known": (len(pending_funding), 0, not pending_funding),
            # The same for a held position whose exit price is not known yet.
            "in_sample_exit_prices_known": (len(unpriced_exit), 0, not unpriced_exit),
        }
        oos["unpriced_held_bars"] = int((oos_frame["unpriced_held"] > 0).sum()) if len(oos_frame) else 0
        adverse = None
        if checks["oos_exit_prices_known"][0]:
            adverse_frame = simulate(best["weights"], close, funding, costs,
                                     unknown_exit_move=UNKNOWN_EXIT_ADVERSE_MOVE)
            adverse = window_rows(adverse_frame, close.index, window, from_ms=split_ms)
        oos.update(settlement_summary(oos_frame, adverse, bars_per_year, close))
        # A position still held through an earlier unpriced exit is unknown too.
        passed = all(item[2] for item in checks.values()) and not oos["unpriced_held_bars"]
        pending_reasons = [reason for key, reason in (("oos_funding_known", "funding_pending_out_of_sample"),
                                                      ("in_sample_funding_known", "funding_pending_in_sample"),
                                                      ("in_sample_exit_prices_known", "exit_price_missing_in_sample"),
                                                      ("oos_prices_known", "held_price_missing"))
                           if not checks[key][2]]
        pending = bool(pending_reasons)
        selection_blocked = bool(blocked) and name != "hold"
        # Checks no funding value can change (see rule_portfolio.evaluate_rules).
        certain = [key for key in ("oos_bars", "oos_exit_prices_known") if not checks[key][2]
                   and (key == "oos_bars" or not selection_blocked)]
        if name != "hold" and oos["funding_pending_bars"]:
            scope["unsettled_funding_bars"][name] = int(oos["funding_pending_bars"])
        families[name] = {
            "chosen_params": None if selection_blocked else
            {k: (list(v) if isinstance(v, tuple) else v) for k, v in best["params"].items()},
            "selection_blocked": selection_blocked,
            "params_with_pending_in_sample": [{k: (list(v) if isinstance(v, tuple) else v) for k, v in p.items()}
                                              for p in pending_funding],
            "params_with_unpriced_exit_in_sample": [{k: (list(v) if isinstance(v, tuple) else v)
                                                     for k, v in p.items()} for p in unpriced_exit],
            "grid_size": len(options), "in_sample": ins_stats, "out_of_sample": oos,
            "out_of_sample_by_year": years, "stress": {"multiplier": stress_multiplier, **stress_oos},
            "one_bar_late": {"sharpe": late_oos.get("sharpe"),
                             "annualized_return_pct": late_oos.get("annualized_return_pct"),
                             "net_basis": late_oos["net_basis"]},
            "certain_failures": certain,
            "pending_reasons": pending_reasons,
            "checks": {k: {"value": v[0], "needs": v[1], "pass": bool(v[2])} for k, v in checks.items()},
            "all_trials": [{"params": {k: (list(v) if isinstance(v, tuple) else v) for k, v in r["params"].items()},
                            **_trial_sharpes(r, close.index, window, split_ms, bars_per_year)} for r in options],
            "verdict": scoped_verdict("BENCHMARK" if name == "hold" else ("NO_GO" if certain else (
                "PENDING_DATA" if pending else ("GO" if passed else "NO_GO"))), certain, scope),
            "skipped": skipped.get(name, []),
        }
    verdicts = [f["verdict"] for f in families.values()]
    verdict = "GO" if "GO" in verdicts else ("PENDING_DATA" if "PENDING_DATA" in verdicts else "NO_GO")
    return {"version": TREND_RESEARCH_VERSION, "verdict": verdict, "split_ms": int(split_ms),
            "measure_from_ms": int(start), "symbols": [str(c) for c in close.columns], "n_trials": n_trials,
            "universe": None if universe is None else {
                "kind": "point_in_time_top_by_dollar_volume",
                "average_size": float(universe.loc[universe.index >= start].sum(axis=1).mean()),
                "ever_selected": sorted(str(c) for c in universe.columns if bool(universe[c].any()))},
            "costs": {"fee_bps_per_side": costs.fee_bps_per_side,
                      "slippage_bps_per_side": costs.slippage_bps_per_side},
            "contract_settlements": dict(close.attrs.get("contract_settlements", {})),
            "bars_after_settlement": dict(close.attrs.get("bars_after_settlement", {})),
            "evaluation_window": window, "measurement": scope,
            "data_quality": missing_bars(close.index, bar_ms),
            "price_gap_rule": PRICE_GAP_RULE,
            **funding_schedule_report(close),
            "criteria": criteria.__dict__, "families": families}


def _trial_sharpes(run: Mapping[str, Any], close_index: pd.Index, window: Mapping[str, Any], split_ms: int,
                   bars_per_year: float) -> Dict[str, Any]:
    ins = known_part_stats(run["ins"], bars_per_year)
    oos = known_part_stats(window_rows(run["frame"], close_index, window, from_ms=split_ms), bars_per_year)
    basis = "known_part" if "known_part" in (ins["net_basis"], oos["net_basis"]) else "net"
    return {"in_sample_sharpe": ins.get("sharpe"), "out_of_sample_sharpe": oos.get("sharpe"), "net_basis": basis}


def render_markdown(report: Mapping[str, Any]) -> str:
    def fmt(value, digits=2):
        return "n/a" if value is None else f"{value:.{digits}f}"

    lines = [f"# Trend and carry research: {report['verdict']}", "",
             f"Parameters picked on the in-sample period only, from {report['n_trials']} trials in total "
             "(earlier rule research included). Out-of-sample numbers are per day, after fees, "
             "slippage and real funding.", "",
             "| Rule | IS Sharpe | IS deflated SR | OOS Sharpe | OOS ann. % | OOS max DD % | Funding %/yr | "
             "Costs %/yr | 2x costs Sharpe | 1 day late Sharpe | Verdict |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    marked = False
    for name, family in report["families"].items():
        ins, oos = family.get("in_sample", {}), family.get("out_of_sample", {})
        if family["verdict"] == "INSUFFICIENT_DATA":
            reasons = sorted({item["reason"] for item in family.get("skipped", [])})
            lines.append(f"| {name} | " + " | ".join(["n/a"] * 9) + f" | INSUFFICIENT_DATA ({', '.join(reasons)}) |")
            continue
        ins_star = "*" if ins.get("net_basis") == "known_part" else ""
        oos_star = "*" if oos.get("net_basis") == "known_part" else ""
        stress_star = "*" if family["stress"].get("net_basis") == "known_part" else ""
        late_star = "*" if family["one_bar_late"].get("net_basis") == "known_part" else ""
        marked = marked or bool(ins_star or oos_star or stress_star or late_star)
        note = verdict_note(family)
        lines.append(
            f"| {name} | {fmt(ins.get('sharpe'))}{ins_star} | {fmt(ins.get('deflated_sharpe'))}{ins_star} | "
            f"{fmt(oos.get('sharpe'))}{oos_star} | "
            f"{fmt(oos.get('annualized_return_pct'), 1)}{oos_star} | {fmt(oos.get('max_drawdown_pct'), 1)}{oos_star} | "
            f"{fmt(oos.get('funding_annual_pct'), 1)}{oos_star} | {fmt(-(oos.get('cost_annual_pct') or 0.0), 1)} | "
            f"{fmt(family['stress'].get('sharpe'))}{stress_star} | "
            f"{fmt(family['one_bar_late'].get('sharpe'))}{late_star} | "
            f"{family['verdict']}{f' ({note})' if note else ''} |")
    if marked:
        lines += ["", KNOWN_PART_NOTE]
    scored = {name: f for name, f in report["families"].items() if "out_of_sample_by_year" in f}
    first_years = next(iter(scored.values()))["out_of_sample_by_year"] if scored else []
    lines += ["", "Out-of-sample Sharpe by year:", "", "| Rule | " + " | ".join(
        str(y["year"]) for y in first_years) + " |"]
    lines.append("|---" * (1 + len(first_years)) + "|")
    for name, family in scored.items():
        lines.append(f"| {name} | " + " | ".join(fmt(y["sharpe"]) for y in family["out_of_sample_by_year"]) + " |")
    lines += ["", "Chosen parameters:", ""]
    for name, family in report["families"].items():
        lines.append(f"- {name}: {family['chosen_params'] or '-'}")
    c = report["criteria"]
    lines += ["", f"GO needs at least {c['min_oos_bars']} out-of-sample days, OOS Sharpe >= {c['min_oos_sharpe']}, "
              "a bootstrap lower bound on the daily mean above zero, an in-sample deflated Sharpe >= "
              f"{c['min_deflated_sharpe']}, a positive Sharpe in at least two thirds of OOS years and a positive "
              "OOS Sharpe at double costs. A GO earns a forward paper trial, not real money.",
              PENDING_TEXT]
    lines += coverage_lines(report)
    return "\n".join(lines) + "\n"
