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
