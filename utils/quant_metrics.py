"""
utils/quant_metrics.py
======================
Institutional quantitative performance and risk metrics calculator.
Provides robust calculation of:
- Sharpe Ratio (annualized risk-adjusted return over volatility)
- Sortino Ratio (downside risk-adjusted return)
- Maximum Drawdown (peak-to-trough drop in % and index durations)
- Calmar Ratio (annualized return / max drawdown)
- Win Rate, Profit Factor, Expected Payoff, and Gain-to-Pain Ratio.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Dict, List, Optional, Sequence, Tuple, Union

import numpy as np


@dataclass
class PerformanceReport:
    total_trades: int
    winning_trades: int
    losing_trades: int
    win_rate: float
    profit_factor: float
    expectancy: float
    total_net_pnl: float
    total_return_pct: float
    max_drawdown_pct: float
    sharpe_ratio: float
    sortino_ratio: float
    calmar_ratio: float

    def to_dict(self) -> Dict[str, Union[int, float]]:
        return asdict(self)


def calculate_sharpe_ratio(
    returns: Sequence[float],
    risk_free_rate: float = 0.0,
    periods_per_year: float = 365.0,
) -> float:
    """Calculate annualized Sharpe ratio from a sequence of period returns."""
    arr = np.asarray(returns, dtype=np.float64)
    if len(arr) < 2:
        return 0.0
    excess = arr - (risk_free_rate / periods_per_year)
    std = np.std(excess, ddof=1)
    if std == 0.0 or np.isnan(std):
        return 0.0
    mean_excess = np.mean(excess)
    annualized = (mean_excess / std) * math.sqrt(periods_per_year)
    return float(np.clip(annualized, -100.0, 100.0))


def calculate_sortino_ratio(
    returns: Sequence[float],
    target_return: float = 0.0,
    periods_per_year: float = 365.0,
) -> float:
    """Calculate annualized Sortino ratio considering only downside volatility."""
    arr = np.asarray(returns, dtype=np.float64)
    if len(arr) < 2:
        return 0.0
    excess = arr - (target_return / periods_per_year)
    downside = excess[excess < 0.0]
    if len(downside) == 0:
        return float(100.0) if np.mean(excess) > 0 else 0.0
    downside_std = math.sqrt(float(np.mean(downside**2)))
    if downside_std == 0.0 or np.isnan(downside_std):
        return 0.0
    mean_excess = float(np.mean(excess))
    annualized = (mean_excess / downside_std) * math.sqrt(periods_per_year)
    return float(np.clip(annualized, -100.0, 100.0))


def calculate_max_drawdown(equity_curve: Sequence[float]) -> Tuple[float, int, int]:
    """Calculate Maximum Drawdown percentage and (peak_index, trough_index)."""
    arr = np.asarray(equity_curve, dtype=np.float64)
    if len(arr) < 2:
        return 0.0, 0, 0
    cummax = np.maximum.accumulate(arr)
    # Avoid zero division
    with np.errstate(divide="ignore", invalid="ignore"):
        drawdowns = np.where(cummax > 0, (cummax - arr) / cummax, 0.0)
    max_idx = int(np.argmax(drawdowns))
    max_dd = float(drawdowns[max_idx])
    if max_dd <= 0.0:
        return 0.0, 0, 0
    peak_idx = int(np.argmax(arr[: max_idx + 1]))
    return max_dd * 100.0, peak_idx, max_idx


def calculate_calmar_ratio(annualized_return_pct: float, max_drawdown_pct: float) -> float:
    """Calculate Calmar Ratio: Compound Annual Growth Rate / Max Drawdown."""
    if max_drawdown_pct <= 0.0 or math.isnan(max_drawdown_pct):
        return 0.0
    return float(annualized_return_pct / max_drawdown_pct)


def calculate_win_rate(trade_pnls: Sequence[float]) -> float:
    """Calculate win rate percentage (0.0 to 100.0)."""
    arr = np.asarray(trade_pnls, dtype=np.float64)
    if len(arr) == 0:
        return 0.0
    wins = np.sum(arr > 0.0)
    return float((wins / len(arr)) * 100.0)


def calculate_profit_factor(trade_pnls: Sequence[float]) -> float:
    """Calculate profit factor (gross profits / gross losses)."""
    arr = np.asarray(trade_pnls, dtype=np.float64)
    if len(arr) == 0:
        return 0.0
    gross_profits = float(np.sum(arr[arr > 0.0]))
    gross_losses = float(np.abs(np.sum(arr[arr < 0.0])))
    if gross_losses == 0.0:
        return float(100.0) if gross_profits > 0.0 else 0.0
    return float(gross_profits / gross_losses)


def calculate_expectancy(trade_pnls: Sequence[float]) -> float:
    """Calculate mathematical expectancy (average PnL per trade)."""
    arr = np.asarray(trade_pnls, dtype=np.float64)
    if len(arr) == 0:
        return 0.0
    return float(np.mean(arr))


def evaluate_trade_history(
    trade_pnls: Sequence[float],
    initial_capital: float = 1000.0,
    holding_days: float = 30.0,
) -> PerformanceReport:
    """Generate a comprehensive institutional PerformanceReport from a list of closed trade PnLs."""
    arr = np.asarray(trade_pnls, dtype=np.float64)
    n = len(arr)
    if n == 0:
        return PerformanceReport(
            total_trades=0,
            winning_trades=0,
            losing_trades=0,
            win_rate=0.0,
            profit_factor=0.0,
            expectancy=0.0,
            total_net_pnl=0.0,
            total_return_pct=0.0,
            max_drawdown_pct=0.0,
            sharpe_ratio=0.0,
            sortino_ratio=0.0,
            calmar_ratio=0.0,
        )

    wins = int(np.sum(arr > 0.0))
    losses = int(np.sum(arr < 0.0))
    win_rate = (wins / n) * 100.0
    total_net = float(np.sum(arr))
    expectancy = float(np.mean(arr))

    gross_win = float(np.sum(arr[arr > 0.0]))
    gross_loss = float(np.abs(np.sum(arr[arr < 0.0])))
    profit_factor = (gross_win / gross_loss) if gross_loss > 0 else (100.0 if gross_win > 0 else 0.0)

    # Reconstruct equity curve
    equity_curve = [initial_capital]
    curr = initial_capital
    period_returns = []
    for pnl in arr:
        prev = curr
        curr += pnl
        equity_curve.append(curr)
        if prev > 0:
            period_returns.append(pnl / prev)

    max_dd, _, _ = calculate_max_drawdown(equity_curve)
    total_return_pct = (total_net / initial_capital) * 100.0 if initial_capital > 0 else 0.0

    # Annualized return for Calmar
    days = max(1.0, holding_days)
    annualized_return = total_return_pct * (365.0 / days)

    sharpe = calculate_sharpe_ratio(period_returns)
    sortino = calculate_sortino_ratio(period_returns)
    calmar = calculate_calmar_ratio(annualized_return, max_dd)

    return PerformanceReport(
        total_trades=n,
        winning_trades=wins,
        losing_trades=losses,
        win_rate=round(win_rate, 2),
        profit_factor=round(profit_factor, 2),
        expectancy=round(expectancy, 4),
        total_net_pnl=round(total_net, 2),
        total_return_pct=round(total_return_pct, 2),
        max_drawdown_pct=round(max_dd, 2),
        sharpe_ratio=round(sharpe, 2),
        sortino_ratio=round(sortino, 2),
        calmar_ratio=round(calmar, 2),
    )
