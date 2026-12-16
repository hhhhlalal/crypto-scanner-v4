"""Row-wise look-ahead audit for indicator and feature frames.

A column has look-ahead bias when its value at row ``t`` changes once the
bars after ``t`` are removed. The audit computes the frame once on the full
history and again on each prefix ``df.iloc[: t + 1]``, then compares row ``t``
between the two. Any column that differs is reported with the first rows where
it did.

The idea follows freqtrade's lookahead-analysis command (compare indicators
on full and truncated data). This is an independent implementation written
for this project; no freqtrade code is used.

A clean audit only covers the cut points that were tried on the data given.
It does not prove the absence of leaks elsewhere (labels, joins, timestamps).
"""

from __future__ import annotations

from typing import Callable, Dict, Iterable, List, Optional, Sequence

import numpy as np
import pandas as pd

LOOKAHEAD_AUDIT_VERSION = 1


def default_cut_points(length: int, *, warmup: int = 0, count: int = 8) -> List[int]:
    """Evenly spaced row positions after ``warmup``, always including the last row but one."""
    if length <= warmup + 1:
        return []
    points = np.linspace(warmup, length - 2, num=max(1, count)).round().astype(int)
    return sorted(set(int(p) for p in points if warmup <= p <= length - 2))


def _equal(full: object, prefix: object, rtol: float, atol: float) -> bool:
    full_missing = full is None or (isinstance(full, float) and np.isnan(full)) or pd.isna(full)
    prefix_missing = prefix is None or (isinstance(prefix, float) and np.isnan(prefix)) or pd.isna(prefix)
    if full_missing or prefix_missing:
        return bool(full_missing and prefix_missing)
    try:
        return bool(np.isclose(float(full), float(prefix), rtol=rtol, atol=atol))
    except (TypeError, ValueError):
        return full == prefix


def audit_lookahead(
    compute: Callable[[pd.DataFrame], pd.DataFrame],
    df: pd.DataFrame,
    *,
    cut_points: Optional[Sequence[int]] = None,
    columns: Optional[Iterable[str]] = None,
    warmup: int = 0,
    rtol: float = 1e-9,
    atol: float = 1e-12,
    max_examples: int = 3,
) -> Dict[str, object]:
    """Compare each column at row ``t`` on full data and on ``df[: t + 1]``.

    Args:
        compute: Builds the indicator frame from OHLCV. It must return one row
            per input row on the same index.
        df: Full OHLCV history.
        cut_points: Row positions to test. Defaults to eight spread after
            ``warmup``.
        columns: Columns to check. Defaults to every column the compute adds.
        warmup: Rows skipped by the default cut points.

    Returns:
        ``status`` is ``clean`` or ``lookahead``; ``biased_columns`` maps each
        biased column to example rows with both values.
    """
    if not isinstance(df, pd.DataFrame) or len(df) < 3:
        raise ValueError("audit needs a DataFrame with at least 3 rows")
    full = compute(df)
    if len(full) != len(df) or not full.index.equals(df.index):
        raise ValueError("compute must return one row per input row on the same index")
    checked = list(columns) if columns is not None else [c for c in full.columns if c not in df.columns]
    missing = [c for c in checked if c not in full.columns]
    if missing:
        raise ValueError(f"columns not produced by compute: {missing}")
    points = list(cut_points) if cut_points is not None else default_cut_points(len(df), warmup=warmup)
    for point in points:
        if not 0 <= int(point) < len(df):
            raise ValueError(f"cut point {point} is outside the frame")

    biased: Dict[str, List[Dict[str, object]]] = {}
    for point in points:
        prefix = compute(df.iloc[: int(point) + 1])
        row_full = full.iloc[int(point)]
        row_prefix = prefix.iloc[-1]
        for column in checked:
            value_prefix = row_prefix.get(column) if column in prefix.columns else None
            if _equal(row_full[column], value_prefix, rtol, atol):
                continue
            examples = biased.setdefault(column, [])
            if len(examples) < max_examples:
                examples.append({
                    "row": int(point),
                    "index": str(df.index[int(point)]),
                    "full_value": None if pd.isna(row_full[column]) else row_full[column],
                    "prefix_value": None if value_prefix is None or pd.isna(value_prefix) else value_prefix,
                })
    return {
        "version": LOOKAHEAD_AUDIT_VERSION,
        "status": "lookahead" if biased else "clean",
        "rows": int(len(df)),
        "cut_points": [int(p) for p in points],
        "columns_checked": len(checked),
        "biased_columns": {
            column: _json_examples(examples) for column, examples in sorted(biased.items())
        },
    }


def _json_examples(examples: List[Dict[str, object]]) -> List[Dict[str, object]]:
    out = []
    for example in examples:
        clean = dict(example)
        for key in ("full_value", "prefix_value"):
            value = clean[key]
            if isinstance(value, (np.generic,)):
                clean[key] = value.item()
        out.append(clean)
    return out
