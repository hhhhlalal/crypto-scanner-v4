"""Read-only historical grade comparison; no training, labels or live adapters.

Reconstruct closed-bar windows like HistoricalFeatureBootstrapper. The existing
scorer/finalizer supplies grade semantics; neutral missing external inputs and
disabled ML make this a historical proxy, not a replay of live executions.
"""
from __future__ import annotations

import copy
import sqlite3
import time
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from typing import Dict, List, Optional, Sequence

import numpy as np
import pandas as pd

from app_version import APP_VERSION
from config import (
    CONSENSUS, DATA_QUALITY, FUNDING, INDICATORS, LEARNING, LIQUIDITY,
    RISK, TIMEFRAMES, VOLUME_FLOW, WEIGHTS,
)
from learning.storage.data_quality import sanitize_closed_ohlcv, timeframe_to_milliseconds, timestamp_to_milliseconds
from learning.sources.historical import _RuleOnlyPredictor
from predictor_model import DerivativesSignal, MultiFactorScorer, finalize_setup_score
from market.technical import CONFLUENCE_FAMILIES, _aggregate_family_votes, _compute_raw_confluence, analyze_symbol


def _evenly(items: Sequence, limit: int) -> list:
    if len(items) <= limit:
        return list(items)
    return [items[int(i)] for i in np.linspace(0, len(items) - 1, limit, dtype=int)]


def _summary(rows: List[dict]) -> dict:
    result = {'samples': len(rows), 'grades': {}, 'confluence': {}}
    for mode in ('legacy', 'family'):
        counts = Counter(row[mode]['grade'] for row in rows)
        result['grades'][mode] = {
            grade: {'count': counts[grade], 'fraction': counts[grade] / len(rows) if rows else None}
            for grade in ('A', 'B', 'none')
        }
        values = [row[mode]['confluence'] for row in rows]
        result['confluence'][mode] = {
            'mean': float(np.mean(values)) if values else None,
            'p10_p50_p90': [float(x) for x in np.quantile(values, [.1, .5, .9])] if values else None,
            'strong_gate_count': sum(v >= CONSENSUS.min_confluence_ratio for v in values),
            'qualified_gate_count': sum(v >= CONSENSUS.qualified_min_confluence_ratio for v in values),
        }
    result['grade_transitions'] = dict(sorted(Counter(
        row['legacy']['grade'] + '->' + row['family']['grade'] for row in rows
    ).items()))
    result['verdict_transitions'] = dict(sorted(Counter(
        row['legacy']['verdict'] + '->' + row['family']['verdict'] for row in rows
    ).items()))
    return result


def _compare_snapshot(symbol: str, frames: Dict[str, pd.DataFrame], scorer: MultiFactorScorer) -> Optional[dict]:
    current = analyze_symbol(symbol, frames)
    if len(current.per_tf) != len(frames) or '1h' not in current.per_tf or current.last_close <= 0 or current.atr_primary <= 0:
        return None
    legacy = copy.deepcopy(current)
    legacy.confluence_ratio = current.legacy_confluence_ratio
    for signal in legacy.per_tf.values():
        signal.confluence_ratio = _compute_raw_confluence(signal.votes)
    result = {}
    scores = []
    for mode, ta_result in (('legacy', legacy), ('family', copy.deepcopy(current))):
        score = scorer.score_symbol(symbol, ta_result, DerivativesSignal(), 50.0, current_price=ta_result.last_close)
        score = finalize_setup_score(score, None, None)
        scores.append(score)
        result[mode] = {
            'confluence': ta_result.confluence_ratio,
            'grade': score.setup_grade or 'none', 'verdict': score.verdict,
            'setup_score': score.setup_score, 'total_score': score.total_score,
        }
    # Confluence is allowed to change verdict strength/grade, never base score.
    if scores[0].total_score != scores[1].total_score or scores[0].ml_features != scores[1].ml_features:
        raise AssertionError('Confluence comparison changed base score or legacy model features')
    result['trend_score'] = current.trend_score
    result['per_timeframe'] = {
        tf: {
            'legacy_confluence': _compute_raw_confluence(signal.votes),
            'family_confluence': signal.confluence_ratio,
            'family_votes': _aggregate_family_votes(signal.votes),
            'directional_families': sum(v != 0 for v in _aggregate_family_votes(signal.votes).values()),
            'last_closed_bar_open_ms': signal.event_time_ms,
        }
        for tf, signal in current.per_tf.items()
    }
    return result


