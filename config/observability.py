"""Bounded, opt-in execution recording; shadow observations are always local."""
from dataclasses import dataclass
import os


@dataclass(frozen=True)
class TapeConfig:
    enabled: bool = os.getenv('EXECUTION_TAPE_ENABLED', 'false').lower() == 'true'
    directory: str = os.getenv('EXECUTION_TAPE_DIR', '')
    max_bytes: int = int(os.getenv('EXECUTION_TAPE_MAX_MB', '512')) * 1024 * 1024

    def __post_init__(self):
        if self.max_bytes < 1024 * 1024:
            raise ValueError('EXECUTION_TAPE_MAX_MB must be at least 1')


TAPE = TapeConfig()


@dataclass(frozen=True)
class DerivativeObserverConfig:
    enabled: bool = os.getenv('DERIVATIVE_OBSERVER_ENABLED', 'false').lower() == 'true'
    interval_seconds: int = int(os.getenv('DERIVATIVE_OBSERVER_INTERVAL_SECONDS', '60'))
    max_symbols: int = int(os.getenv('DERIVATIVE_OBSERVER_MAX_SYMBOLS', '5'))
    timeout_seconds: int = 30

    def __post_init__(self):
        if not 30 <= self.interval_seconds <= 3600:
            raise ValueError('DERIVATIVE_OBSERVER_INTERVAL_SECONDS must be 30..3600')
        if not 1 <= self.max_symbols <= 10:
            raise ValueError('DERIVATIVE_OBSERVER_MAX_SYMBOLS must be 1..10')


DERIVATIVE_OBSERVER = DerivativeObserverConfig()
