"""Learning Store subpackage - lưu trữ point-in-time, datasets, và market data."""

import importlib
import sqlite3

__all__ = [
    "LearningStore",
    "timestamp_to_milliseconds",
    "timeframe_to_milliseconds",
    "calculate_psi",
    "feature_drift_alerts",
    "FEATURE_SCHEMA_VERSION",
    "LEGACY_SCHEMA_VERSION",
    "MODEL_FEATURE_ORDER",
    "finite_feature",
    "setup_identity",
]

_EXPORTS = {
    "LearningStore": (".store", "LearningStore"),
    "timestamp_to_milliseconds": (".data_quality", "timestamp_to_milliseconds"),
    "timeframe_to_milliseconds": (".data_quality", "timeframe_to_milliseconds"),
    "calculate_psi": (".data_quality", "calculate_psi"),
    "feature_drift_alerts": (".data_quality", "feature_drift_alerts"),
    "FEATURE_SCHEMA_VERSION": (".feature_schema", "FEATURE_SCHEMA_VERSION"),
    "LEGACY_SCHEMA_VERSION": (".feature_schema", "LEGACY_SCHEMA_VERSION"),
    "MODEL_FEATURE_ORDER": (".feature_schema", "MODEL_FEATURE_ORDER"),
    "finite_feature": (".feature_schema", "finite_feature"),
    "setup_identity": (".dataset_identity", "setup_identity"),
}


def __getattr__(name: str):
    if name in _EXPORTS:
        mod_path, attr = _EXPORTS[name]
        mod = importlib.import_module(mod_path, package=__name__)
        val = getattr(mod, attr)
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
