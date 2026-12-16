import json
import sqlite3
from contextlib import closing

import numpy as np
import pytest

from learning.features.candle_context import CANDLE_FEATURES
from learning.research.shadow_walk import from_database, walk_forward
from learning.store import LearningStore
from tests.test_economic_payoff import frame_fixture
from tests.test_p9_portfolio_replay import quote, replay, setup


def dataset():
    data = frame_fixture(1200)
    data["decision_snapshot_version"] = 1
    data["signal_decided_at_ms"] = data.event_time_ms + 15
    for field in CANDLE_FEATURES:
        data[field] = np.nan
    return data


def test_purged_training_and_future_mutation_on_untouched_holdout():
    data = dataset()
    data.loc[3, "label_available_at_ms"] = data.event_time_ms.iloc[-1]
    first = walk_forward(data)
    assert first["status"] == "diagnostic_only"
    assert not first["auto_promote"] and not first["eligible_for_economic_evidence"]
    assert len(first["folds"]) == 3
    for row in first["folds"]:
        assert row["training_label_max_ms"] < row["start_ms"]
        assert row["purged_training_rows"] == 1
        assert row["end_exclusive_ms"] <= first["holdout_start_ms"]
        assert row["accepted"] >= row["accepted_fills"]
        assert 0 <= row["profit_brier"] <= 1 and 0 <= row["fill_brier"] <= 1
    held = data.signal_decided_at_ms >= first["holdout_start_ms"]
    data.loc[held, "planned_rr1"] = 100.
    data.loc[held, "realized_utility_r"] *= 10.
    assert walk_forward(data) == first
    last = walk_forward(data, holdout=True)
    assert len(last["folds"]) == 1
    assert last["folds"][0]["start_ms"] == first["holdout_start_ms"]
    json.dumps(last, allow_nan=False)


def test_missing_snapshot_proxy_and_one_class_cannot_pass():
    data = dataset()
    data.loc[:60, "decision_snapshot_version"] = 0
    data.loc[61:80, "utility_provenance"] = "recomputed_cost_proxy"
    data["fill_label"] = 1
    result = walk_forward(data)
    assert result["excluded_rows"] == 81
    assert result["status"] == "insufficient_data"
    assert all("single_class" in fold["blockers"] for fold in result["folds"])


def test_walk_reads_a_disposable_copy_only(tmp_path):
    db = tmp_path / "empty.db"
    with closing(LearningStore(str(db))):
        pass
    before = db.read_bytes()
    assert from_database(db)["status"] == "insufficient_data"
    assert db.read_bytes() == before
    with pytest.raises(FileNotFoundError):
        from_database(tmp_path / "absent.db")
    replay(tmp_path, [setup(), quote(100., 1), quote(99., 2)])
    db = tmp_path / "run" / "base" / "baseline" / "ledger.db"
    with closing(sqlite3.connect(db)) as conn:
        strategy = conn.execute("SELECT strategy_version FROM paper_trades").fetchone()[0]
    assert from_database(db, strategy=strategy)["eligible_rows"] == 1


def test_shadow_tp_first_uses_decisive_fills_and_train_only_baselines():
    data = dataset()
    data["plan_status"] = np.where(data.fill_label == 0, "NO_FILL_EXPIRED",
                                   np.where(data.profit_label == 1, "TP1", "SL"))
    data.loc[data.index % 11 == 0, "plan_status"] = "TIME_STOP"
    for fold in walk_forward(data)["folds"]:
        tp = fold["tp_before_sl"]
        assert tp["status"] == "shadow" and tp["censored"] > 0
        assert all(0 <= tp[k] <= 1 for k in ("brier", "constant_brier"))
        assert 0 <= fold["fill_constant_brier"] <= 1 and 0 <= fold["profit_constant_brier"] <= 1
        assert fold["expected_net_r_mae"] >= 0 and fold["constant_net_r_mae"] >= 0


def test_job_reasons_are_counted_by_component(tmp_path):
    from learning.wave.training import diagnostics
    with closing(LearningStore(str(tmp_path/"empty.db"))) as store:
        with store._connect() as conn:
            conn.execute("INSERT INTO training_jobs(job_id,job_type,scheduled_for_ms,trigger_source,status,"
                         "started_at_ms,created_at_ms,updated_at_ms,result_json) VALUES"
                         "('abc','daily',1,'timer','SKIPPED',2,2,3,?)",
                         (json.dumps(dict(reason="no_labels",economic_setup_shadow={"reason":"need_200_filled_outcomes"})),))
        diag = diagnostics(store, "v")
        assert diag["strategy_model_runs"] == diag["all_model_runs"] == 0
        assert diag["skipped_reasons"] == {"primary.no_labels":1,
                                           "economic_setup_shadow.need_200_filled_outcomes":1}
