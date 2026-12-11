"""Economic features mark missing data as NaN, not as a fake zero."""
import importlib.util
import math
import tempfile
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest import mock

import numpy as np

from config import ECONOMIC_LEARNING, LEARNING
from learning.economic_learning import (
    ECONOMIC_FEATURE_ORDER, ECONOMIC_MISSING_POLICY, EconomicSetupPredictor,
    EconomicSetupTrainer, _context_features, score_features,
)
from learning.store import LearningStore
from test_economic_payoff import frame_fixture

BOOK = ("spread_bps_signal", "book_imbalance_signal", "log_bid_depth_signal",
        "log_ask_depth_signal", "depth_log_ratio_signal",
        "persistent_wall_confirmed", "persistent_wall_observations")


def _context(**overrides):
    values = dict(side="LONG", current=100.0, atr=2.0, entry=100.0, stop=98.0, target=104.0,
                  total_score=70.0, setup_score=65.0, setup_grade="A", funding_rate=0.0001,
                  funding_rate_mean=0.0001, funding_cost_pct=0.01, funding_adjusted_rr1=1.9,
                  mark_index_basis_pct=0.02, spread_bps=1.5, imbalance=0.1,
                  bid_depth=50_000.0, ask_depth=40_000.0, persistence={})
    values.update(overrides)
    return _context_features(**values)


def test_missing_book_is_nan_with_flag_off():
    replay = _context(spread_bps=None, imbalance=None, bid_depth=None, ask_depth=None)
    assert replay["book_snapshot_available"] == 0.0
    assert all(math.isnan(replay[name]) for name in BOOK)
    paper = _context()
    assert paper["book_snapshot_available"] == 1.0
    assert all(math.isfinite(paper[name]) for name in BOOK)


def test_real_zero_stays_zero_and_missing_inputs_are_nan():
    zero_funding = _context(funding_rate=0.0)
    assert zero_funding["funding_rate_pct"] == 0.0
    missing = _context(funding_rate=None, atr=None, total_score=None)
    assert math.isnan(missing["funding_rate_pct"])
    assert math.isnan(missing["stop_distance_atr"]) and math.isnan(missing["total_score"])
    assert missing["planned_rr1"] == 2.0


def test_scoring_without_plan_is_all_missing():
    features = score_features(SimpleNamespace(trade_plan=None))
    assert list(features) == list(ECONOMIC_FEATURE_ORDER)
    assert all(math.isnan(value) for value in features.values())


@unittest.skipUnless(importlib.util.find_spec("lightgbm") and importlib.util.find_spec("xgboost"),
                     "lightgbm and xgboost are needed for training")
class MissingPolicyTrainingTests(unittest.TestCase):
    def test_trains_with_nan_and_refuses_models_from_the_old_policy(self):
        with tempfile.TemporaryDirectory() as folder:
            config = replace(ECONOMIC_LEARNING, active_fill_model_path=folder + "/fill.txt",
                             active_profit_model_path=folder + "/profit.txt")
            learning = replace(LEARNING, database_path=folder + "/t.db",
                               candidate_dir=folder + "/candidates")
            trainer = EconomicSetupTrainer(LearningStore(learning.database_path), learning, config)
            frame = frame_fixture()
            replay_rows = np.arange(len(frame)) % 2 == 0
            for name in BOOK:
                frame.loc[replay_rows, name] = np.nan
            with mock.patch.object(trainer, "dataset", return_value=frame):
                result = trainer.train(force=True, promote=False)
            self.assertEqual(result["status"], "trained_shadow")
            metadata = EconomicSetupPredictor.load_pair_metadata(
                result["candidate_fill_path"], result["candidate_profit_path"])
            self.assertEqual(metadata["missing_policy"], ECONOMIC_MISSING_POLICY)
            active = replace(config, active_fill_model_path=result["candidate_fill_path"],
                             active_profit_model_path=result["candidate_profit_path"])
            self.assertTrue(EconomicSetupPredictor(active).is_ready)
            old = {key: value for key, value in metadata.items() if key != "missing_policy"}
            with mock.patch.object(EconomicSetupPredictor, "load_pair_metadata", return_value=old):
                self.assertFalse(EconomicSetupPredictor(active).is_ready)