def audit_confluence(
    database_path: str, *, exchange: Optional[str] = None,
    symbols: Optional[Sequence[str]] = None, max_samples: int = 240,
    stride: int = 4, as_of_ms: Optional[int] = None,
) -> dict:
    """Compare identical windows under old/current confluence, without DB writes.

    ``max_samples`` is a global work budget (hard cap 2,000). Split it evenly
    across eligible exchange/symbol pairs, then across time, before computing
    indicators or grades. No ranking by score/outcome and no threshold search.
    """
    if not 1 <= max_samples <= 2000 or stride < 1:
        raise ValueError('max_samples must be in [1, 2000] and stride must be positive')
    cutoff = int(time.time() * 1000) if as_of_ms is None else int(as_of_ms)
    if cutoff <= 0:
        raise ValueError('as_of_ms must be positive')
    path = Path(database_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f'Database does not exist: {path}')
    timeframes = list(TIMEFRAMES.timeframes)
    label_tf = LEARNING.label_timeframe
    if label_tf not in timeframes or '1h' not in timeframes:
        raise ValueError('Audit requires configured label timeframe and 1h')
    warmup = max(INDICATORS.ema_slow + 5, 210)
    if TIMEFRAMES.ohlcv_limit < warmup:
        raise ValueError('ohlcv_limit is shorter than the historical warmup')
    settings = {name: asdict(value) for name, value in (
        ('consensus', CONSENSUS), ('timeframes', TIMEFRAMES), ('indicators', INDICATORS),
        ('volume_flow', VOLUME_FLOW), ('weights', WEIGHTS), ('risk', RISK),
        ('liquidity', LIQUIDITY), ('funding', FUNDING),
    )}
    report = {
        'schema_version': 1, 'app_version': APP_VERSION,
        'status': 'insufficient_data', 'source': 'historical_proxy',
        'database': str(path), 'as_of_ms': cutoff, 'settings': settings,
        'families': {name: list(methods) for name, methods in CONFLUENCE_FAMILIES.items()},
        'sampling': {'max_samples': max_samples, 'stride': stride, 'label_timeframe': label_tf,
                     'warmup_bars': warmup, 'method': 'equal_per_series_then_evenly_spaced_times'},
        'assumptions': [
            'Closed bars only; slice each timeframe before computing indicators.',
            'Latest available bars are historical reconstructions; bars has no revision-vintage history.',
            'ML disabled; sentiment 50; default neutral derivatives; no historical order book or taker feed.',
            'Reuse existing scorer, plan builder and finalizer. This is grade attribution, not realized PnL.',
            'No labels, outcomes, learning reports, holdout locks, models or live APIs are read or modified.',
            'No training or threshold optimization. Current CONSENSUS thresholds are unchanged.',
        ],
        'coverage': [], 'skipped_windows': {}, 'rows': [],
        'threshold_review': {'changed': False, 'status': 'blocked_no_evaluable_samples'},
    }
    inventory = {}
    connection = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)
    try:
        connection.execute('PRAGMA query_only=ON')
        connection.execute('BEGIN')  # One consistent read snapshot, also for a WAL database.
        if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='bars'").fetchone():
            raise ValueError('Database has no bars table')
        for tf in timeframes:
            clauses, params = ['timeframe=?', 'event_time_ms<=?'], [tf, cutoff - timeframe_to_milliseconds(tf)]
            if exchange:
                clauses.append('exchange=?')
                params.append(exchange)
            if symbols:
                clauses.append('symbol IN (' + ','.join('?' for _ in symbols) + ')')
                params.extend(symbols)
            records = connection.execute(
                'SELECT exchange,symbol,COUNT(*),MIN(event_time_ms),MAX(event_time_ms) FROM bars WHERE '
                + ' AND '.join(clauses) + ' GROUP BY exchange,symbol ORDER BY exchange,symbol', params,
            ).fetchall()
            for venue, symbol, count, first, last in records:
                inventory.setdefault((venue, symbol), {})[tf] = count
                report['coverage'].append(dict(exchange=venue, symbol=symbol, timeframe=tf, rows=count,
                                               first_open_ms=first, last_open_ms=last))
        eligible = sorted(key for key, counts in inventory.items() if all(counts.get(tf, 0) >= warmup for tf in timeframes))
        selected = _evenly(eligible, max_samples)
        report['sampling'].update(eligible_series=len(eligible), selected_series=len(selected),
                                  insufficient_warmup_series=len(inventory) - len(eligible))
        skipped = Counter()
        scorer = MultiFactorScorer(_RuleOnlyPredictor())
        for series_index, (venue, symbol) in enumerate(selected):
            budget = max_samples // len(selected) + int(series_index < max_samples % len(selected))
            frames = {}
            for tf in timeframes:
                data = connection.execute(
                    'SELECT event_time_ms,open,high,low,close,volume FROM bars '
                    'WHERE exchange=? AND symbol=? AND timeframe=? AND event_time_ms<=? ORDER BY event_time_ms',
                    (venue, symbol, tf, cutoff - timeframe_to_milliseconds(tf)),
                ).fetchall()
                frame = pd.DataFrame(data, columns=['event_time_ms', 'open', 'high', 'low', 'close', 'volume'])
                frame.index = pd.to_datetime(frame.pop('event_time_ms'), unit='ms', utc=True)
                frames[tf] = frame
            ready = max(timestamp_to_milliseconds(frames[tf].index[warmup - 1]) + timeframe_to_milliseconds(tf) for tf in timeframes)
            label_ms = timeframe_to_milliseconds(label_tf)
            times = [timestamp_to_milliseconds(t) + label_ms for t in frames[label_tf].index]
            times = [t for t in times if t >= ready and (t // label_ms) % stride == 0]
            for signal_ms in _evenly(times, budget):
                windows = {}
                for tf, frame in frames.items():
                    interval = timeframe_to_milliseconds(tf)
                    last_allowed = pd.to_datetime(signal_ms - interval, unit='ms', utc=True)
                    window = frame.loc[frame.index <= last_allowed].tail(TIMEFRAMES.ohlcv_limit)
                    clean, quality = sanitize_closed_ohlcv(
                        window, tf, now_ms=signal_ms, grace_ms=0, min_rows=warmup,
                        check_staleness=False, max_missing_ratio=0, max_gap_intervals=0,
                        alignment_tolerance_ms=DATA_QUALITY.alignment_tolerance_ms,
                    )
                    if clean is None or not quality.valid:
                        skipped['invalid_or_gapped_window'] += 1
                        break
                    if signal_ms - (timestamp_to_milliseconds(clean.index[-1]) + interval) >= interval:
                        skipped['stale_window'] += 1
                        break
                    windows[tf] = clean
                if len(windows) != len(timeframes):
                    continue
                result = _compare_snapshot(symbol, windows, scorer)
                if result is None:
                    skipped['ta_unavailable'] += 1
                    continue
                report['rows'].append(dict(exchange=venue, symbol=symbol, signal_time_ms=signal_ms, **result))
        report['skipped_windows'] = dict(skipped)
    finally:
        connection.close()
    rows = report['rows']
    report['summary'] = _summary(rows)
    report['per_series'] = [dict(exchange=venue, symbol=symbol, **_summary([
        row for row in rows if row['exchange'] == venue and row['symbol'] == symbol
    ])) for venue, symbol in sorted({(r['exchange'], r['symbol']) for r in rows})]
    if rows:
        report['status'] = 'descriptive_only'
        report['threshold_review']['status'] = 'manual_review_required'
    return report
