"""Optional Kronos forecast features for the direction model.

Kronos (https://github.com/shiyu-coder/Kronos, MIT License, Copyright (c)
2025 ShiYu) is a decoder-only foundation model for K-line sequences. This
adapter calls its public ``KronosPredictor.predict`` on closed candles and
turns the short-horizon forecast into three features. No Kronos code is copied
here: it is imported from a local checkout pinned to ``KRONOS_SOURCE_COMMIT``.

Everything is off unless ``KRONOS_FEATURES_ENABLED=true``. With the flag off
the feature order, the stored samples and the live scanner are unchanged, and
neither torch nor Kronos is imported.

Leakage guards:

* Context is built only from candles that closed at or before the signal
  time (``open_ms + interval <= as_of_ms``).
* Kronos was pretrained on market data up to roughly its release. Its
  forecasts on older candles can be in-sample for Kronos, so
  ``apply_knowledge_cutoff`` blanks the features (NaN) on every row before
  ``KRONOS_KNOWLEDGE_CUTOFF``, in training and evaluation alike. Only rows
  after the cutoff, or forward paper results, say anything about the feature.
"""

from __future__ import annotations

import datetime as dt
import importlib
import sys
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from learning.storage.data_quality import _index_to_epoch_ms, timeframe_to_milliseconds
from utils.logger import get_logger

log = get_logger("kronos_features")

KRONOS_FEATURE_VERSION = 1
KRONOS_FEATURE_NAMES: Tuple[str, ...] = (
    "kronos_pred_return_pct",
    "kronos_pred_high_pct",
    "kronos_pred_low_pct",
)
_UNPINNED_REVISIONS = {"", "main", "master", "head"}
_CACHE_SIZE = 4096


class KronosUnavailable(RuntimeError):
    """Kronos is enabled but cannot be loaded; the reason says what to fix."""


def _config(config=None):
    if config is not None:
        return config
    from config import KRONOS_FEATURES

    return KRONOS_FEATURES


def kronos_feature_order(base: Sequence[str], config=None) -> List[str]:
    """``base`` plus the Kronos features when enabled, otherwise ``base`` unchanged."""
    order = list(base)
    if _config(config).enabled:
        order.extend(name for name in KRONOS_FEATURE_NAMES if name not in order)
    return order


def knowledge_cutoff_ms(config=None) -> int:
    day = dt.date.fromisoformat(_config(config).knowledge_cutoff)
    return int(dt.datetime(day.year, day.month, day.day, tzinfo=dt.timezone.utc).timestamp() * 1000)


def _index_ms(index: pd.Index) -> np.ndarray:
    return _index_to_epoch_ms(pd.DatetimeIndex(index))


def closed_context(
    frame: Optional[pd.DataFrame], as_of_ms: int, timeframe: str, *, lookback: int, minimum: int
) -> Optional[pd.DataFrame]:
    """Last ``lookback`` candles that closed at or before ``as_of_ms``.

    Returns None when fewer than ``minimum`` closed candles exist, when the
    columns are incomplete, or when prices are not finite and positive.
    """
    if frame is None or frame.empty:
        return None
    needed = ["open", "high", "low", "close"]
    if any(column not in frame.columns for column in needed):
        return None
    interval = timeframe_to_milliseconds(timeframe)
    closed = frame.loc[_index_ms(frame.index) + interval <= int(as_of_ms)]
    closed = closed.tail(int(lookback))
    if len(closed) < int(minimum):
        return None
    columns = needed + (["volume"] if "volume" in closed.columns else [])
    context = closed[columns].astype(float)
    prices = context[needed].to_numpy()
    if not np.isfinite(prices).all() or (prices <= 0).any():
        return None
    if "volume" in context.columns:
        context["volume"] = context["volume"].fillna(0.0).clip(lower=0.0)
    return context


def features_from_forecast(last_close: float, forecast: pd.DataFrame) -> Dict[str, Optional[float]]:
    """Percent moves of the forecast path relative to the last closed price."""
    empty = {name: None for name in KRONOS_FEATURE_NAMES}
    if forecast is None or len(forecast) == 0 or not np.isfinite(last_close) or last_close <= 0:
        return empty
    try:
        close = float(forecast["close"].iloc[-1])
        high = float(forecast["high"].max())
        low = float(forecast["low"].min())
    except (KeyError, TypeError, ValueError):
        return empty
    if not all(np.isfinite(v) and v > 0 for v in (close, high, low)):
        return empty
    return {
        "kronos_pred_return_pct": (close / last_close - 1.0) * 100.0,
        "kronos_pred_high_pct": (max(high, close) / last_close - 1.0) * 100.0,
        "kronos_pred_low_pct": (min(low, close) / last_close - 1.0) * 100.0,
    }


