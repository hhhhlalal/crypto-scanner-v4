"""Bounded shadow observations from existing, closed-candle TA; no network I/O.

Derivative values without a source timestamp and matched horizon are deliberately
excluded. In particular, collector OI change is not a 24-hour observation.
"""
import json
import logging
import math
import time

from learning.features.crowd_sentiment import CrowdSentimentAnalyzer

KEY = 'market_observations_v1'
INTERVALS = {'1m': 60_000, '5m': 300_000, '15m': 900_000, '1h': 3_600_000}
MAX_SYMBOLS = 20


def capture_observations_safely(store, ta_by_symbol):
    """An optional shadow snapshot must not interrupt setup/exit processing."""
    try:
        return capture_observations(store, ta_by_symbol)
    except Exception:
        logging.getLogger("learning.market_observations").exception('Shadow observation capture failed')
        return None


def capture_observations(store, ta_by_symbol, *, now_ms=None):
    now = int(time.time()*1000) if now_ms is None else int(now_ms)
    rows = []
    for symbol, ta in sorted(ta_by_symbol.items())[:MAX_SYMBOLS]:
        selected = next(((tf, ta.per_tf[tf]) for tf in INTERVALS
                         if tf in getattr(ta, 'per_tf', {})), None)
        if selected is None:
            continue
        tf, signal = selected
        close_ms = int(getattr(signal, 'event_time_ms', 0) or 0) + INTERVALS[tf]
        as_of = getattr(ta, 'as_of_ms', None)
        # Only features whose candle had closed at their computation cutoff.
        values = [getattr(signal, k, None) for k in ('close', 'atr', 'ema20', 'ema50', 'ema200')]
        if not all(isinstance(v, (int, float)) and math.isfinite(v) and v > 0 for v in values):
            continue
        if not as_of or close_ms > min(now, as_of):
            continue
        row = CrowdSentimentAnalyzer.evaluate(symbol=symbol, price=values[0], atr=values[1],
            ema20=values[2], ema50=values[3], ema200=values[4], timeframe=tf,
            as_of_ms=now, snapshot_time_ms=close_ms,
            relative_volume=getattr(signal, 'relative_volume', None)).to_dict()
        row.update(timeframe=tf, candle_close_ms=close_ms, computed_at_ms=as_of,
                   observed_at_ms=now, source='closed_candle_ta',
                   telemetry_note='Derivative source timestamps and matched OI/price horizon unavailable; crowd positioning unknown.')
        rows.append(row)
    # One bounded latest snapshot; long-term training history is a later stage.
    payload = {'observed_at_ms': now, 'is_shadow_mode': True, 'rows': rows,
               'max_symbols': MAX_SYMBOLS, 'history_recorded': False}
    store.set_metadata(KEY, json.dumps(payload, allow_nan=False))
    return payload


def read_observations(store, *, now_ms=None):
    now = int(time.time()*1000) if now_ms is None else int(now_ms)
    raw = store.get_metadata(KEY)
    payload = json.loads(raw) if raw else {'rows': [], 'is_shadow_mode': True, 'observed_at_ms': None}
    for row in payload['rows']:
        quality = row['data_quality']
        age = (now-row['candle_close_ms'])/1000
        quality.update(data_freshness_seconds=round(age, 1), is_stale=not 0 <= age <= 300)
        if quality['is_stale']:
            row['market_regime_hypothesis'] = 'DATA_UNAVAILABLE'
            row['evidence_strength'] = 0.0
    payload['as_of_ms'] = now
    from market.derivative_observer import read_derivatives
    payload['derivatives'] = read_derivatives(store, now_ms=now)
    return payload
