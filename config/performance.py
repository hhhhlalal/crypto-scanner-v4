"""CPU budgets for a scanner sharing a host with ordered paper execution."""
from dataclasses import dataclass
import os


@dataclass(frozen=True)
class PerformanceConfig:
    ta_workers: int = int(os.getenv('TA_WORKERS', str(max(1, min(4, (os.cpu_count() or 2) - 1)))))
    training_threads: int = int(os.getenv('ML_TRAINING_THREADS', '1'))

    def __post_init__(self):
        for name in ('ta_workers', 'training_threads'):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 32:
                raise ValueError(name + ' must be an integer between 1 and 32')


PERFORMANCE = PerformanceConfig()