def _git_head(source: Path) -> Optional[str]:
    git = source / ".git"
    if not git.is_dir():
        return None
    head = (git / "HEAD").read_text(encoding="utf-8").strip()
    if not head.startswith("ref: "):
        return head
    ref = head[5:].strip()
    ref_file = git / ref
    if ref_file.is_file():
        return ref_file.read_text(encoding="utf-8").strip()
    packed = git / "packed-refs"
    if packed.is_file():
        for line in packed.read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[1] == ref:
                return parts[0]
    return None


def _load_predictor(config) -> Any:
    """Import Kronos from the pinned checkout and load the pinned weights."""
    if not config.source_dir:
        raise KronosUnavailable("KRONOS_SOURCE_DIR is not set")
    source = Path(config.source_dir).expanduser().resolve()
    if not (source / "model" / "kronos.py").is_file():
        raise KronosUnavailable(f"no Kronos checkout at {source} (model/kronos.py missing)")
    head = _git_head(source)
    if head is not None and head != config.source_commit:
        raise KronosUnavailable(
            f"Kronos checkout is at {head[:12]}, expected {config.source_commit[:12]}"
        )
    for name, revision in (("KRONOS_MODEL_REVISION", config.model_revision),
                           ("KRONOS_TOKENIZER_REVISION", config.tokenizer_revision)):
        if revision.lower() in _UNPINNED_REVISIONS:
            raise KronosUnavailable(f"{name} must be a pinned Hugging Face commit hash")
    try:
        import torch  # noqa: F401
    except ImportError as exc:  # pragma: no cover - depends on optional install
        raise KronosUnavailable("torch is not installed; see requirements-kronos.txt") from exc
    loaded = sys.modules.get("model")
    if loaded is not None and Path(getattr(loaded, "__file__", "")).resolve().parent != source / "model":
        raise KronosUnavailable("another module named 'model' is already imported")
    if str(source) not in sys.path:
        sys.path.insert(0, str(source))
    try:
        kronos = importlib.import_module("model")
    except ImportError as exc:  # pragma: no cover - depends on optional install
        raise KronosUnavailable(f"Kronos import failed: {exc}") from exc
    tokenizer = kronos.KronosTokenizer.from_pretrained(
        config.tokenizer_id, revision=config.tokenizer_revision
    )
    model = kronos.Kronos.from_pretrained(config.model_id, revision=config.model_revision)
    tokenizer.eval()
    model.eval()
    return kronos.KronosPredictor(
        model, tokenizer, device=config.device, max_context=config.max_context
    )


class KronosForecaster:
    """Lazy, thread-safe wrapper around ``KronosPredictor``.

    The predictor loads on the first forecast. If loading fails, the reason is
    logged once and every later call returns None, so the scanner keeps
    running with the features missing (NaN) rather than stopping.
    """

    def __init__(self, config=None, predictor: Any = None, loader=_load_predictor):
        self.config = _config(config)
        self._predictor = predictor
        self._loader = loader
        self._lock = threading.Lock()
        self._failed: Optional[str] = None
        self._cache: "OrderedDict[Tuple[str, int], Dict[str, Optional[float]]]" = OrderedDict()
        self._new_forecasts = 0
        self._budget: Optional[int] = None

    @property
    def unavailable_reason(self) -> Optional[str]:
        return self._failed

    def begin_cycle(self, max_new_forecasts: Optional[int]) -> None:
        """Cap how many uncached forecasts one live scan cycle may run."""
        with self._lock:
            self._new_forecasts = 0
            self._budget = max_new_forecasts

    def _ensure_loaded(self) -> bool:
        if self._predictor is not None:
            return True
        if self._failed is not None:
            return False
        try:
            self._predictor = self._loader(self.config)
            return True
        except Exception as exc:  # noqa: BLE001 - any load failure disables Kronos
            self._failed = str(exc) or exc.__class__.__name__
            log.warning(f"Kronos features disabled for this process: {self._failed}")
            return False

    def _predict(self, context: pd.DataFrame, timeframe: str) -> Optional[pd.DataFrame]:
        interval = pd.Timedelta(milliseconds=timeframe_to_milliseconds(timeframe))
        x_timestamp = pd.Series(pd.DatetimeIndex(context.index))
        start = x_timestamp.iloc[-1] + interval
        y_timestamp = pd.Series(pd.date_range(start, periods=self.config.horizon_bars, freq=interval))
        try:
            import torch

            torch.manual_seed(int(self.config.seed))
        except ImportError:
            pass
        np.random.seed(int(self.config.seed) % (2**32))
        return self._predictor.predict(
            df=context.reset_index(drop=True),
            x_timestamp=x_timestamp,
            y_timestamp=y_timestamp,
            pred_len=self.config.horizon_bars,
            T=1.0,
            top_p=0.9,
            sample_count=self.config.sample_count,
            verbose=False,
        )

    def features(
        self, context: Optional[pd.DataFrame], *, key: Optional[Tuple[str, int]] = None
    ) -> Dict[str, Optional[float]]:
        empty = {name: None for name in KRONOS_FEATURE_NAMES}
        if context is None:
            return empty
        with self._lock:
            if key is not None and key in self._cache:
                self._cache.move_to_end(key)
                return dict(self._cache[key])
            if self._budget is not None and self._new_forecasts >= self._budget:
                return empty
            if not self._ensure_loaded():
                return empty
            self._new_forecasts += 1
            try:
                forecast = self._predict(context, self.config.timeframe)
                values = features_from_forecast(float(context["close"].iloc[-1]), forecast)
            except Exception as exc:  # noqa: BLE001 - one bad symbol must not stop the scan
                log.debug(f"Kronos forecast failed: {exc}")
                return empty
            if key is not None:
                self._cache[key] = dict(values)
                while len(self._cache) > _CACHE_SIZE:
                    self._cache.popitem(last=False)
            return values


