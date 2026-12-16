"""Optional Kronos features: off by default, and testable without torch/Kronos."""

import dataclasses
from contextlib import closing
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pandas as pd

from config import KRONOS_FEATURES
from config.kronos import KRONOS_SOURCE_COMMIT, KronosFeatureConfig
from learning.features import kronos as kf
from learning.feature_schema import MODEL_FEATURE_ORDER

HOUR = 3_600_000
AFTER_CUTOFF_MS = 1_800_000_000_000  # 2027-01-15, after the 2025-08-02 cutoff
BEFORE_CUTOFF_MS = 1_700_000_000_000  # 2023-11-14


def _cfg(**overrides) -> KronosFeatureConfig:
    base = dict(
        enabled=True,
        source_dir="",
        model_revision="a" * 40,
        tokenizer_revision="b" * 40,
        lookback_bars=200,
        min_context_bars=64,
        horizon_bars=3,
        sample_count=2,
        live_max_new_per_cycle=10,
    )
    base.update(overrides)
    return dataclasses.replace(KronosFeatureConfig(), **base)


def _bars(end_open_ms: int, count: int, interval_ms: int = HOUR) -> pd.DataFrame:
    opens = [end_open_ms - (count - 1 - i) * interval_ms for i in range(count)]
    close = 100.0 + np.arange(count, dtype=float) * 0.1
    return pd.DataFrame(
        {
            "open": close - 0.05,
            "high": close + 0.5,
            "low": close - 0.5,
            "close": close,
            "volume": np.full(count, 10.0),
        },
        index=pd.to_datetime(opens, unit="ms", utc=True),
    )


class FakePredictor:
    """Stands in for KronosPredictor.predict; records each call."""

    def __init__(self, move=0.02):
        self.calls = []
        self.move = move

    def predict(self, df, x_timestamp, y_timestamp, pred_len, **kwargs):
        self.calls.append(dict(df=df, x=x_timestamp, y=y_timestamp, pred_len=pred_len, **kwargs))
        last = float(df["close"].iloc[-1])
        path = last * (1 + self.move * np.arange(1, pred_len + 1) / pred_len)
        return pd.DataFrame(
            {"open": path, "high": path * 1.01, "low": path * 0.98, "close": path},
            index=pd.DatetimeIndex(y_timestamp),
        )


class FlagOffTests(unittest.TestCase):
    def test_default_config_is_off(self):
        self.assertFalse(KronosFeatureConfig().enabled or KRONOS_FEATURES.enabled)

    def test_flag_off_changes_nothing(self):
        off = _cfg(enabled=False)
        self.assertEqual(kf.kronos_feature_order(MODEL_FEATURE_ORDER, off), list(MODEL_FEATURE_ORDER))
        before = set(sys.modules)
        self.assertEqual(kf.kronos_features_for({"1h": _bars(AFTER_CUTOFF_MS, 300)}, AFTER_CUTOFF_MS, config=off), {})
        self.assertFalse({"torch", "model"} & (set(sys.modules) - before))

    def test_trainer_feature_order_unchanged_when_off(self):
        from learning.trainer import AdaptiveTrainer

        trainer = AdaptiveTrainer(store=SimpleNamespace())
        self.assertEqual(trainer.feature_order, list(MODEL_FEATURE_ORDER))

    def test_flag_on_appends_features_once(self):
        order = kf.kronos_feature_order(MODEL_FEATURE_ORDER, _cfg())
        self.assertEqual(order[: len(MODEL_FEATURE_ORDER)], list(MODEL_FEATURE_ORDER))
        self.assertEqual(order[len(MODEL_FEATURE_ORDER):], list(kf.KRONOS_FEATURE_NAMES))


