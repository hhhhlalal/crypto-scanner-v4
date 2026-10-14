"""Independent causal method observations; no orders or capital effects."""
import hashlib
import json
import math
from dataclasses import asdict
from functools import lru_cache
from itertools import pairwise
from pathlib import Path

from config.router import ROUTER
from learning.data_quality import timestamp_to_milliseconds
from learning.dataset_identity import contract_scope
from learning.market_observatory import valid_candle
from learning.regime import classify_regime, effective_regime_version

METHODS = ('breakout_retest', 'sweep_reclaim', 'order_flow')
BAR_MS = 300_000
PRODUCER_VERSION = 'independent-market-producers-v1'


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


@lru_cache(maxsize=1)
def engine_hash():
    learning_dir = Path(__file__).resolve().parent.parent

    def _find(f: str) -> Path:
        name = Path(f).name
        if f.startswith("../"):
            cand = learning_dir.parent / f[3:]
            if cand.is_file():
                return cand
        for sub in ("", "store", "portfolio", "tracker", "governance", "labs"):
            cand = learning_dir / sub / name if sub else learning_dir / name
            if cand.is_file():
                return cand
        cand = learning_dir.parent / f
        if cand.is_file():
            return cand
        return learning_dir / f

    files = ('market_producers.py', 'market_router.py', '../config/router.py', 'regime.py', 'risk_engine.py',
             '_portfolio_sizing.py', '_portfolio_execution.py', '_live_matching.py',
             '../scalp_engine.py')
    from config import SCALP
    return hashlib.sha256(b''.join(_find(f).read_bytes() for f in files) + encode(asdict(SCALP)).encode()).hexdigest()


def number(value):
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError, OverflowError):
        return None


def telemetry_quality(value, signal_ms, ttl_ms):
    """Receipt time cannot renew source freshness or admit future observations."""
    if not isinstance(value, dict):
        return {'usable': False, 'reason': 'missing', 'age_ms': None}
    source = number(value.get('source_time_ms', value.get('window_end_ms')))
    observed = number(value.get('observed_at_ms'))
    if source is None or observed is None or not value.get('source'):
        return {'usable': False, 'reason': 'missing_provenance', 'age_ms': None}
    age = signal_ms - source
    reason = 'fresh' if 0 < source <= observed <= signal_ms and 0 <= age <= ttl_ms else 'future_or_stale'
    start = number(value.get('window_start_ms'))
    if 'window_start_ms' in value and (start is None or not 0 < start < source):
        reason = 'invalid_window'
    return {'usable': reason == 'fresh', 'reason': reason, 'age_ms': age}


def crowd_telemetry(observations, signal_ms, *, config=ROUTER):
    observations = observations if isinstance(observations, dict) else {}
    return {name: {'observation': observations.get(name),
                   'quality': telemetry_quality(observations.get(name), signal_ms, ttl)}
            for name, ttl in (('funding', config.funding_ttl_ms), ('open_interest', config.oi_ttl_ms))}


