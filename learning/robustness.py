"""Advisory robustness checks for a sequence of net trade returns.

Two questions a single backtest number cannot answer:

* Trade-order luck: the same trades in a different order give a different
  drawdown. ``trade_order_monte_carlo`` reshuffles the order (or resamples
  moving blocks with replacement) and reports the drawdown distribution, so a
  drawdown gate can be read against what the trades could plausibly produce.
* Edge stability: ``bootstrap_expectancy`` resamples moving blocks of trades
  and reports a percentile interval for the mean net return and the share of
  draws whose mean is not positive. ``walk_forward_stability`` summarises how
  consistent the per-fold economics were.

The ideas follow the validation tooling in HKUDS/Vibe-Trading
(agent/backtest/validation.py, MIT License, Copyright (c) 2026 Vibe-Trading
Contributors). This is an independent re-implementation over this project's
net-return-percent convention; no code is shared.

Everything here is advisory. Nothing gates promotion, and passing these
checks does not establish profitability: they reuse the same in-sample trades.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Sequence

import numpy as np

ROBUSTNESS_VERSION = 1
# 2 = registered folds, fold coverage and a capital-limited portfolio block.
WALK_FORWARD_STABILITY_VERSION = 2
DEFAULT_DRAWS = 500
DEFAULT_SEED = 20261211
DEFAULT_BLOCK_LENGTH = 5
MIN_TRADES = 10
MAX_DRAWS = 20_000


def _clean(values: Iterable[float]) -> np.ndarray:
    array = np.asarray(list(values), dtype=float)
    return array[np.isfinite(array)]


def _validate(draws: int, seed: int, block_length: int, position_fraction: float = 1.0) -> None:
    for name, value, minimum in (("draws", draws, 1), ("seed", seed, 0), ("block_length", block_length, 1)):
        if isinstance(value, bool) or not isinstance(value, (int, np.integer)) or value < minimum:
            raise ValueError(f"{name} must be an integer >= {minimum}, got {value!r}")
    if draws > MAX_DRAWS:
        raise ValueError(f"draws must be <= {MAX_DRAWS}, got {draws}")
    if not np.isfinite(position_fraction) or not 0.0 < position_fraction <= 1.0:
        raise ValueError(f"position_fraction must be in (0, 1], got {position_fraction!r}")


def max_drawdown_pct(net_returns_pct: Sequence[float], position_fraction: float = 1.0) -> float:
    """Worst peak-to-trough equity drop, in percent (<= 0).

    Each trade risks ``position_fraction`` of current equity and the trades
    run one after another, matching ``metrics_from_returns`` when the fraction
    is 1.0.
    """
    values = _clean(net_returns_pct)
    if not len(values):
        return 0.0
    equity = np.concatenate(([1.0], np.cumprod(1.0 + position_fraction * values / 100.0)))
    if np.any(equity <= 0):
        return -100.0
    peaks = np.maximum.accumulate(equity)
    return float((equity / peaks - 1.0).min() * 100.0)


def _block_indices(n: int, block_length: int, rng: np.random.Generator) -> np.ndarray:
    """Moving-block bootstrap indices of length ``n`` (circular blocks)."""
    block = min(block_length, n)
    blocks = int(np.ceil(n / block))
    starts = rng.integers(0, n, size=blocks)
    index = (starts[:, None] + np.arange(block)[None, :]) % n
    return index.reshape(-1)[:n]


def _percentiles(values: np.ndarray) -> Dict[str, float]:
    return {f"p{q}": float(np.percentile(values, q)) for q in (5, 25, 50, 75, 95)}


def trade_order_monte_carlo(
    net_returns_pct: Sequence[float],
    *,
    draws: int = DEFAULT_DRAWS,
    seed: int = DEFAULT_SEED,
    method: str = "shuffle",
    block_length: int = DEFAULT_BLOCK_LENGTH,
    position_fraction: float = 1.0,
) -> Dict[str, Any]:
    """Drawdown distribution over reordered or resampled trade sequences.

    ``method="shuffle"`` permutes the observed trades (same trades, new order).
    ``method="block"`` draws moving blocks with replacement, which keeps short
    runs of wins and losses together.
    """
    _validate(draws, seed, block_length, position_fraction)
    if method not in {"shuffle", "block"}:
        raise ValueError(f"method must be 'shuffle' or 'block', got {method!r}")
    values = _clean(net_returns_pct)
    base: Dict[str, Any] = {
        "version": ROBUSTNESS_VERSION,
        "method": method,
        "draws": int(draws),
        "seed": int(seed),
        "block_length": int(block_length) if method == "block" else None,
        "position_fraction": float(position_fraction),
        "trades": int(len(values)),
    }
    if len(values) < MIN_TRADES:
        return {**base, "status": "insufficient_trades", "min_trades": MIN_TRADES}

    observed = max_drawdown_pct(values, position_fraction)
    rng = np.random.default_rng(seed)
    simulated = np.empty(draws, dtype=float)
    for draw in range(draws):
        if method == "shuffle":
            sample = values[rng.permutation(len(values))]
        else:
            sample = values[_block_indices(len(values), block_length, rng)]
        simulated[draw] = max_drawdown_pct(sample, position_fraction)

    return {
        **base,
        "status": "ok",
        "observed_max_drawdown_pct": observed,
        "simulated_max_drawdown_pct": _percentiles(simulated),
        # Share of simulated paths with a drawdown at least as deep as the one
        # observed. Near 0 means the observed path was unusually rough; near 1
        # means it was unusually smooth and the gate saw a lucky ordering.
        "share_as_deep_or_deeper": float((simulated <= observed).mean()),
    }


def bootstrap_expectancy(
    net_returns_pct: Sequence[float],
    *,
    draws: int = DEFAULT_DRAWS,
    seed: int = DEFAULT_SEED,
    block_length: int = DEFAULT_BLOCK_LENGTH,
    alpha: float = 0.10,
) -> Dict[str, Any]:
    """Moving-block bootstrap interval for the mean net return per trade."""
    _validate(draws, seed, block_length)
    if not np.isfinite(alpha) or not 0.0 < alpha < 1.0:
        raise ValueError(f"alpha must be in (0, 1), got {alpha!r}")
    values = _clean(net_returns_pct)
    base: Dict[str, Any] = {
        "version": ROBUSTNESS_VERSION,
        "method": "moving-block-bootstrap",
        "estimand": "mean_net_return_pct_per_trade",
        "draws": int(draws),
        "seed": int(seed),
        "block_length": int(block_length),
        "alpha": float(alpha),
        "trades": int(len(values)),
    }
    if len(values) < MIN_TRADES:
        return {**base, "status": "insufficient_trades", "min_trades": MIN_TRADES}

    rng = np.random.default_rng(seed)
    means = np.array([
        values[_block_indices(len(values), block_length, rng)].mean() for _ in range(draws)
    ])
    return {
        **base,
        "status": "ok",
        "observed_mean_pct": float(values.mean()),
        "interval_low_pct": float(np.percentile(means, 100 * alpha / 2)),
        "interval_high_pct": float(np.percentile(means, 100 * (1 - alpha / 2))),
        "share_mean_not_positive": float((means <= 0).mean()),
    }


def robustness_report(
    net_returns_pct: Sequence[float],
    *,
    draws: int = DEFAULT_DRAWS,
    seed: int = DEFAULT_SEED,
    block_length: int = DEFAULT_BLOCK_LENGTH,
    position_fraction: float = 1.0,
) -> Dict[str, Any]:
    """Shuffle and block Monte Carlo plus the expectancy bootstrap, together."""
    values = _clean(net_returns_pct)
    return {
        "version": ROBUSTNESS_VERSION,
        "advisory_only": True,
        "trades": int(len(values)),
        "order_shuffle": trade_order_monte_carlo(
            values, draws=draws, seed=seed, method="shuffle", position_fraction=position_fraction
        ),
        "block_resample": trade_order_monte_carlo(
            values, draws=draws, seed=seed, method="block",
            block_length=block_length, position_fraction=position_fraction,
        ),
        "expectancy": bootstrap_expectancy(
            values, draws=draws, seed=seed, block_length=block_length
        ),
    }


def _number(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if np.isfinite(number) else None


def walk_forward_stability(
    fold_metrics: Sequence[Dict[str, Any]],
    *,
    metrics_key: str = "metrics",
    registered_folds: Optional[int] = None,
) -> Dict[str, Any]:
    """Consistency of per-fold economics from ``Trainer._walk_forward``.

    Reads ``fold["economic"][metrics_key]`` for each fold. Folds with no
    trades are counted but not scored. ``registered_folds`` is the number of
    windows the protocol planned before any result was seen (defaults to the
    number of entries); a window the trainer skipped still counts as
    registered, so one busy window cannot stand in for two empty ones.

    ``consistency_rate`` keeps its old meaning (profitable / scored, signal
    level) for reading old reports. Verdicts use the ``portfolio`` block:
    capital-limited fold returns from ``economic["portfolio_metrics"]`` with
    profitable folds counted over *registered* folds.
    """
    registered = max(int(registered_folds or 0), len(fold_metrics))
    rows: List[Dict[str, float]] = []
    portfolio_rows: List[Dict[str, float]] = []
    for fold in fold_metrics:
        economic = (fold or {}).get("economic") or {}
        metrics = economic.get(metrics_key) or {}
        trades = int(_number(metrics.get("trades")) or 0)
        mean = _number(metrics.get("average_net_return_pct"))
        portfolio = economic.get("portfolio_metrics") or {}
        positions = _number(portfolio.get("accepted_positions"))
        cumulative = _number(portfolio.get("cumulative_return_pct"))
        if positions is not None and positions > 0 and cumulative is not None:
            portfolio_rows.append({
                "positions": int(positions),
                "cumulative": cumulative,
                "active_days": int(_number(portfolio.get("active_days")) or 0),
                "calendar_days": int(_number(portfolio.get("calendar_days")) or 0),
                "drawdown": _number(portfolio.get("max_drawdown_pct")) or 0.0,
            })
        if trades <= 0 or mean is None:
            continue
        rows.append({
            "trades": trades,
            "mean": mean,
            "cumulative": _number(metrics.get("cumulative_return_pct")) or 0.0,
            "drawdown": _number(metrics.get("max_drawdown_pct")) or 0.0,
        })
    base: Dict[str, Any] = {
        "version": ROBUSTNESS_VERSION,
        "stability_version": WALK_FORWARD_STABILITY_VERSION,
        "metrics_key": metrics_key,
        "folds": int(len(fold_metrics)),
        "registered_folds": int(registered),
        "scored_folds": int(len(rows)),
        "fold_coverage": float(len(rows) / registered) if registered else 0.0,
        "portfolio": _portfolio_fold_summary(portfolio_rows, registered),
    }
    if not rows:
        return {**base, "status": "no_scored_folds"}
    means = np.array([row["mean"] for row in rows])
    total_trades = sum(row["trades"] for row in rows)
    pooled = sum(row["mean"] * row["trades"] for row in rows) / total_trades
    profitable = int((means > 0).sum())
    return {
        **base,
        "status": "ok",
        "profitable_folds": profitable,
        "consistency_rate": float(profitable / len(rows)),
        "consistency_rate_registered": float(profitable / registered),
        "fold_mean_pct_mean": float(means.mean()),
        "fold_mean_pct_std": float(means.std()),
        "pooled_mean_pct": float(pooled),
        "worst_fold_mean_pct": float(means.min()),
        "worst_fold_drawdown_pct": float(min(row["drawdown"] for row in rows)),
        "total_trades": int(total_trades),
    }


def _portfolio_fold_summary(rows: List[Dict[str, float]], registered: int) -> Dict[str, Any]:
    summary: Dict[str, Any] = {
        "registered_folds": int(registered),
        "scored_folds": int(len(rows)),
        "fold_coverage": float(len(rows) / registered) if registered else 0.0,
    }
    if not rows:
        return {**summary, "status": "no_funded_folds"}
    cumulative = np.array([row["cumulative"] for row in rows])
    profitable = int((cumulative > 0).sum())
    return {
        **summary,
        "status": "ok",
        "profitable_folds": profitable,
        "profitable_share_registered": float(profitable / registered) if registered else 0.0,
        "total_positions": int(sum(row["positions"] for row in rows)),
        "total_active_days": int(sum(row["active_days"] for row in rows)),
        "total_calendar_days": int(sum(row["calendar_days"] for row in rows)),
        "mean_fold_return_pct": float(cumulative.mean()),
        "worst_fold_return_pct": float(cumulative.min()),
        "compounded_return_pct": float((np.prod(1.0 + cumulative / 100.0) - 1.0) * 100.0),
        "worst_fold_drawdown_pct": float(min(row["drawdown"] for row in rows)),
    }
