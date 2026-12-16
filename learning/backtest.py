"""Cost-aware backtest cho xác suất model và kế hoạch retest đã ghi nhận."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Dict, Iterable, Optional, Sequence

import numpy as np
import pandas as pd

from learning.data_quality import timeframe_to_milliseconds


@dataclass(frozen=True)
class CostModel:
    fee_bps_per_side: float = 5.0
    slippage_bps_per_side: float = 2.0
    funding_bps_per_8h: float = 1.0

    @staticmethod
    def _number(value: object) -> Optional[float]:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if np.isfinite(number) else None

    def funding_cost_pct(
        self,
        holding_hours: float,
        *,
        side: Optional[str] = None,
        funding_rate: object = None,
        funding_rate_mean: object = None,
        funding_interval_hours: object = None,
        next_funding_time_ms: object = None,
        entry_time_ms: object = None,
        exit_time_ms: object = None,
        realized_funding_rate_sum_long: object = None,
    ) -> float:
        """Funding có dấu: dương = phía đang xét phải trả, âm = được nhận."""
        normalized_side = str(side or "").upper()
        side_sign = 1.0 if normalized_side == "LONG" else (-1.0 if normalized_side == "SHORT" else 0.0)
        realized = self._number(realized_funding_rate_sum_long)
        if side_sign and realized is not None:
            return side_sign * realized * 100.0

        rate = self._number(funding_rate)
        if side_sign and rate is not None:
            interval = self._number(funding_interval_hours) or 8.0
            mean_rate = self._number(funding_rate_mean)
            mean_rate = rate if mean_rate is None else mean_rate
            next_time = self._number(next_funding_time_ms)
            entry_time = self._number(entry_time_ms)
            exit_time = self._number(exit_time_ms)
            if next_time is not None and entry_time is not None and exit_time is not None:
                interval_ms = max(1.0, interval) * 3_600_000.0
                while next_time < entry_time - 15_000:
                    next_time += interval_ms
                payments = (
                    0.0
                    if next_time > exit_time
                    else float(1 + int((exit_time - next_time) // interval_ms))
                )
            else:
                payments = max(0.0, float(holding_hours)) / max(1.0, interval)
            whole = int(payments)
            fractional = max(0.0, payments - whole)
            if whole:
                long_sum = rate + mean_rate * max(0, whole - 1) + mean_rate * fractional
            else:
                long_sum = rate * fractional
            return side_sign * long_sum * 100.0

        # Dataset cũ không có funding có dấu: giữ fallback bảo thủ như bản
        # trước, tính đây là chi phí thay vì tự giả định được nhận.
        fallback_bps = self.funding_bps_per_8h * max(0.0, holding_hours) / 8.0
        return fallback_bps / 100.0

    def round_trip_cost_pct(self, holding_hours: float, **funding_context: object) -> float:
        trading_cost_pct = (
            2.0 * (self.fee_bps_per_side + self.slippage_bps_per_side) / 100.0
        )
        return trading_cost_pct + self.funding_cost_pct(
            holding_hours, **funding_context
        )


def _row_value(row: pd.Series, name: str) -> object:
    value = row.get(name)
    return value if value is not None and not pd.isna(value) else None


def _cost_for_row(
    cost_model: CostModel,
    row: pd.Series,
    *,
    side: str,
    holding_hours: float,
    entry_time_field: str = "event_time_ms",
    exit_time_field: str = "outcome_time_ms",
) -> float:
    return cost_model.round_trip_cost_pct(
        holding_hours,
        side=side,
        funding_rate=_row_value(row, "funding_rate"),
        funding_rate_mean=_row_value(row, "funding_rate_mean"),
        funding_interval_hours=_row_value(row, "funding_interval_hours"),
        next_funding_time_ms=_row_value(row, "next_funding_time_ms"),
        entry_time_ms=_row_value(row, entry_time_field),
        exit_time_ms=_row_value(row, exit_time_field),
        realized_funding_rate_sum_long=_row_value(
            row, "realized_funding_rate_sum_long"
        ),
    )


@dataclass
class BacktestMetrics:
    trades: int = 0
    wins: int = 0
    losses: int = 0
    win_rate: float = 0.0
    average_net_return_pct: float = 0.0
    median_net_return_pct: float = 0.0
    cumulative_return_pct: float = 0.0
    profit_factor: float = 0.0
    max_drawdown_pct: float = 0.0
    trade_sharpe: float = 0.0

    def to_dict(self) -> Dict[str, float]:
        return asdict(self)


def metrics_from_returns(net_returns_pct: Sequence[float]) -> BacktestMetrics:
    values = np.asarray(list(net_returns_pct), dtype=float)
    values = values[np.isfinite(values)]
    if not len(values):
        return BacktestMetrics()

    decimals = values / 100.0
    equity = np.cumprod(1.0 + decimals)
    peaks = np.maximum.accumulate(np.concatenate(([1.0], equity)))
    equity_with_start = np.concatenate(([1.0], equity))
    drawdowns = equity_with_start / peaks - 1.0
    positive = values[values > 0].sum()
    negative = -values[values < 0].sum()
    std = float(values.std(ddof=1)) if len(values) > 1 else 0.0
    return BacktestMetrics(
        trades=int(len(values)),
        wins=int((values > 0).sum()),
        losses=int((values <= 0).sum()),
        win_rate=float((values > 0).mean()),
        average_net_return_pct=float(values.mean()),
        median_net_return_pct=float(np.median(values)),
        cumulative_return_pct=float((equity[-1] - 1.0) * 100.0),
        profit_factor=float(positive / negative) if negative > 0 else (float("inf") if positive > 0 else 0.0),
        max_drawdown_pct=float(drawdowns.min() * 100.0),
        trade_sharpe=float(values.mean() / std * np.sqrt(len(values))) if std > 0 else 0.0,
    )


# 3 = adds funded-position, settlement-event and active-day counts plus a daily
# portfolio return series (calendar days, flat days included) so verdicts can be
# judged on the capital-limited portfolio instead of on every signal.
PORTFOLIO_METRICS_VERSION = 3
DAY_MS = 86_400_000
# 4 = PAPER_ACCOUNT_MAX_TOTAL_OPEN_RISK_PCT (4) / PAPER_ACCOUNT_RISK_PER_TRADE_PCT (1).
DEFAULT_MAX_OPEN_POSITIONS = 4


def event_portfolio_metrics(
    entry_time_ms: Sequence[float],
    exit_time_ms: Sequence[float],
    net_returns_pct: Sequence[float],
    *,
    max_open_positions: int = DEFAULT_MAX_OPEN_POSITIONS,
    tie_break_keys: Optional[Sequence[object]] = None,
    bootstrap_draws: int = 0,
) -> Dict[str, object]:
    """Equity danh mục theo sự kiện khi các lệnh chồng thời gian.

    Mỗi lệnh được nhận khi vào lệnh nếu còn slot (tối đa ``max_open_positions``
    vị thế mở cùng lúc), chiếm ``1 / max_open_positions`` equity đã realize tại
    thời điểm vào, và chỉ cộng PnL vào equity tại thời điểm thoát. Lệnh thoát
    trước được tính trước, nên drawdown phản ánh thứ tự thoát thật chứ không
    phải thứ tự vào lệnh. Cùng một mốc thời gian: thoát trước rồi mới vào.
    Lệnh vào cùng lúc được xếp theo ``tie_break_keys`` (ví dụ symbol), không
    theo kết quả, để tránh nhìn trước tương lai.

    Từ v3 có thêm ``candidate_signals``, ``accepted_positions``,
    ``settlement_events``, ``calendar_days``, ``active_days``,
    ``settlement_days`` và ``daily_return_mean_pct``. Lợi nhuận ngày tính theo
    ngày UTC từ ngày vào đầu tiên tới ngày thoát cuối, ngày không có quyết toán
    là 0%. ``bootstrap_draws > 0`` thêm ``daily_bootstrap`` (moving-block
    bootstrap trên lợi nhuận ngày của danh mục có vốn).
    """
    entries = np.asarray(list(entry_time_ms), dtype=float)
    exits = np.asarray(list(exit_time_ms), dtype=float)
    net = np.asarray(list(net_returns_pct), dtype=float)
    if not (len(entries) == len(exits) == len(net)):
        raise ValueError("entry/exit/net phải cùng độ dài")
    capacity = max(1, int(max_open_positions))
    fraction = 1.0 / capacity
    keys = list(tie_break_keys) if tie_break_keys is not None else [None] * len(net)
    if len(keys) != len(net):
        raise ValueError("tie_break_keys phải cùng độ dài")

    valid = np.isfinite(entries) & np.isfinite(exits) & np.isfinite(net)
    exits = np.where(valid, np.maximum(exits, entries), exits)
    order = sorted(
        (index for index in range(len(net)) if valid[index]),
        key=lambda index: (entries[index], "" if keys[index] is None else str(keys[index]), index),
    )

    equity = 1.0
    open_positions: list = []  # (exit_ms, stake, net_pct)
    step_returns: list = []
    step_exit_ms: list = []
    accepted_spans: list = []  # (entry_ms, exit_ms)
    accepted = 0
    skipped = 0
    max_concurrent = 0

    def _close_until(limit_ms: float, inclusive: bool) -> None:
        nonlocal equity
        while open_positions:
            exit_ms = min(position[0] for position in open_positions)
            if exit_ms > limit_ms or (exit_ms == limit_ms and not inclusive):
                return
            closing = [position for position in open_positions if position[0] == exit_ms]
            open_positions[:] = [position for position in open_positions if position[0] != exit_ms]
            before = equity
            equity += sum(stake * pct / 100.0 for _, stake, pct in closing)
            step_returns.append((equity / before - 1.0) * 100.0 if before > 0 else 0.0)
            step_exit_ms.append(exit_ms)

    for index in order:
        _close_until(entries[index], inclusive=True)
        if len(open_positions) >= capacity:
            skipped += 1
            continue
        open_positions.append((exits[index], max(equity, 0.0) * fraction, net[index]))
        accepted_spans.append((entries[index], exits[index]))
        accepted += 1
        max_concurrent = max(max_concurrent, len(open_positions))
    _close_until(float("inf"), inclusive=True)

    metrics = metrics_from_returns(step_returns).to_dict()
    daily = portfolio_daily_returns(step_exit_ms, step_returns, accepted_spans)
    result = {
        **metrics,
        "accepted_trades": int(accepted),
        "skipped_by_capacity": int(skipped),
        "max_concurrent_trades": int(max_concurrent),
        "max_open_positions": int(capacity),
        "position_fraction": float(fraction),
        "candidate_trades": int(len(order)),
        "candidate_signals": int(len(order)),
        "accepted_positions": int(accepted),
        "settlement_events": int(len(step_returns)),
        "calendar_days": int(len(daily["returns_pct"])),
        "active_days": int(daily["active_days"]),
        "settlement_days": int(daily["settlement_days"]),
        "daily_return_mean_pct": (
            float(np.mean(daily["returns_pct"])) if daily["returns_pct"] else None
        ),
        "portfolio_metrics_version": PORTFOLIO_METRICS_VERSION,
    }
    if bootstrap_draws:
        from learning.evaluation.robustness import bootstrap_expectancy

        boot = bootstrap_expectancy(daily["returns_pct"], draws=int(bootstrap_draws))
        boot["days"] = boot.pop("trades", len(daily["returns_pct"]))
        boot["estimand"] = "mean_portfolio_daily_return_pct"
        result["daily_bootstrap"] = boot
    return result


def portfolio_daily_returns(
    step_exit_ms: Sequence[float],
    step_returns_pct: Sequence[float],
    accepted_spans: Sequence[tuple],
) -> Dict[str, object]:
    """Lợi nhuận danh mục theo ngày UTC, gồm cả ngày không quyết toán (0%).

    Khoảng ngày chạy từ ngày vào lệnh được nhận đầu tiên tới ngày thoát cuối.
    ``active_days`` là số ngày có ít nhất một vị thế mở; ngày đứng ngoài vẫn
    nằm trong chuỗi, để không đếm ngày có lệnh như toàn bộ thời gian quan sát.
    """
    if not accepted_spans:
        return {"returns_pct": [], "active_days": 0, "settlement_days": 0}
    first_day = int(min(span[0] for span in accepted_spans) // DAY_MS)
    last_day = int(max(span[1] for span in accepted_spans) // DAY_MS)
    if step_exit_ms:
        last_day = max(last_day, int(max(step_exit_ms) // DAY_MS))
    growth = np.ones(last_day - first_day + 1, dtype=float)
    for exit_ms, pct in zip(step_exit_ms, step_returns_pct):
        growth[int(exit_ms // DAY_MS) - first_day] *= 1.0 + float(pct) / 100.0
    active = set()
    for entry_ms, exit_ms in accepted_spans:
        active.update(range(int(entry_ms // DAY_MS), int(exit_ms // DAY_MS) + 1))
    return {
        "returns_pct": [float(value) for value in (growth - 1.0) * 100.0],
        "active_days": len(active),
        "settlement_days": len({int(ms // DAY_MS) for ms in step_exit_ms}),
    }


R_DRAWDOWN_VERSION = 2


def event_drawdown_r(
    frame: pd.DataFrame,
    value_column: str,
    *,
    exit_time_column: str = "outcome_time_ms",
    fallback_time_column: str = "event_time_ms",
) -> float:
    """Drawdown theo R khi mỗi plan rủi ro 1R và R được ghi nhận lúc thoát.

    Mỗi plan được cộng R của nó vào đường vốn tại thời điểm thoát
    (``outcome_time_ms``; thiếu thì dùng thời điểm tín hiệu). Các plan thoát
    cùng lúc được cộng chung một bước. Không lấy trung bình theo mốc tín hiệu,
    vì các lệnh chồng thời gian cùng chịu lỗ trên một tài khoản.
    """
    if frame.empty or value_column not in frame.columns:
        return 0.0
    values = pd.to_numeric(frame[value_column], errors="coerce")
    if exit_time_column in frame.columns:
        times = pd.to_numeric(frame[exit_time_column], errors="coerce")
    else:
        times = pd.Series(np.nan, index=frame.index, dtype=float)
    if fallback_time_column in frame.columns:
        times = times.fillna(pd.to_numeric(frame[fallback_time_column], errors="coerce"))
    data = pd.DataFrame({"time": times, "value": values}).dropna()
    if data.empty:
        return 0.0
    steps = data.groupby("time", sort=True)["value"].sum().to_numpy(dtype=float)
    curve = np.concatenate(([0.0], np.cumsum(steps)))
    return float((curve - np.maximum.accumulate(curve)).min())


def evaluate_probability_signals(
    frame: pd.DataFrame,
    probabilities: Iterable[float],
    *,
    long_threshold: float,
    short_threshold: float,
    cost_model: CostModel,
    horizon_hours: float,
    max_open_positions: int = DEFAULT_MAX_OPEN_POSITIONS,
    robustness_draws: int = 0,
) -> Dict[str, object]:
    """Đánh giá P(up) bằng outcome point-in-time, sau toàn bộ chi phí.

    ``robustness_draws > 0`` thêm khóa ``robustness`` (Monte Carlo thứ tự lệnh
    và bootstrap expectancy, chỉ tham khảo, không gate).

    Khi triple barrier chạm sớm, ``realized_return_pct`` là lợi nhuận tại
    barrier và ``holding_hours`` là thời gian giữ thật. Chỉ dùng horizon
    return/holding cố định làm fallback cho dataset cũ.
    """
    if len(frame) == 0:
        empty = BacktestMetrics().to_dict()
        return {
            "metrics": empty,
            "portfolio_metrics": {**empty, "portfolio_metrics_version": PORTFOLIO_METRICS_VERSION},
            "coverage": 0.0,
            "direction_accuracy": 0.0,
        }
    probability = np.asarray(list(probabilities), dtype=float)
    if len(probability) != len(frame):
        raise ValueError("Số probability không khớp số sample")
    side = np.where(probability >= long_threshold, 1, np.where(probability <= short_threshold, -1, 0))
    selected = side != 0
    selected_frame = frame.loc[selected]
    return_column = (
        "realized_return_pct"
        if "realized_return_pct" in selected_frame.columns
        else "future_return_pct"
    )
    gross = side[selected] * selected_frame[return_column].to_numpy(dtype=float)
    ambiguous = np.zeros(len(selected_frame), dtype=bool)
    if "ambiguous_loss_pct" in selected_frame.columns:
        # Both barriers in one bar: the stop is assumed first for either side.
        loss = selected_frame["ambiguous_loss_pct"].to_numpy(dtype=float)
        ambiguous = np.isfinite(loss)
        gross = np.where(ambiguous, -np.abs(np.nan_to_num(loss)), gross)
    holding = (
        selected_frame["holding_hours"].to_numpy(dtype=float)
        if "holding_hours" in selected_frame.columns
        else np.full(len(selected_frame), float(horizon_hours))
    )
    costs = np.array([
        _cost_for_row(
            cost_model,
            row,
            side="LONG" if direction > 0 else "SHORT",
            holding_hours=float(hours),
        )
        for (_, row), direction, hours in zip(selected_frame.iterrows(), side[selected], holding)
    ], dtype=float)
    net = gross - costs
    labels = selected_frame["label"].to_numpy(dtype=int)
    predicted_label = (side[selected] > 0).astype(int)
    metrics = metrics_from_returns(net)
    if "event_time_ms" in selected_frame.columns and len(selected_frame):
        # Các lệnh có thể chồng thời gian (cùng mốc hoặc lệnh trước chưa thoát).
        # Equity danh mục realize theo thứ tự thoát, có trần số vị thế mở.
        entry_ms = selected_frame["event_time_ms"].to_numpy(dtype=float)
        portfolio_metrics = event_portfolio_metrics(
            entry_ms,
            entry_ms + holding * 3_600_000.0,
            net,
            max_open_positions=max_open_positions,
            tie_break_keys=(
                selected_frame["symbol"].tolist()
                if "symbol" in selected_frame.columns
                else None
            ),
            bootstrap_draws=int(robustness_draws),
        )
    else:
        portfolio_metrics = {
            **metrics_from_returns(net).to_dict(),
            "portfolio_metrics_version": 1,
        }
    result = {
        "metrics": metrics.to_dict(),
        "portfolio_metrics": portfolio_metrics,
        "coverage": float(selected.mean()),
        "direction_accuracy": (
            float((predicted_label[~ambiguous] == labels[~ambiguous]).mean())
            if (~ambiguous).any() else 0.0
        ),
        "ambiguous_trades": int(ambiguous.sum()),
        "long_trades": int((side[selected] > 0).sum()),
        "short_trades": int((side[selected] < 0).sum()),
    }
    if robustness_draws:
        from learning.evaluation.robustness import robustness_report

        order = (
            np.argsort(selected_frame["event_time_ms"].to_numpy(), kind="stable")
            if "event_time_ms" in selected_frame.columns
            else np.arange(len(net))
        )
        result["robustness"] = robustness_report(net[order], draws=int(robustness_draws))
    return result


def evaluate_retest_plans(plan_frame: pd.DataFrame, cost_model: CostModel) -> Dict[str, object]:
    if plan_frame.empty:
        return {
            "plans": 0,
            "fill_rate": 0.0,
            "tp1_rate_after_fill": 0.0,
            "average_r_after_fill": 0.0,
            "status": {},
        }
    statuses = plan_frame["plan_status"].value_counts().to_dict()
    valid_filled_statuses = {
        "TP1",
        "SL",
        "SL_CONSERVATIVE",
        "SL_AFTER_PARTIAL",
        "BREAKEVEN",
        "BREAKEVEN_AFTER_PARTIAL",
        "TIME_STOP",
        "TIME_STOP_AFTER_PARTIAL",
        "OPEN_EXPIRED",
        "OPEN_EXPIRED_PARTIAL",
    }
    filled = plan_frame["plan_status"].isin(valid_filled_statuses)
    filled_frame = plan_frame.loc[filled]
    r_values = filled_frame["plan_r_multiple"].fillna(0.0).to_numpy(dtype=float)
    cost_r = []
    for _, row in filled_frame.iterrows():
        entry = float(row.get("actual_entry_price") or row.get("entry_price") or 0.0)
        stop = float(row.get("stop_loss") or 0.0)
        risk_pct = abs(entry - stop) / entry * 100.0 if entry > 0 else 0.0
        try:
            interval_hours = timeframe_to_milliseconds(str(row["timeframe"])) / 3_600_000
        except (TypeError, ValueError):
            interval_hours = 1.0
        holding_bars = row.get("holding_bars")
        if pd.notna(holding_bars):
            holding_hours = max(interval_hours, float(holding_bars) * interval_hours)
        else:
            fill_ms, outcome_ms = row.get("fill_time_ms"), row.get("outcome_time_ms")
            holding_hours = interval_hours
            if pd.notna(fill_ms) and pd.notna(outcome_ms):
                holding_hours = max(
                    interval_hours,
                    (float(outcome_ms) - float(fill_ms)) / 3_600_000 + interval_hours,
                )
        cost_pct = _cost_for_row(
            cost_model,
            row,
            side=str(row.get("side") or ""),
            holding_hours=holding_hours,
            entry_time_field="fill_time_ms",
            exit_time_field="funding_exit_time_ms",
        )
        cost_r.append(cost_pct / risk_pct if risk_pct > 0 else 0.0)
    r_net = r_values - np.asarray(cost_r, dtype=float)
    return {
        "plans": int(len(plan_frame)),
        "fill_rate": float(filled.mean()),
        "tp1_rate_after_fill": float((filled_frame["plan_status"] == "TP1").mean()) if len(filled_frame) else 0.0,
        "average_r_after_fill": float(r_net.mean()) if len(r_net) else 0.0,
        "profit_factor_r": metrics_from_returns(r_net).profit_factor,
        "status": {str(key): int(value) for key, value in statuses.items()},
    }


class EventDrivenBacktester:
    """Mô phỏng một symbol: signal ở nến đóng, entry tại open nến kế tiếp."""

    def __init__(
        self,
        *,
        cost_model: Optional[CostModel] = None,
        long_threshold: float = 0.58,
        short_threshold: float = 0.42,
        stop_atr: float = 1.5,
        take_profit_r: float = 1.5,
        horizon_bars: int = 12,
        timeframe_hours: float = 1.0,
    ):
        self.cost_model = cost_model or CostModel()
        self.long_threshold = long_threshold
        self.short_threshold = short_threshold
        self.stop_atr = stop_atr
        self.take_profit_r = take_profit_r
        self.horizon_bars = horizon_bars
        self.timeframe_hours = timeframe_hours

    def run(self, frame: pd.DataFrame, probability_column: str = "probability") -> Dict[str, object]:
        required = {"open", "high", "low", "close", "atr", probability_column}
        missing = required - set(frame.columns)
        if missing:
            raise ValueError(f"Backtest frame thiếu cột: {sorted(missing)}")
        trades = []
        i = 0
        while i < len(frame) - 1:
            proba = float(frame.iloc[i][probability_column])
            side = 1 if proba >= self.long_threshold else (-1 if proba <= self.short_threshold else 0)
            if not side:
                i += 1
                continue
            next_i = i + 1
            entry = float(frame.iloc[next_i]["open"])
            atr = float(frame.iloc[i]["atr"])
            if entry <= 0 or atr <= 0:
                i += 1
                continue
            risk = atr * self.stop_atr
            stop = entry - side * risk
            target = entry + side * risk * self.take_profit_r
            exit_price = float(frame.iloc[min(next_i + self.horizon_bars - 1, len(frame) - 1)]["close"])
            outcome = "EXPIRED"
            exit_i = min(next_i + self.horizon_bars - 1, len(frame) - 1)
            for j in range(next_i, min(next_i + self.horizon_bars, len(frame))):
                high, low = float(frame.iloc[j]["high"]), float(frame.iloc[j]["low"])
                hit_stop = low <= stop if side > 0 else high >= stop
                hit_target = high >= target if side > 0 else low <= target
                if hit_stop:  # cùng nến chạm cả hai -> SL bảo thủ
                    # A bar that opens beyond the stop fills at its open.
                    bar_open = float(frame.iloc[j]["open"])
                    stop_fill = min(stop, bar_open) if side > 0 else max(stop, bar_open)
                    exit_price, outcome, exit_i = stop_fill, "SL_CONSERVATIVE" if hit_target else "SL", j
                    break
                if hit_target:
                    exit_price, outcome, exit_i = target, "TP", j
                    break
            gross_pct = side * (exit_price / entry - 1.0) * 100.0
            holding_hours = (exit_i - next_i + 1) * self.timeframe_hours
            signal_row = frame.iloc[i]
            entry_time_ms = None
            exit_time_ms = None
            try:
                entry_time_ms = int(pd.Timestamp(frame.index[next_i]).timestamp() * 1000)
                exit_time_ms = int(pd.Timestamp(frame.index[exit_i]).timestamp() * 1000)
            except (TypeError, ValueError, OverflowError):
                pass
            funding_context = {
                "side": "LONG" if side > 0 else "SHORT",
                "funding_rate": _row_value(signal_row, "funding_rate"),
                "funding_rate_mean": _row_value(signal_row, "funding_rate_mean"),
                "funding_interval_hours": _row_value(signal_row, "funding_interval_hours"),
                "next_funding_time_ms": _row_value(signal_row, "next_funding_time_ms"),
                "entry_time_ms": entry_time_ms,
                "exit_time_ms": exit_time_ms,
                "realized_funding_rate_sum_long": _row_value(
                    signal_row, "realized_funding_rate_sum_long"
                ),
            }
            total_cost_pct = self.cost_model.round_trip_cost_pct(
                holding_hours, **funding_context
            )
            net_pct = gross_pct - total_cost_pct
            trades.append({
                "signal_index": i,
                "entry_index": next_i,
                "exit_index": exit_i,
                "side": "LONG" if side > 0 else "SHORT",
                "outcome": outcome,
                "gross_return_pct": gross_pct,
                "total_cost_pct": total_cost_pct,
                "net_return_pct": net_pct,
            })
            i = exit_i + 1  # một vị thế tại một thời điểm cho cùng symbol
        trades_frame = pd.DataFrame.from_records(trades)
        returns = trades_frame["net_return_pct"] if not trades_frame.empty else []
        return {"metrics": metrics_from_returns(returns).to_dict(), "trades": trades_frame}
