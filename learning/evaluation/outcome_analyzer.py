"""Phân tích outcome của setup retest theo MFE/MAE, thời gian và net-R."""

from __future__ import annotations

from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from learning.backtest import CostModel, _cost_for_row
from learning.storage.data_quality import timeframe_to_milliseconds
from learning.execution.simulator import effective_slippage_bps
from learning.execution.partial_exit import remainder_costs_enabled


NO_FILL_STATUSES = {"NO_FILL_EXPIRED", "NO_CONFIRMATION_EXPIRED"}
FILLED_STATUSES = {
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
PARTIAL_STATUSES = {
    "SL_AFTER_PARTIAL",
    "BREAKEVEN_AFTER_PARTIAL",
    "TIME_STOP_AFTER_PARTIAL",
    "OPEN_EXPIRED_PARTIAL",
}


def _number(value, default: float = 0.0) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if np.isfinite(result) else default


def _timeframe_hours(value: object) -> float:
    try:
        return timeframe_to_milliseconds(str(value)) / 3_600_000.0
    except (TypeError, ValueError):
        return 0.25


def _score_band(value: object) -> str:
    score = _number(value)
    if score >= 85:
        return "85+"
    if score >= 75:
        return "75-84"
    if score >= 65:
        return "65-74"
    return "<65"


def enrich_plan_outcomes(
    plan_frame: pd.DataFrame, cost_model: CostModel
) -> pd.DataFrame:
    """Thêm risk/MFE/MAE/time/cost theo R mà không sửa frame đầu vào."""
    if plan_frame.empty:
        return plan_frame.copy()
    frame = plan_frame.copy()
    frame["status_family"] = frame["plan_status"].map(
        lambda value: (
            "TP"
            if value == "TP1"
            else "SL"
            if value in {"SL", "SL_CONSERVATIVE", "SL_AFTER_PARTIAL"}
            else "TIME_STOP"
            if str(value).startswith("TIME_STOP")
            else "BREAKEVEN"
            if str(value).startswith("BREAKEVEN")
            else "OPEN_EXPIRED"
            if str(value).startswith("OPEN_EXPIRED")
            else "NO_FILL"
            if value in NO_FILL_STATUSES
            else str(value)
        )
    )
    frame["filled"] = frame["plan_status"].isin(FILLED_STATUSES)
    frame["partial_taken"] = frame["plan_status"].isin(PARTIAL_STATUSES)
    if "partial_time_ms" in frame:
        # A TP1 may finish a previously reduced position.
        frame["partial_taken"] |= frame["partial_time_ms"].notna()
    frame["score_band"] = frame.get(
        "setup_score", pd.Series(0.0, index=frame.index, dtype=float)
    ).map(
        _score_band
    )

    risk_pct: List[float] = []
    target_r: List[float] = []
    wait_bars: List[float] = []
    holding_bars: List[float] = []
    cost_r: List[float] = []
    funding_source: List[str] = []
    for _, row in frame.iterrows():
        entry = _number(row.get("actual_entry_price")) or _number(row.get("entry_price"))
        stop = _number(row.get("stop_loss"))
        target = _number(row.get("take_profit_1"))
        risk = abs(entry - stop)
        risk_percent = risk / entry * 100.0 if entry > 0 else 0.0
        risk_pct.append(risk_percent)
        target_r.append(abs(target - entry) / risk if risk > 0 and target > 0 else 0.0)

        bar_hours = _timeframe_hours(row.get("timeframe"))
        event_ms = _number(row.get("event_time_ms"), np.nan)
        fill_ms = _number(row.get("fill_time_ms"), np.nan)
        outcome_ms = _number(row.get("outcome_time_ms"), np.nan)
        stored_wait = _number(row.get("wait_bars"), np.nan)
        stored_hold = _number(row.get("holding_bars"), np.nan)
        wait_bars.append(
            stored_wait
            if np.isfinite(stored_wait)
            else max(0.0, (fill_ms - event_ms) / 3_600_000.0 / bar_hours)
            if np.isfinite(event_ms) and np.isfinite(fill_ms) and bar_hours > 0
            else np.nan
        )
        hold = (
            stored_hold
            if np.isfinite(stored_hold)
            else max(1.0, (outcome_ms - fill_ms) / 3_600_000.0 / bar_hours + 1.0)
            if np.isfinite(fill_ms) and np.isfinite(outcome_ms) and bar_hours > 0
            else np.nan
        )
        holding_bars.append(hold)
        holding_hours = hold * bar_hours if np.isfinite(hold) else bar_hours
        wave = (row.get("strategy_type") == "WAVE"
                and row.get("execution_model") != "bid-ask-single-entry-v1")
        costs = cost_model
        if wave:
            costs = CostModel(cost_model.fee_bps_per_side,
                              effective_slippage_bps(cost_model.slippage_bps_per_side,
                                                     row.get("spread_bps_at_signal")),
                              cost_model.funding_bps_per_8h)
        cost_pct = _cost_for_row(
            costs,
            row,
            side=str(row.get("side") or ""),
            holding_hours=holding_hours,
            entry_time_field="fill_time_ms",
            exit_time_field="funding_exit_time_ms",
        )
        fraction = _number(row.get("partial_fraction_used"))
        partial = _number(row.get("partial_time_ms"), np.nan)
        if (wave and 0 < fraction < 1 and np.isfinite(partial) and np.isfinite(fill_ms)
                and remainder_costs_enabled()):
            prefix = row.copy()
            end = partial + bar_hours * 3_600_000
            prefix["funding_exit_time_ms"] = end
            measured = pd.notna(row.get("realized_funding_rate_sum_long"))
            prefix["realized_funding_rate_sum_long"] = row.get("funding_before_partial") if measured else None
            if not measured or pd.notna(prefix["realized_funding_rate_sum_long"]):
                early = _cost_for_row(costs, prefix, side=str(row.get("side") or ""),
                                      holding_hours=max(0., end-fill_ms)/3_600_000,
                                      entry_time_field="fill_time_ms", exit_time_field="funding_exit_time_ms")
                cost_pct += fraction * (early - cost_pct)
        cost_r.append(cost_pct / risk_percent if risk_percent > 0 else 0.0)
        funding_source.append(
            "realized_settlements"
            if np.isfinite(_number(row.get("realized_funding_rate_sum_long"), np.nan))
            else "signal_snapshot_estimate"
            if np.isfinite(_number(row.get("funding_rate"), np.nan))
            else "flat_fallback"
        )

    frame["risk_pct"] = risk_pct
    frame["target_r"] = target_r
    frame["wait_bars"] = wait_bars
    frame["holding_bars"] = holding_bars
    # Ép numeric trước fillna để không phụ thuộc silent downcast của pandas
    # (đã bị deprecate và từng tạo hàng loạt FutureWarning trên terminal).
    mfe_pct = pd.to_numeric(
        frame.get("mfe_pct", pd.Series(0.0, index=frame.index, dtype=float)),
        errors="coerce",
    ).fillna(0.0)
    mae_pct = pd.to_numeric(
        frame.get("mae_pct", pd.Series(0.0, index=frame.index, dtype=float)),
        errors="coerce",
    ).fillna(0.0)
    plan_r = pd.to_numeric(
        frame.get(
            "plan_r_multiple", pd.Series(0.0, index=frame.index, dtype=float)
        ),
        errors="coerce",
    ).fillna(0.0)
    frame["mfe_r"] = np.where(
        frame["risk_pct"] > 0,
        mfe_pct.clip(lower=0.0) / frame["risk_pct"],
        0.0,
    )
    frame["mae_r"] = np.where(
        frame["risk_pct"] > 0,
        -mae_pct.clip(upper=0.0) / frame["risk_pct"],
        0.0,
    )
    frame["cost_r"] = cost_r
    # Cho biết chi phí funding của từng dòng lấy từ đâu, để kiểm tra độ phủ
    # backfill funding trước khi tin vào net_r.
    frame["funding_source"] = funding_source
    frame["net_r"] = plan_r - frame["cost_r"]
    return frame


def _safe_stat(values: pd.Series, operation: str) -> Optional[float]:
    clean = pd.to_numeric(values, errors="coerce").dropna()
    if clean.empty:
        return None
    if operation == "median":
        return float(clean.median())
    if operation == "mean":
        return float(clean.mean())
    if operation == "p75":
        return float(clean.quantile(0.75))
    raise ValueError(operation)


def _segment_metrics(frame: pd.DataFrame) -> Dict[str, object]:
    if frame.empty:
        return {"plans": 0, "filled": 0}
    filled = frame.loc[frame["filled"]]
    positive = filled.loc[filled["net_r"] > 0, "net_r"].sum()
    negative = -filled.loc[filled["net_r"] < 0, "net_r"].sum()
    tp_count = int((filled["plan_status"] == "TP1").sum())
    tp_rate = tp_count / len(filled) if len(filled) else 0.0
    average_cost_r = float(filled["cost_r"].mean()) if len(filled) else 0.0
    break_even_rr = (
        (1.0 - tp_rate + average_cost_r) / tp_rate if tp_rate > 0 else None
    )
    return {
        "plans": int(len(frame)),
        "filled": int(len(filled)),
        "fill_rate": float(frame["filled"].mean()),
        "tp1_rate_after_fill": float(tp_rate),
        "positive_net_rate": float((filled["net_r"] > 0).mean()) if len(filled) else 0.0,
        "partial_rate_after_fill": float(filled["partial_taken"].mean()) if len(filled) else 0.0,
        "average_net_r": _safe_stat(filled["net_r"], "mean"),
        "median_net_r": _safe_stat(filled["net_r"], "median"),
        "profit_factor_r": (
            float(positive / negative)
            if negative > 0
            else (float("inf") if positive > 0 else 0.0)
        ),
        "median_mfe_r": _safe_stat(filled["mfe_r"], "median"),
        "p75_mfe_r": _safe_stat(filled["mfe_r"], "p75"),
        "median_mae_r": _safe_stat(filled["mae_r"], "median"),
        "median_wait_bars": _safe_stat(filled["wait_bars"], "median"),
        "median_holding_bars": _safe_stat(filled["holding_bars"], "median"),
        "average_cost_r": average_cost_r,
        "break_even_full_tp_rr": (
            float(break_even_rr) if break_even_rr is not None else None
        ),
    }


def _group_report(
    frame: pd.DataFrame, column: str, min_group_trades: int
) -> Dict[str, Dict[str, object]]:
    output: Dict[str, Dict[str, object]] = {}
    if column not in frame.columns:
        return output
    for key, group in frame.groupby(column, dropna=False, sort=True):
        if int(group["filled"].sum()) < min_group_trades:
            continue
        output[str(key)] = _segment_metrics(group)
    return output


def _diagnostics(frame: pd.DataFrame, minimum_sample: int) -> List[str]:
    filled = frame.loc[frame["filled"]]
    notes: List[str] = []
    if len(filled) < minimum_sample:
        notes.append(
            f"Chỉ có {len(filled)} lệnh đã fill; cần ít nhất {minimum_sample} trước khi tự động đổi tham số."
        )
        return notes

    losing = filled.loc[filled["net_r"] <= 0]
    loser_mfe = _safe_stat(losing["mfe_r"], "median")
    loser_hold = _safe_stat(losing["holding_bars"], "median")
    winner_hold = _safe_stat(filled.loc[filled["net_r"] > 0, "holding_bars"], "median")
    if loser_mfe is not None and loser_mfe >= 0.5:
        notes.append(
            "Nhiều lệnh thua từng đạt ít nhất khoảng 0.5R: nên kiểm định partial-TP và bảo vệ phần còn lại."
        )
    if (
        loser_hold is not None
        and winner_hold is not None
        and loser_hold > winner_hold * 1.5
    ):
        notes.append(
            "Lệnh thua tồn tại lâu hơn rõ rệt lệnh thắng: time-stop có khả năng giảm tail-loss."
        )
    no_fill_rate = float((frame["status_family"] == "NO_FILL").mean())
    if no_fill_rate >= 0.5:
        notes.append(
            "Hơn nửa setup không fill/xác nhận: entry zone hoặc expiry đang quá chặt."
        )
    tp_rate = float((filled["plan_status"] == "TP1").mean())
    if tp_rate < 0.3:
        notes.append(
            "Full-TP dưới 30%: không tăng số lệnh; cần kiểm định target gần hơn hoặc setup-confirmation mạnh hơn."
        )
    if not notes:
        notes.append("Chưa có một failure mode trội; xem phân nhóm side/symbol/score trước khi chỉnh.")
    return notes


def analyze_plan_outcomes(
    plan_frame: pd.DataFrame,
    cost_model: CostModel,
    *,
    min_group_trades: int = 10,
    minimum_sample: int = 100,
) -> Dict[str, object]:
    """Báo cáo JSON-ready; không tự sửa chiến lược từ một mẫu quá nhỏ."""
    if plan_frame.empty:
        return {
            "data_sufficient": False,
            "minimum_filled_required": int(minimum_sample),
            "overall": {"plans": 0, "filled": 0},
            "status": {},
            "diagnostics": ["Chưa có plan outcome để phân tích."],
        }
    frame = enrich_plan_outcomes(plan_frame, cost_model)
    filled_count = int(frame["filled"].sum())
    return {
        "data_sufficient": filled_count >= minimum_sample,
        "minimum_filled_required": int(minimum_sample),
        "overall": _segment_metrics(frame),
        "status": {
            str(key): int(value)
            for key, value in frame["plan_status"].value_counts().items()
        },
        "by_side": _group_report(frame, "side", min_group_trades),
        "by_symbol": _group_report(frame, "symbol", min_group_trades),
        "by_score_band": _group_report(frame, "score_band", min_group_trades),
        "by_timeframe": _group_report(frame, "timeframe", min_group_trades),
        "by_plan_policy": _group_report(
            frame, "plan_policy_version", min_group_trades
        ),
        "diagnostics": _diagnostics(frame, minimum_sample),
    }
