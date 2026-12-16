"""Timestamped, bounded funding/OI telemetry; never changes trading decisions.

Source timestamps survive cache reuse. OI quantity and notional value are never
mixed in a change calculation. A short window is never relabelled as 24 hours.
"""
import asyncio
import json
import logging
import math
import time

from config import EXCHANGE
from config.observability import DERIVATIVE_OBSERVER

KEY = 'derivative_observer_v1'
PERIOD_MS = 300_000
log = logging.getLogger("derivative_observer")  # Stable name for existing log filters.


def number(value):
    if isinstance(value, bool):
        return None
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (TypeError, ValueError, OverflowError):
        return None


def timestamp(value):
    value = number(value)
    return int(value) if value is not None and value > 0 and value.is_integer() else None


def normalize_oi_history(rows, *, now_ms):
    result = {'oi': None, 'oi_change_pct': None, 'source_time_ms': None,
              'window_start_ms': None, 'window_end_ms': None, 'window_ms': None,
              'unit': None, 'period_ms': PERIOD_MS, 'quality': 'missing', 'points': 0}
    if not rows:
        return result
    points = {}
    for row in rows:
        stamp = timestamp(row.get('timestamp'))
        if stamp is None or stamp > now_ms:
            return {**result, 'quality': 'invalid_timestamp'}
        values = (number(row.get('openInterestAmount')), number(row.get('openInterestValue')))
        if stamp in points and points[stamp] != values:
            return {**result, 'quality': 'conflicting_duplicate'}
        points[stamp] = values
    ordered = sorted(points)
    # Choose one field available throughout the window, never per-row fallback.
    field = next((i for i in (0, 1) if all(points[t][i] is not None and points[t][i] >= 0
                                         for t in ordered)), None)
    if field is None:
        return {**result, 'quality': 'inconsistent_units_or_values'}
    start, end = ordered[0], ordered[-1]
    result.update(oi=points[end][field], source_time_ms=end,
                  unit='amount' if field == 0 else 'quote_value', points=len(ordered))
    if len(ordered) < 2:
        return {**result, 'quality': 'single_point'}
    if any(b-a != PERIOD_MS for a, b in zip(ordered, ordered[1:])):
        return {**result, 'quality': 'gapped_window'}
    if points[start][field] == 0:
        return {**result, 'quality': 'zero_baseline'}
    return {**result, 'oi_change_pct': (points[end][field]/points[start][field]-1)*100,
            'window_start_ms': start, 'window_end_ms': end, 'window_ms': end-start,
            'quality': 'valid'}


def quality(stamp, value, now_ms, max_age_ms):
    stamp = timestamp(stamp)
    if stamp is None or number(value) is None:
        return {'status': 'missing', 'age_seconds': None, 'usable': False}
    age = now_ms-stamp
    status = 'future' if age < 0 else ('stale' if age > max_age_ms else 'fresh')
    return {'status': status, 'age_seconds': round(age/1000, 1), 'usable': status == 'fresh'}


def snapshot_row(symbol, payload):
    oi = payload.get('oi_observation') or {}
    return {'symbol': symbol, 'funding': {
                'rate': number(payload.get('funding_rate')),
                'source_time_ms': timestamp(payload.get('funding_rate_source_ms')),
                'interval_hours': number(payload.get('funding_interval_hours')),
                'interval_source': payload.get('funding_interval_source', 'unknown')},
            'open_interest': {key: oi.get(key) for key in (
                'oi', 'oi_change_pct', 'source_time_ms', 'window_start_ms', 'window_end_ms',
                'window_ms', 'unit', 'period_ms', 'quality', 'points')},
            'price_oi_interpretation': 'UNAVAILABLE_NO_MATCHED_PRICE_WINDOW'}


def read_derivatives(store, *, now_ms=None):
    now = int(time.time()*1000) if now_ms is None else int(now_ms)
    raw = store.get_metadata(KEY)
    result = json.loads(raw) if raw else {'state': 'disabled_or_not_started', 'rows': [], 'observed_at_ms': None}
    for row in result['rows']:
        funding, oi = row['funding'], row['open_interest']
        funding['data_quality'] = quality(funding['source_time_ms'], funding['rate'], now, 300_000)
        oi['data_quality'] = quality(oi['source_time_ms'], oi['oi'], now, 600_000)
        oi['change_usable'] = oi['data_quality']['usable'] and oi['quality'] == 'valid'
    observed = result.get('observed_at_ms')
    result['heartbeat_stale'] = observed is None or not 0 <= now-observed <= max(120_000, result.get('interval_seconds', 60)*3000)
    result.update(as_of_ms=now, is_shadow_mode=True, configured_enabled=DERIVATIVE_OBSERVER.enabled)
    return result


class DerivativeObserver:
    def __init__(self, store, collector, symbols, *, config=DERIVATIVE_OBSERVER,
                 exchange=EXCHANGE.exchange_id, testnet=EXCHANGE.testnet):
        self.store, self.collector, self.symbols = store, collector, symbols
        self.config, self.exchange, self.testnet = config, exchange, testnet

    async def cycle(self):
        if not self.config.enabled or self.exchange != 'binance' or self.testnet:
            return None
        symbols = list(dict.fromkeys(self.symbols()))[:self.config.max_symbols]
        payload = {'state': 'idle', 'rows': [], 'error': None, 'exchange': self.exchange,
                   'interval_seconds': self.config.interval_seconds, 'max_symbols': self.config.max_symbols}
        if symbols:
            try:
                data = await asyncio.wait_for(self.collector.fetch_derivatives(symbols), self.config.timeout_seconds)
                payload.update(state='observing', rows=[snapshot_row(s, data.get(s) or {}) for s in symbols])
            except Exception as exc:
                payload.update(state='error', error=type(exc).__name__)
                log.warning('Derivative observer cycle failed: %s', exc)
        payload['observed_at_ms'] = int(time.time()*1000)
        await asyncio.to_thread(self.store.set_metadata, KEY, json.dumps(payload, allow_nan=False))
        return payload

    async def run(self, stop):
        if not self.config.enabled or self.exchange != 'binance' or self.testnet:
            return
        while not stop.is_set():
            try:
                await self.cycle()
            except Exception:
                log.exception('Cannot persist derivative observation')
            try:
                await asyncio.wait_for(stop.wait(), timeout=self.config.interval_seconds)
            except asyncio.TimeoutError:
                pass
