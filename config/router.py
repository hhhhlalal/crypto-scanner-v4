"""Locked, conservative settings for observation and paper routing."""
import hashlib
import json
import math
import os
from dataclasses import asdict, dataclass


def _csv(name):
    return tuple(x.strip() for x in os.getenv(name, '').split(',') if x.strip())


@dataclass(frozen=True)
class RouterConfig:
    enabled: bool = os.getenv('MARKET_ROUTER_ENABLED', 'false').lower() == 'true'
    mode: str = os.getenv('MARKET_ROUTER_MODE', 'shadow').lower()
    max_symbols: int = int(os.getenv('MARKET_ROUTER_MAX_SYMBOLS', '10'))
    max_signal_age_ms: int = 300_000
    capture_max_delay_ms: int = 300_000
    funding_ttl_ms: int = 300_000
    oi_ttl_ms: int = 600_000
    flow_ttl_ms: int = 300_000
    evidence_cache_max_age_ms: int = 60_000
    max_pilot_drawdown_pct: float = 2.0
    max_latency_p95_ms: int = 2_000
    max_missing_fraction: float = 0.05
    monitor_min_fills: int = 50
    max_risk_per_trade_pct: float = float(os.getenv('MARKET_ROUTER_MAX_RISK_PCT', '0.25'))
    max_leverage: float = float(os.getenv('MARKET_ROUTER_MAX_LEVERAGE', '10'))
    pilot_symbols: tuple[str, ...] = _csv('MARKET_ROUTER_PILOT_SYMBOLS')
    pilot_methods: tuple[str, ...] = _csv('MARKET_ROUTER_PILOT_METHODS')
    pilot_regimes: tuple[str, ...] = _csv('MARKET_ROUTER_PILOT_REGIMES')
    pilot_contract_hash: str = os.getenv('MARKET_ROUTER_PILOT_CONTRACT_HASH', '')

    def __post_init__(self):
        if self.mode not in ('disabled', 'shadow', 'paper'):
            raise ValueError('Router mode must be disabled, shadow or paper')
        if type(self.enabled) is not bool or type(self.max_symbols) is not int or not 1 <= self.max_symbols <= 50:
            raise ValueError('Invalid router observation budget')
        for name in ('max_signal_age_ms', 'capture_max_delay_ms', 'funding_ttl_ms', 'oi_ttl_ms',
                     'flow_ttl_ms', 'evidence_cache_max_age_ms', 'max_latency_p95_ms', 'monitor_min_fills'):
            if type(getattr(self, name)) is not int or not 1 <= getattr(self, name) <= 3_600_000:
                raise ValueError('Invalid router TTL: ' + name)
        for value, lower, upper in ((self.max_risk_per_trade_pct, 0, 1), (self.max_leverage, 1, 125)):
            if isinstance(value, bool) or not math.isfinite(value) or not lower <= value <= upper:
                raise ValueError('Router limits cannot exceed P8 hard limits')
        for value, upper in ((self.max_pilot_drawdown_pct, 10), (self.max_missing_fraction, 1)):
            if isinstance(value, bool) or not math.isfinite(value) or not 0 <= value <= upper:
                raise ValueError('Invalid router monitor threshold')
        for scope in (self.pilot_symbols, self.pilot_methods, self.pilot_regimes):
            if not isinstance(scope, tuple) or any(not isinstance(x, str) or not x for x in scope):
                raise ValueError('Pilot scope must be an immutable tuple of names')

    def fingerprint(self):
        values = asdict(self)
        # Operational enable/phase changes do not rewrite the locked strategy.
        values.pop('enabled')
        values.pop('mode')
        values.pop('pilot_contract_hash')  # Evidence pointer, not strategy parameters.
        return hashlib.sha256(json.dumps(values, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


ROUTER = RouterConfig()
