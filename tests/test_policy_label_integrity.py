"""Synthetic, isolated regression tests for the December label audit."""
from dataclasses import replace
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from config import TRADE_LIFECYCLE
from learning.storage import signals
from learning.store import LearningStore


START = 1_700_000_100_000
STEP = 900_000
POLICY = replace(TRADE_LIFECYCLE, policy_version="confirmed-partial-v1",
                 require_retest_confirmation=True, partial_tp_fraction=.5, partial_tp_r=.8,
                 entry_expiry_bars=8, confirmation_max_bars=2)


def _sample(store, decision=None):
    plan = SimpleNamespace(side="LONG", entry_low=99.8, entry_high=100.2,
                           entry=100., stop_loss=99., take_profit_1=102.)
    return store.upsert_signal_sample(
        exchange="binance", symbol="TEST/USDT", timeframe="15m", event_time_ms=START,
        strategy_version="v1", features={"trend_score": 62.}, total_score=62.,
        verdict="STRONG_BULLISH", current_price=100., atr=1., trade_plan=plan,
        actionable=True, plan_decided_at_ms=decision)


@pytest.fixture
def sample(tmp_path, monkeypatch):
    store = LearningStore(str(tmp_path / "sample.db"))
    monkeypatch.setattr(signals, "TRADE_LIFECYCLE", POLICY)
    assert _sample(store, START+420_000) == 1
    with store._connect() as conn:
        for i in range(8):
            values = (99.9, 100.1, 99.7, 100.05) if not i else (101., 102.4, 100.9, 102.)
            conn.execute("INSERT INTO bars VALUES (?,?,?,?,?,?,?,?,?,?)",
                         ("binance", "TEST/USDT", "15m", START+i*STEP, *values, 1000., START))
    return store


def _row(store):
    with store._connect() as conn:
        return dict(conn.execute("SELECT * FROM signal_samples").fetchone())


def test_plan_freezes_first_policy_and_decision_across_restart(sample):
    before = _row(sample)
    assert json.loads(before["plan_policy_json"])["partial_tp_r"] == .8
    assert before["plan_decided_at_ms"] == START+420_000
    with patch.object(signals, "TRADE_LIFECYCLE", replace(POLICY, policy_version="new-policy")):
        assert _sample(sample, START+840_000) == 0
        assert _row(sample) == before
        sample.resolve_pending(8, 1.)
    row = _row(sample)
    assert row["plan_status"] == "NO_FILL_EXPIRED"
    assert row["fill_time_ms"] is None
    assert row["label_status"] == "RESOLVED"
    assert _sample(sample) == 0
    assert sample.load_plan_outcomes(plan_policy_version=POLICY.policy_version).iloc[0].plan_status == "NO_FILL_EXPIRED"
    # A deliberate comparison policy must respect the same decision clock.
    sample.replay_plan_policy(8, policy=replace(POLICY, policy_version="other"))
    assert sample.load_plan_outcomes(plan_policy_version="other").iloc[0].plan_status == "NO_FILL_EXPIRED"


@pytest.mark.parametrize("frozen", [None, "{}", "{", '{"policy_version":"confirmed-partial-v1"}'])
def test_missing_or_invalid_snapshot_cannot_fall_back_to_touch(sample, frozen):
    with sample._connect() as conn:
        conn.execute("UPDATE signal_samples SET plan_policy_json=?", (frozen,))
    with patch.object(signals, "TRADE_LIFECYCLE", replace(POLICY, policy_version="new-policy")):
        sample.resolve_pending(8, 1.)
    row = _row(sample)
    assert row["plan_status"] == "QUARANTINED_POLICY"
    assert row["label_status"] == "RESOLVED"  # independent direction label
    assert row["fill_time_ms"] is None
    assert sample.load_plan_outcomes(plan_policy_version=POLICY.policy_version).empty


def test_compatibility_is_explicit_and_frozen_settings_win(sample):
    row = _row(sample)
    row["plan_decided_at_ms"] = None
    bars = [dict(event_time_ms=START+i*STEP, open=100.15, high=100.25, low=99.9, close=100.)
            for i in range(8)]
    bars[1:] = [dict(event_time_ms=START+i*STEP, open=101., high=102.4, low=100.9, close=102.)
                for i in range(1, 8)]
    with patch.object(signals, "TRADE_LIFECYCLE", replace(POLICY, require_retest_confirmation=False)):
        assert signals.plan_path(row, bars)["plan_status"] == "NO_CONFIRMATION_EXPIRED"
    row.update(plan_policy_version="legacy-touch-v1", plan_policy_json=None)
    assert signals.plan_path(row, bars)["plan_status"] == "TP1"


def test_filtered_legacy_mislabels_are_preserved_in_storage(sample):
    with sample._connect() as conn:
        sample._write_plan_evaluation(conn, _row(sample)["sample_id"], POLICY.policy_version,
                                      {"plan_status": "TP1", "fill_time_ms": START+STEP,
                                       "outcome_time_ms": START+2*STEP, "plan_r_multiple": 2.})
    assert sample.load_plan_outcomes(plan_policy_version=POLICY.policy_version).empty
    with sample._connect() as conn:
        assert conn.execute("SELECT count(*) FROM plan_evaluations").fetchone()[0] == 1
        conn.execute("UPDATE plan_evaluations SET confirmation_time_ms=fill_time_ms")
    assert len(sample.load_plan_outcomes(plan_policy_version=POLICY.policy_version)) == 1
