"""Same-bar ambiguous samples count as losses in economic evaluation."""
import json
import tempfile
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from learning.backtest import CostModel, evaluate_probability_signals
from learning.store import LearningStore
from learning.trainer import AdaptiveTrainer

H = 3_600_000


def _frame(rows):
    return pd.DataFrame.from_records(rows)


def test_ambiguous_rows_lose_one_barrier_for_either_side():
    frame = _frame([
        {"event_time_ms": 0, "outcome_time_ms": H, "label": 1, "realized_return_pct": 2.0, "holding_hours": 1.0},
        {"event_time_ms": H, "outcome_time_ms": 2 * H, "label": 0, "realized_return_pct": float("nan"),
         "holding_hours": 1.0, "ambiguous_loss_pct": 1.5},
        {"event_time_ms": 2 * H, "outcome_time_ms": 3 * H, "label": 0, "realized_return_pct": float("nan"),
         "holding_hours": 1.0, "ambiguous_loss_pct": 1.5},
    ])
    frame.loc[0, "ambiguous_loss_pct"] = np.nan
    free = CostModel(0, 0, 0)
    report = evaluate_probability_signals(frame, [0.9, 0.9, 0.1], long_threshold=0.6, short_threshold=0.4,
                                          cost_model=free, horizon_hours=1.0)
    assert report["ambiguous_trades"] == 2
    assert report["metrics"]["trades"] == 3 and report["metrics"]["losses"] == 2
    # the long ambiguous row and the short ambiguous row each lose exactly one barrier
    assert report["metrics"]["average_net_return_pct"] == pytest.approx((2.0 - 1.5 - 1.5) / 3)
    assert report["metrics"]["median_net_return_pct"] == pytest.approx(-1.5)
    assert report["direction_accuracy"] == 1.0  # ambiguous rows are not scored for direction
    costed = evaluate_probability_signals(frame, [0.9, 0.9, 0.1], long_threshold=0.6, short_threshold=0.4,
                                          cost_model=CostModel(5, 2, 0), horizon_hours=1.0)
    assert costed["metrics"]["median_net_return_pct"] == pytest.approx(-1.5 - 0.14)


def _insert(store, t, status, label, features):
    with store._connect() as conn:
        conn.execute(
            """INSERT INTO signal_samples(exchange,symbol,timeframe,event_time_ms,strategy_version,
                   feature_json,current_price,atr,label_status,label,sample_weight,outcome_time_ms,created_at_ms)
               VALUES ('binance','BTC/USDT','15m',?, 'sv', ?, 100.0, 2.0, ?, ?, 0.0, ?, ?)""",
            (t, json.dumps(features), status, label, t + H, t))


def test_loader_and_trainer_add_ambiguous_rows_in_the_test_window():
    with tempfile.TemporaryDirectory() as tmp:
        store = LearningStore(tmp + "/a.db")
        _insert(store, 10 * H, "AMBIGUOUS", None, {"f1": 1.0})
        _insert(store, 50 * H, "AMBIGUOUS", None, {"f1": 2.0})
        _insert(store, 11 * H, "RESOLVED", 1, {"f1": 3.0})
        amb = store.load_ambiguous_frame(["f1"], barrier_atr=1.5, strategy_version="sv")
        assert list(amb["event_time_ms"]) == [10 * H, 50 * H]
        assert amb["ambiguous_loss_pct"].iloc[0] == pytest.approx(3.0)  # 1.5 * 2 / 100
        trainer = SimpleNamespace(
            store=store, feature_order=["f1"],
            config=SimpleNamespace(label_barrier_atr=1.5, strategy_version="sv"),
        )
        test = _frame([{"event_time_ms": 9 * H, "f1": 0.0, "label": 1, "realized_return_pct": 1.0},
                       {"event_time_ms": 20 * H, "f1": 0.0, "label": 0, "realized_return_pct": -1.0}])
        combined, probability = AdaptiveTrainer._with_ambiguous(
            trainer, test, [0.7, 0.3], lambda X: np.full(len(X), 0.8))
        assert len(combined) == 3  # only the ambiguous row inside 9h..20h
        assert list(probability) == [0.7, 0.3, 0.8]
        assert combined["ambiguous_loss_pct"].iloc[2] == pytest.approx(3.0)


def test_default_fee_matches_taker_rate():
    assert CostModel().fee_bps_per_side == 5.0