_SHARED: Optional[KronosForecaster] = None
_SHARED_LOCK = threading.Lock()


def shared_forecaster(config=None) -> KronosForecaster:
    global _SHARED
    with _SHARED_LOCK:
        if _SHARED is None:
            _SHARED = KronosForecaster(config)
        return _SHARED


def kronos_features_for(
    ohlcv_by_tf: Mapping[str, pd.DataFrame],
    as_of_ms: int,
    *,
    symbol: str = "",
    config=None,
    forecaster: Optional[KronosForecaster] = None,
) -> Dict[str, Optional[float]]:
    """Kronos features at ``as_of_ms``, or ``{}`` when the flag is off."""
    cfg = _config(config)
    if not cfg.enabled:
        return {}
    if int(as_of_ms) < knowledge_cutoff_ms(cfg):
        # Before the cutoff Kronos may have seen these candles in pretraining;
        # the trainer masks such rows anyway, so skip the costly forecast.
        return {name: None for name in KRONOS_FEATURE_NAMES}
    context = closed_context(
        (ohlcv_by_tf or {}).get(cfg.timeframe), as_of_ms, cfg.timeframe,
        lookback=cfg.lookback_bars, minimum=cfg.min_context_bars,
    )
    key = None
    if context is not None and symbol:
        key = (symbol, int(_index_ms(context.index[-1:])[0]))
    engine = forecaster or shared_forecaster(cfg)
    return engine.features(context, key=key)


def apply_knowledge_cutoff(
    frame: pd.DataFrame, cutoff_ms: int, *, names: Iterable[str] = KRONOS_FEATURE_NAMES
) -> Tuple[pd.DataFrame, int]:
    """Blank Kronos features on rows before the cutoff. Returns (frame, rows masked)."""
    columns = [name for name in names if name in frame.columns]
    if not columns or frame.empty:
        return frame, 0
    before = frame["event_time_ms"].astype("int64") < int(cutoff_ms)
    had_value = frame.loc[before, columns].notna().any(axis=1)
    masked = frame.copy()
    masked.loc[before, columns] = np.nan
    return masked, int(had_value.sum())


def kronos_evaluation_report(
    frame: pd.DataFrame, test: pd.DataFrame, *, cutoff_ms: int, masked_rows: int, config=None
) -> Dict[str, Any]:
    """What the Kronos features can and cannot tell from this training run."""
    cfg = _config(config)
    if not cfg.enabled:
        return {"enabled": False}
    columns = [name for name in KRONOS_FEATURE_NAMES if name in frame.columns]

    def _with_features(part: pd.DataFrame) -> int:
        return int(part[columns].notna().any(axis=1).sum()) if columns and len(part) else 0

    test_after = test[test["event_time_ms"].astype("int64") >= int(cutoff_ms)] if len(test) else test
    status = "no_test_rows_after_cutoff"
    if len(test) and len(test_after) == len(test):
        status = "test_after_cutoff"
    elif len(test_after):
        status = "test_partly_before_cutoff"
    return {
        "enabled": True,
        "feature_version": KRONOS_FEATURE_VERSION,
        "model_id": cfg.model_id,
        "model_revision": cfg.model_revision,
        "tokenizer_id": cfg.tokenizer_id,
        "tokenizer_revision": cfg.tokenizer_revision,
        "source_commit": cfg.source_commit,
        "knowledge_cutoff": cfg.knowledge_cutoff,
        "rows_masked_before_cutoff": int(masked_rows),
        "rows_with_features": _with_features(frame),
        "test_rows": int(len(test)),
        "test_rows_after_cutoff": int(len(test_after)),
        "test_rows_with_features": _with_features(test),
        "status": status,
        "note": (
            "Kronos was pretrained on data up to about its release, so its features are "
            "blanked before the cutoff. Judge them only on test rows after the cutoff or on "
            "forward paper results; earlier rows show the model without Kronos."
        ),
    }