class ConfigTests(unittest.TestCase):
    def test_cutoff_cannot_move_before_release(self):
        with self.assertRaises(ValueError):
            _cfg(knowledge_cutoff="2024-01-01").validate()
        _cfg(knowledge_cutoff="2026-01-01").validate()

    def test_rejects_bad_ranges(self):
        for bad in (dict(min_context_bars=8), dict(horizon_bars=0), dict(sample_count=0),
                    dict(live_max_new_per_cycle=-1)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                _cfg(**bad).validate()


class ContextTests(unittest.TestCase):
    def test_in_progress_candle_is_excluded(self):
        frame = _bars(AFTER_CUTOFF_MS, 100)  # last bar opens at as_of: still forming
        context = kf.closed_context(frame, AFTER_CUTOFF_MS, "1h", lookback=50, minimum=10)
        self.assertEqual(len(context), 50)
        self.assertEqual(context.index[-1], frame.index[-2])
        # One hour later the same bar has closed and is included.
        later = kf.closed_context(frame, AFTER_CUTOFF_MS + HOUR, "1h", lookback=50, minimum=10)
        self.assertEqual(later.index[-1], frame.index[-1])

    def test_too_short_or_bad_prices_give_none(self):
        frame = _bars(AFTER_CUTOFF_MS, 20)
        self.assertIsNone(kf.closed_context(frame, AFTER_CUTOFF_MS + HOUR, "1h", lookback=50, minimum=30))
        frame.iloc[5, frame.columns.get_loc("low")] = 0.0
        self.assertIsNone(kf.closed_context(frame, AFTER_CUTOFF_MS + HOUR, "1h", lookback=50, minimum=10))
        self.assertIsNone(kf.closed_context(None, AFTER_CUTOFF_MS, "1h", lookback=50, minimum=10))


class ForecasterTests(unittest.TestCase):
    def setUp(self):
        self.cfg = _cfg()
        self.fake = FakePredictor()
        self.engine = kf.KronosForecaster(self.cfg, predictor=self.fake)
        self.frame = _bars(AFTER_CUTOFF_MS, 300)

    def test_mocked_predictor_gives_expected_features(self):
        values = kf.kronos_features_for(
            {"1h": self.frame}, AFTER_CUTOFF_MS, symbol="BTC/USDT", config=self.cfg, forecaster=self.engine
        )
        self.assertAlmostEqual(values["kronos_pred_return_pct"], 2.0, places=6)
        self.assertAlmostEqual(values["kronos_pred_high_pct"], 2.0 * 1.01 + 1.0, places=6)
        self.assertLess(values["kronos_pred_low_pct"], 0.0)
        call = self.fake.calls[0]
        self.assertEqual(call["pred_len"], 3)
        self.assertEqual(call["sample_count"], 2)
        self.assertFalse(call["verbose"])
        self.assertEqual(len(call["df"]), 200)  # lookback
        # Context ends on the last closed bar; forecast starts right after it.
        self.assertEqual(call["x"].iloc[-1], self.frame.index[-2])
        self.assertEqual(call["y"].iloc[0], self.frame.index[-1])

    def test_cache_reuses_forecast_for_same_closed_bar(self):
        args = ({"1h": self.frame}, AFTER_CUTOFF_MS)
        first = kf.kronos_features_for(*args, symbol="ETH/USDT", config=self.cfg, forecaster=self.engine)
        second = kf.kronos_features_for(*args, symbol="ETH/USDT", config=self.cfg, forecaster=self.engine)
        self.assertEqual(first, second)
        self.assertEqual(len(self.fake.calls), 1)

    def test_cycle_budget_caps_new_forecasts(self):
        self.engine.begin_cycle(2)
        results = [
            kf.kronos_features_for({"1h": self.frame}, AFTER_CUTOFF_MS, symbol=f"S{i}/USDT",
                                   config=self.cfg, forecaster=self.engine)
            for i in range(4)
        ]
        self.assertEqual(len(self.fake.calls), 2)
        self.assertTrue(all(v is None for v in results[3].values()))
        self.engine.begin_cycle(2)
        kf.kronos_features_for({"1h": self.frame}, AFTER_CUTOFF_MS, symbol="S3/USDT",
                               config=self.cfg, forecaster=self.engine)
        self.assertEqual(len(self.fake.calls), 3)

    def test_before_cutoff_skips_forecast(self):
        values = kf.kronos_features_for(
            {"1h": _bars(BEFORE_CUTOFF_MS, 300)}, BEFORE_CUTOFF_MS, symbol="BTC/USDT",
            config=self.cfg, forecaster=self.engine,
        )
        self.assertEqual(set(values), set(kf.KRONOS_FEATURE_NAMES))
        self.assertTrue(all(v is None for v in values.values()))
        self.assertEqual(self.fake.calls, [])

    def test_load_failure_disables_quietly_and_loads_once(self):
        calls = []

        def broken_loader(_cfg):
            calls.append(1)
            raise kf.KronosUnavailable("KRONOS_SOURCE_DIR is not set")

        engine = kf.KronosForecaster(self.cfg, loader=broken_loader)
        for _ in range(3):
            values = engine.features(kf.closed_context(self.frame, AFTER_CUTOFF_MS, "1h", lookback=100, minimum=64))
            self.assertTrue(all(v is None for v in values.values()))
        self.assertEqual(len(calls), 1)
        self.assertIn("KRONOS_SOURCE_DIR", engine.unavailable_reason)

    def test_predict_error_returns_missing_values(self):
        class Boom(FakePredictor):
            def predict(self, *a, **k):
                raise RuntimeError("bad input")

        engine = kf.KronosForecaster(self.cfg, predictor=Boom())
        values = kf.kronos_features_for({"1h": self.frame}, AFTER_CUTOFF_MS, symbol="X/USDT",
                                        config=self.cfg, forecaster=engine)
        self.assertTrue(all(v is None for v in values.values()))


class LoaderGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        (root / "model").mkdir()
        (root / "model" / "kronos.py").write_text("raise RuntimeError('must not import')\n")
        self.root = root

    def _git(self, sha):
        git = self.root / ".git" / "refs" / "heads"
        git.mkdir(parents=True, exist_ok=True)
        (self.root / ".git" / "HEAD").write_text("ref: refs/heads/master\n")
        (git / "master").write_text(sha + "\n")

    def test_missing_source_dir(self):
        with self.assertRaisesRegex(kf.KronosUnavailable, "KRONOS_SOURCE_DIR"):
            kf._load_predictor(_cfg(source_dir=""))
        with self.assertRaisesRegex(kf.KronosUnavailable, "no Kronos checkout"):
            kf._load_predictor(_cfg(source_dir=str(self.root / "nowhere")))

    def test_wrong_commit_refused(self):
        self._git("f" * 40)
        with self.assertRaisesRegex(kf.KronosUnavailable, "expected 67b630e67f6a"):
            kf._load_predictor(_cfg(source_dir=str(self.root)))

    def test_unpinned_weights_refused(self):
        self._git(KRONOS_SOURCE_COMMIT)
        for revision in ("", "main"):
            with self.subTest(revision=revision), self.assertRaisesRegex(kf.KronosUnavailable, "pinned"):
                kf._load_predictor(_cfg(source_dir=str(self.root), model_revision=revision))

    def test_missing_torch_is_reported(self):
        self._git(KRONOS_SOURCE_COMMIT)
        with patch.dict(sys.modules, {"torch": None}):
            with self.assertRaisesRegex(kf.KronosUnavailable, "requirements-kronos.txt"):
                kf._load_predictor(_cfg(source_dir=str(self.root)))


class CutoffAndReportTests(unittest.TestCase):
    cutoff = AFTER_CUTOFF_MS

    def _frame(self):
        times = [self.cutoff - 2 * HOUR, self.cutoff - HOUR, self.cutoff, self.cutoff + HOUR]
        return pd.DataFrame({
            "event_time_ms": times,
            "kronos_pred_return_pct": [1.0, 2.0, 3.0, np.nan],
            "kronos_pred_high_pct": [1.0, 2.0, 3.0, 4.0],
            "kronos_pred_low_pct": [-1.0, -2.0, -3.0, -4.0],
            "other": [1, 2, 3, 4],
        })

    def test_masks_only_rows_before_cutoff(self):
        frame = self._frame()
        masked, count = kf.apply_knowledge_cutoff(frame, self.cutoff)
        self.assertEqual(count, 2)
        self.assertTrue(masked.loc[:1, list(kf.KRONOS_FEATURE_NAMES)].isna().all().all())
        self.assertEqual(masked.loc[2, "kronos_pred_return_pct"], 3.0)
        self.assertEqual(masked["other"].tolist(), [1, 2, 3, 4])
        self.assertEqual(frame.loc[0, "kronos_pred_return_pct"], 1.0)  # input untouched

    def test_report_statuses(self):
        cfg = _cfg()
        frame = self._frame()
        cases = {
            "test_after_cutoff": frame.iloc[2:],
            "test_partly_before_cutoff": frame.iloc[1:],
            "no_test_rows_after_cutoff": frame.iloc[:2],
        }
        for status, test in cases.items():
            report = kf.kronos_evaluation_report(frame, test, cutoff_ms=self.cutoff, masked_rows=2, config=cfg)
            self.assertEqual(report["status"], status)
            self.assertIn("after the cutoff", report["note"])
            self.assertEqual(report["model_revision"], "a" * 40)
            json.dumps(report)
        self.assertEqual(
            kf.kronos_evaluation_report(frame, frame, cutoff_ms=self.cutoff, masked_rows=0,
                                        config=_cfg(enabled=False)),
            {"enabled": False},
        )


class OrchestratorTests(unittest.TestCase):
    def test_extra_features_reach_ml_but_not_rule_score(self):
        from scoring.models import DerivativesSignal
        from scoring.orchestrator import MultiFactorScorer
        from market.technical import TAResult

        seen = []
        ml = SimpleNamespace(is_ready=True, predict_proba=lambda f: seen.append(dict(f)) or 0.5)
        ta = TAResult("BTC/USDT", last_close=100, atr_primary=2, as_of_ms=AFTER_CUTOFF_MS)
        extra = {"kronos_pred_return_pct": 1.5, "kronos_pred_high_pct": 2.0, "kronos_pred_low_pct": -1.0}
        scorer = MultiFactorScorer(ml_predictor=ml)
        with_extra = scorer.score_symbol(ta.symbol, ta, DerivativesSignal(), 50, extra_features=extra)
        without = scorer.score_symbol(ta.symbol, ta, DerivativesSignal(), 50)
        self.assertEqual(seen[0]["kronos_pred_return_pct"], 1.5)
        self.assertNotIn("kronos_pred_return_pct", seen[1])
        self.assertEqual(with_extra.ml_features["kronos_pred_low_pct"], -1.0)
        self.assertEqual(with_extra.total_score, without.total_score)


class HistoricalBackfillTests(unittest.TestCase):
    def setUp(self):
        from learning.store import LearningStore

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = f"{self.tmp.name}/learning.db"
        self.store = LearningStore(self.db)
        rng = np.random.default_rng(7)
        count = 320
        close = 100 * np.exp(np.cumsum(rng.normal(0, 0.004, count)))
        index = pd.to_datetime([AFTER_CUTOFF_MS + i * HOUR for i in range(count)], unit="ms", utc=True)
        frame = pd.DataFrame({
            "open": close, "high": close * 1.003, "low": close * 0.997,
            "close": close, "volume": rng.uniform(50, 150, count),
        }, index=index)
        self.store.append_bars("binanceusdm", "BTC/USDT", "1h", frame)

    def _features(self):
        # closing(): sqlite3's own context manager only commits; an open handle
        # would keep Windows from deleting the temporary database.
        with closing(sqlite3.connect(self.db)) as conn:
            rows = conn.execute("SELECT feature_json FROM signal_samples").fetchall()
        return [json.loads(row[0]) for row in rows]

    def _build(self):
        from learning.sources.historical import HistoricalFeatureBootstrapper

        builder = HistoricalFeatureBootstrapper(self.store, "binanceusdm", "test-v1")
        return builder.build_symbol("BTC/USDT", timeframes=["1h"], label_timeframe="1h",
                                    stride=1, max_samples=3)

    def test_backfill_unchanged_when_off(self):
        self.assertGreater(self._build(), 0)
        for features in self._features():
            self.assertFalse(set(kf.KRONOS_FEATURE_NAMES) & set(features))

    def test_backfill_adds_point_in_time_features_when_on(self):
        cfg = _cfg()
        fake = FakePredictor()
        engine = kf.KronosForecaster(cfg, predictor=fake)
        with patch("learning.sources.historical.KRONOS_FEATURES", cfg), \
                patch.object(kf, "_config", lambda config=None: config or cfg), \
                patch.object(kf, "shared_forecaster", lambda config=None: engine):
            self.assertGreater(self._build(), 0)
        stored = self._features()
        self.assertTrue(stored)
        for features in stored:
            self.assertAlmostEqual(features["kronos_pred_return_pct"], 2.0, places=6)
        # Every context ended on a bar closed by its signal time.
        for call in fake.calls:
            self.assertEqual(call["y"].iloc[0] - call["x"].iloc[-1], pd.Timedelta(hours=1))


if __name__ == "__main__":
    unittest.main()
