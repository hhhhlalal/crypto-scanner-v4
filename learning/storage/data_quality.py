"""Chuẩn hóa OHLCV point-in-time; tuyệt đối không dùng nến chưa đóng."""

from __future__ import annotations

import re
import time
from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd


_TIMEFRAME_RE = re.compile(r"^(\d+)([mhdw])$", re.IGNORECASE)
_UNIT_MS = {"m": 60_000, "h": 3_600_000, "d": 86_400_000, "w": 604_800_000}
_MONDAY_EPOCH_OFFSET_MS = 4 * 86_400_000


def timeframe_to_milliseconds(timeframe: str) -> int:
    if not isinstance(timeframe, str):
        raise ValueError(f"Timeframe chưa được hỗ trợ: {timeframe!r}")
    match = _TIMEFRAME_RE.fullmatch(timeframe.strip())
    if not match:
        raise ValueError(f"Timeframe chưa được hỗ trợ: {timeframe!r}")
    amount, unit = int(match.group(1)), match.group(2).lower()
    if amount <= 0:
        raise ValueError(f"Timeframe phải lớn hơn 0: {timeframe!r}")
    return amount * _UNIT_MS[unit]


def timestamp_to_milliseconds(value) -> int:
    """Đổi timestamp sang epoch-ms bằng số nguyên, không đi qua float."""
    ts = pd.Timestamp(value)
    if pd.isna(ts):
        raise ValueError(f"Timestamp không hợp lệ: {value!r}")
    if ts.tzinfo is None:
        ts = ts.tz_localize("UTC")
    else:
        ts = ts.tz_convert("UTC")
    epoch = pd.Timestamp("1970-01-01", tz="UTC")
    return int((ts - epoch) // pd.Timedelta(milliseconds=1))


def _index_to_epoch_ms(index: pd.DatetimeIndex) -> np.ndarray:
    """Đổi DatetimeIndex sang epoch-ms đúng với mọi resolution pandas.

    Không dùng ``.asi8 // 1_000_000``: ``asi8`` mang đơn vị resolution nội
    bộ của mảng, vì vậy phép chia cố định có thể sai âm thầm trên pandas 3.x.
    """
    if not isinstance(index, pd.DatetimeIndex):
        raise TypeError("index phải là pandas.DatetimeIndex")
    normalized = index.tz_localize("UTC") if index.tz is None else index.tz_convert("UTC")
    epoch = pd.Timestamp("1970-01-01", tz="UTC")
    values = ((normalized - epoch) // pd.Timedelta(milliseconds=1)).to_numpy()
    return np.asarray(values, dtype=np.int64)


def _alignment_anchor_ms(timeframe: str) -> int:
    # Binance/CCXT dùng UTC boundaries. Weekly candle bắt đầu thứ Hai,
    # trong khi Unix epoch 1970-01-01 là thứ Năm.
    return _MONDAY_EPOCH_OFFSET_MS if timeframe.strip().lower().endswith("w") else 0


def has_contiguous_intervals(
    index: pd.DatetimeIndex,
    timeframe: str,
    *,
    tolerance_ms: int = 1,
) -> bool:
    """Fast-path cho bootstrap: toàn bộ cửa sổ phải cách nhau đúng 1 nến."""
    if not isinstance(index, pd.DatetimeIndex) or index.empty:
        return False
    if len(index) == 1:
        return True
    interval_ms = timeframe_to_milliseconds(timeframe)
    diffs = np.diff(_index_to_epoch_ms(index))
    return bool(np.all(np.abs(diffs - interval_ms) <= max(0, tolerance_ms)))


@dataclass
class DataQualityReport:
    input_rows: int
    min_rows_required: int = 1
    output_rows: int = 0
    dropped_open_candles: int = 0
    dropped_duplicates: int = 0
    duplicate_conflict_groups: int = 0
    dropped_invalid_timestamps: int = 0
    dropped_invalid_rows: int = 0
    zero_volume_rows: int = 0
    missing_intervals: int = 0
    largest_gap_intervals: int = 0
    missing_ratio: float = 0.0
    misaligned_timestamps: int = 0
    misaligned_intervals: int = 0
    insufficient_rows: bool = False
    stale: bool = False
    as_of_ms: Optional[int] = None
    last_close_ms: Optional[int] = None
    clock_skew_ms: Optional[int] = None
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    @property
    def valid(self) -> bool:
        return bool(
            self.output_rows >= self.min_rows_required
            and not self.insufficient_rows
            and not self.stale
            and not self.errors
        )

    @property
    def issues(self) -> List[str]:
        return [*self.errors, *self.warnings]

    def to_dict(self) -> Dict[str, object]:
        payload = asdict(self)
        payload["valid"] = self.valid
        return payload


def sanitize_closed_ohlcv(
    df: Optional[pd.DataFrame],
    timeframe: str,
    *,
    now_ms: Optional[int] = None,
    grace_ms: int = 2_000,
    min_rows: int = 1,
    stale_after_intervals: int = 3,
    check_staleness: bool = True,
    max_missing_ratio: Optional[float] = None,
    max_gap_intervals: Optional[int] = None,
    alignment_tolerance_ms: int = 1,
    require_datetime_index: bool = True,
    clock_skew_ms: Optional[int] = None,
) -> Tuple[Optional[pd.DataFrame], DataQualityReport]:
    """Làm sạch frame, kiểm tra continuity và loại nến đang chạy.

    Timestamp OHLCV phải là thời điểm MỞ nến. Một hàng chỉ được dùng khi
    ``open_time + timeframe <= as_of - grace``. ``now_ms`` nên là cùng một
    exchange-server cutoff cho toàn bộ symbol/timeframe trong một scan cycle.

    ``check_staleness=False`` dành cho historical point-in-time; không còn
    cần mẹo đặt ``stale_after_intervals`` thành một số khổng lồ.
    """
    interval_ms = timeframe_to_milliseconds(timeframe)
    if grace_ms < 0:
        raise ValueError("grace_ms phải >= 0")
    if min_rows < 1:
        raise ValueError("min_rows phải >= 1")
    if stale_after_intervals < 1:
        raise ValueError("stale_after_intervals phải >= 1")
    if alignment_tolerance_ms < 0:
        raise ValueError("alignment_tolerance_ms phải >= 0")
    if max_missing_ratio is not None and not 0.0 <= max_missing_ratio <= 1.0:
        raise ValueError("max_missing_ratio phải nằm trong [0, 1]")
    if max_gap_intervals is not None and max_gap_intervals < 0:
        raise ValueError("max_gap_intervals phải >= 0")

    current_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    report = DataQualityReport(
        input_rows=0 if df is None else len(df),
        min_rows_required=int(min_rows),
        as_of_ms=current_ms,
        clock_skew_ms=None if clock_skew_ms is None else int(clock_skew_ms),
    )
    if df is None or df.empty:
        report.insufficient_rows = True
        report.errors.append("empty_frame")
        return None, report

    required = ["open", "high", "low", "close", "volume"]
    missing_columns = [column for column in required if column not in df.columns]
    if missing_columns:
        report.errors.append("missing_required_columns:" + ",".join(missing_columns))
        return None, report

    if require_datetime_index and not isinstance(df.index, pd.DatetimeIndex):
        report.errors.append("index_must_be_datetime")
        return None, report

    clean = df.copy()
    converted_index = pd.to_datetime(clean.index, utc=True, errors="coerce")
    invalid_timestamp_mask = converted_index.isna()
    report.dropped_invalid_timestamps = int(invalid_timestamp_mask.sum())
    clean.index = converted_index
    clean = clean.loc[~invalid_timestamp_mask].sort_index()
    if report.dropped_invalid_timestamps:
        report.warnings.append(
            f"invalid_timestamps:{report.dropped_invalid_timestamps}"
        )

    duplicate_mask = clean.index.duplicated(keep=False)
    if duplicate_mask.any():
        duplicate_rows = clean.loc[duplicate_mask, required]
        conflicts = duplicate_rows.groupby(level=0, sort=False).nunique(dropna=False)
        report.duplicate_conflict_groups = int((conflicts > 1).any(axis=1).sum())
        if report.duplicate_conflict_groups:
            report.errors.append(
                f"duplicate_conflicts:{report.duplicate_conflict_groups}"
            )
    before = len(clean)
    clean = clean.loc[~clean.index.duplicated(keep="last")]
    report.dropped_duplicates = before - len(clean)

    for column in required:
        clean[column] = pd.to_numeric(clean[column], errors="coerce")
    clean.replace([np.inf, -np.inf], np.nan, inplace=True)

    valid_rows = clean[required].notna().all(axis=1)
    valid_rows &= (clean[["open", "high", "low", "close"]] > 0).all(axis=1)
    valid_rows &= clean["volume"] >= 0
    valid_rows &= clean["high"] >= clean[["open", "close", "low"]].max(axis=1)
    valid_rows &= clean["low"] <= clean[["open", "close", "high"]].min(axis=1)
    report.dropped_invalid_rows = int((~valid_rows).sum())
    clean = clean.loc[valid_rows]
    report.zero_volume_rows = int((clean["volume"] == 0).sum())
    if report.zero_volume_rows:
        report.warnings.append(f"zero_volume_rows:{report.zero_volume_rows}")

    if not clean.empty:
        open_ms = _index_to_epoch_ms(clean.index)
        closed_mask = open_ms + interval_ms <= current_ms - grace_ms
        report.dropped_open_candles = int((~closed_mask).sum())
        clean = clean.loc[closed_mask]

    if not clean.empty:
        open_ms = _index_to_epoch_ms(clean.index)
        anchor_ms = _alignment_anchor_ms(timeframe)
        remainder = np.mod(open_ms - anchor_ms, interval_ms)
        aligned_timestamp = (remainder <= alignment_tolerance_ms) | (
            interval_ms - remainder <= alignment_tolerance_ms
        )
        report.misaligned_timestamps = int((~aligned_timestamp).sum())
        if report.misaligned_timestamps:
            report.errors.append(
                f"misaligned_timestamps:{report.misaligned_timestamps}"
            )

    if len(clean) >= 2:
        diffs = np.diff(_index_to_epoch_ms(clean.index))
        nearest_multiples = np.rint(diffs / interval_ms).astype(np.int64)
        interval_error = np.abs(diffs - nearest_multiples * interval_ms)
        aligned_intervals = (nearest_multiples >= 1) & (
            interval_error <= alignment_tolerance_ms
        )
        report.misaligned_intervals = int((~aligned_intervals).sum())
        missing_by_gap = np.where(
            aligned_intervals, np.maximum(nearest_multiples - 1, 0), 0
        )
        report.missing_intervals = int(missing_by_gap.sum())
        report.largest_gap_intervals = int(missing_by_gap.max(initial=0))
        expected_rows = len(clean) + report.missing_intervals
        report.missing_ratio = (
            report.missing_intervals / expected_rows if expected_rows else 0.0
        )
        if report.misaligned_intervals:
            report.errors.append(
                f"misaligned_intervals:{report.misaligned_intervals}"
            )
        if report.missing_intervals:
            report.warnings.append(f"missing_intervals:{report.missing_intervals}")
        if max_gap_intervals is not None and report.largest_gap_intervals > max_gap_intervals:
            report.errors.append(
                f"largest_gap:{report.largest_gap_intervals}>{max_gap_intervals}"
            )
        if max_missing_ratio is not None and report.missing_ratio > max_missing_ratio:
            report.errors.append(
                f"missing_ratio:{report.missing_ratio:.6f}>{max_missing_ratio:.6f}"
            )

    if not clean.empty:
        report.last_close_ms = timestamp_to_milliseconds(clean.index[-1]) + interval_ms
        effective_now_ms = current_ms - grace_ms
        report.stale = bool(
            check_staleness
            and effective_now_ms - report.last_close_ms
            > interval_ms * stale_after_intervals
        )
        if report.stale:
            report.errors.append("stale_frame")

    report.output_rows = len(clean)
    if len(clean) < min_rows:
        report.insufficient_rows = True
        report.errors.append(f"insufficient_rows:{len(clean)}<{min_rows}")
        return None, report
    if not report.valid:
        return None, report
    return clean, report


def calculate_psi(expected: np.ndarray, actual: np.ndarray, buckets: int = 10) -> float:
    """
    Calculate the Population Stability Index (PSI) between two distributions.
    
    Args:
        expected (np.ndarray): The reference distribution (e.g., from training/old cohort).
        actual (np.ndarray): The current distribution (e.g., from inference/new cohort).
        buckets (int): Number of quantiles to use for bucketing.
        
    Returns:
        float: The PSI value. > 0.25 indicates significant shift.
    """
    if isinstance(buckets, bool) or not isinstance(buckets, int) or not 2 <= buckets <= 100:
        raise ValueError("buckets must be an integer between 2 and 100")
    expected = np.asarray(expected, dtype=float).ravel()
    actual = np.asarray(actual, dtype=float).ravel()
    if not len(expected) or not len(actual):
        return float("nan")
    ref = expected[np.isfinite(expected)]
    current = actual[np.isfinite(actual)]
    if not len(ref):
        expected_counts = np.array([len(expected), 0.0])
        actual_counts = np.array([len(actual) - len(current), len(current)])
    elif len(np.unique(ref)) == 1:
        value = ref[0]
        expected_counts = np.array([0, len(ref), 0, len(expected)-len(ref)])
        actual_counts = np.array([(current < value).sum(), (current == value).sum(),
                                  (current > value).sum(), len(actual)-len(current)])
    else:
        cuts = np.unique(np.quantile(ref, np.linspace(0, 1, buckets+1)))
        bins = np.r_[-np.inf, cuts, np.inf]
        expected_counts = np.r_[np.histogram(ref, bins=bins)[0], len(expected)-len(ref)]
        actual_counts = np.r_[np.histogram(current, bins=bins)[0], len(actual)-len(current)]
    expected_pct = np.clip(expected_counts / len(expected), 1e-4, 1.0)
    actual_pct = np.clip(actual_counts / len(actual), 1e-4, 1.0)
    return float(np.sum((actual_pct-expected_pct) * np.log(actual_pct/expected_pct)))

def feature_drift_alerts(expected_df: pd.DataFrame, actual_df: pd.DataFrame, threshold: float = 0.25) -> list[str]:
    """
    Check PSI for all matching columns and return a list of alerts for significant drift.
    """
    alerts = []
    common_cols = set(expected_df.columns).intersection(actual_df.columns)
    
    for col in sorted(common_cols):
        if not (pd.api.types.is_numeric_dtype(expected_df[col]) or pd.api.types.is_numeric_dtype(actual_df[col])):
            continue
        expected_arr = pd.to_numeric(expected_df[col], errors='coerce').to_numpy(dtype=float)
        actual_arr = pd.to_numeric(actual_df[col], errors='coerce').to_numpy(dtype=float)
            
        psi = calculate_psi(expected_arr, actual_arr)
        if not np.isfinite(psi):
            alerts.append(f"Drift unavailable for '{col}': empty cohort")
        elif psi > threshold:
            alerts.append(f"Significant drift detected in '{col}' (PSI={psi:.3f})")
            
    return alerts