def _safe_json(value):
    if isinstance(value, dict):
        return {str(k): _safe_json(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_safe_json(v) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def select_observation_symbols(ta_by_symbol, universe, *, limit=10):
    """A deterministic liquidity shortlist independent of the tide/trend gate."""
    def liquidity(symbol):
        bundle = universe[symbol]
        return -(number(getattr(bundle, 'quote_volume_24h', None)) or 0), symbol
    return sorted(set(ta_by_symbol) & set(universe), key=liquidity)[:max(0, min(50, int(limit)))]


def _closed_history(bundle, as_of_ms):
    frame = getattr(bundle, 'ohlcv', {}).get('5m') if bundle is not None else None
    if frame is None:
        return []
    try:
        rows = [dict(event_time_ms=timestamp_to_milliseconds(t),
                     **{k: float(r[k]) for k in ('open', 'high', 'low', 'close', 'volume')})
                for t, r in frame.iterrows() if timestamp_to_milliseconds(t) + BAR_MS <= as_of_ms]
    except (ValueError, TypeError, KeyError, OverflowError):
        return []
    rows.sort(key=lambda row: row['event_time_ms'])
    rows = rows[-32:]
    if (len(rows) < 24 or any(not valid_candle(r) for r in rows)
            or not 0 <= as_of_ms - (rows[-1]['event_time_ms'] + BAR_MS) < BAR_MS
            or any(b['event_time_ms'] - a['event_time_ms'] != BAR_MS for a, b in pairwise(rows))):
        return []
    return rows


def _regime(ta, as_of_ms, side):
    hour = getattr(ta, 'per_tf', {}).get('1h')
    cutoff = number(getattr(ta, 'as_of_ms', None))
    stamp = number(getattr(hour, 'event_time_ms', None))
    valid = cutoff is not None and stamp is not None and stamp + 3_600_000 <= cutoff <= as_of_ms
    features = {'trend_score': getattr(ta, 'trend_score', None) if valid else None,
                'adx_1h': getattr(hour, 'adx', None) if valid else None,
                'bb_bandwidth_pctile_1h': getattr(hour, 'bb_bandwidth_pctile', None) if valid else None}
    return classify_regime(features, side=side).to_dict(), features


def observe_market(symbol, bundle, ta, as_of_ms, *, flow=None, telemetry=None, exchange='binance', config=ROUTER):
    """Return all three methods for BOTH sides, including rejected/missing inputs."""
    if type(as_of_ms) is not int or as_of_ms <= 0:
        raise ValueError('A positive integer signal cutoff is required')
    exchange, symbol, _ = contract_scope({'exchange': exchange, 'symbol': symbol, 'timeframe': '5m'})
    bars = _closed_history(bundle, as_of_ms)
    opportunity = digest([exchange, symbol, '5m', as_of_ms])
    flow_quality = telemetry_quality(flow, as_of_ms, config.flow_ttl_ms)
    output = []
    for side in ('LONG', 'SHORT'):
        regime, features = _regime(ta, as_of_ms, side)
        statuses = {method: ('missing_history' if not bars else 'rejected') for method in METHODS}
        atr, entry = None, None
        if bars:
            atr = sum(max(b['high'] - b['low'], abs(b['high'] - a['close']), abs(b['low'] - a['close']))
                      for a, b in zip(bars[-15:-1], bars[-14:])) / 14
            entry = bars[-1]['close']
            sign = 1 if side == 'LONG' else -1
            previous, last = bars[-2:]
            reference = bars[-22:-2]
            level = max(b['high'] for b in reference) if sign == 1 else min(b['low'] for b in reference)
            volume = sum(b['volume'] for b in reference) / len(reference)
            aligned = regime['trend_regime'] == ('TREND_UP' if sign == 1 else 'TREND_DOWN')
            breakout = (atr > 0 and sign * (previous['close'] - level) > 0
                        and last['low'] <= level + .25 * atr and last['high'] >= level - .25 * atr
                        and sign * (last['close'] - level) > 0 and volume > 0 and previous['volume'] >= 1.2 * volume)
            sweep = min(b['low'] for b in bars[-21:-1]) if sign == 1 else max(b['high'] for b in bars[-21:-1])
            reclaimed = sign * (last['close'] - last['open']) > 0
            swept = last['low'] < sweep < last['close'] if sign == 1 else last['high'] > sweep > last['close']
            statuses['breakout_retest'] = 'accepted' if aligned and breakout else 'rejected'
            statuses['sweep_reclaim'] = 'accepted' if regime['trend_regime'] == 'RANGE' and swept and reclaimed and atr > 0 else 'rejected'
            imbalance = number(flow.get('imbalance')) if isinstance(flow, dict) else None
            statuses['order_flow'] = 'missing_flow'
            if flow_quality['usable'] and flow.get('source') == 'exchange_taker' and imbalance is not None and -1 <= imbalance <= 1:
                statuses['order_flow'] = 'accepted' if aligned and sign * imbalance >= .15 and reclaimed and atr > 0 else 'rejected'
        context = {'max_leverage_at_signal': getattr(bundle, 'max_leverage', None),
                   'exchange_rules_json': json.dumps(getattr(bundle, 'execution_rules', {}) or {}),
                   'funding_rate_at_signal': number(getattr(bundle, 'funding_rate', None)),
                   'funding_interval_hours': number(getattr(bundle, 'funding_interval_hours', None))}
        for method in METHODS:
            plan = None
            if atr is not None and atr > 0:
                direction = 1 if side == 'LONG' else -1
                plan = {'side': side, 'entry': entry, 'entry_low': entry - .1 * atr,
                        'entry_high': entry + .1 * atr, 'stop_loss': entry - direction * atr,
                        'take_profit': entry + direction * 1.2 * atr, 'take_profit_2': entry + direction * 2 * atr,
                        'risk_reward': 1.2, 'basis': method}
            item = {'opportunity_id': opportunity, 'candidate_id': digest([opportunity, method, side]),
                    'producer_version': PRODUCER_VERSION, 'method': method, 'side': side,
                    'exchange': exchange, 'symbol': symbol, 'timeframe': '5m', 'signal_time_ms': as_of_ms,
                    'status': statuses[method], 'regime': regime, 'features': features,
                    'regime_version': effective_regime_version(), 'engine_hash': engine_hash(),
                    'config_hash': config.fingerprint(), 'history_hash': digest(bars),
                    'routing_engine_hash': engine_hash(), 'routing_config_hash': config.fingerprint(),
                    'history_last_close_ms': bars[-1]['event_time_ms'] + BAR_MS if bars else None,
                    'flow': {'observation': flow, 'quality': flow_quality}, 'plan': plan,
                    'crowd': crowd_telemetry(telemetry, as_of_ms, config=config),
                    'context': context, 'execution_model': 'bid-ask-single-entry-v1',
                    'tracking_horizon_bars': 48, 'source': 'public_market_observation'}
            output.append(_safe_json(item))
    return output
