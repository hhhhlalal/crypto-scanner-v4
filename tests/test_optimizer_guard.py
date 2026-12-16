import json

from learning.tracking.candle_evaluation import realized_funding_sum
from learning.wave.optimizer.guard import Guard, integrity
from learning.wave.metrics import DAY
from tests.test_optimizer_entry import BAR, T
from tests.test_trade_optimizer import mini, sample


def test_health_blocks_no_learning_or_changes_to_active_case(tmp_path):
    walk = mini(tmp_path)
    for i, change in enumerate(
        (
            {"shadow_blocks": ["server_clock_unverified"]},
            {"ledger_ok": None},
            {"shadow_blocks": None},
            {"pending_gap": True},
            {},
            {"settings_sha256": "different"},
        )
    ):
        c = sample(i)
        settings = json.loads(c.row["wave_context_json"])
        c.row["wave_context_json"] = json.dumps(dict(settings, **change))
        walk.process(c, c, T + DAY * i + 12 * BAR, train=True, score=True)
    walk.flush(T + 7 * DAY)
    assert walk.history.baseline.n == 1
    assert walk.guard.report()["blocked"] == {
        "health_server_clock_unverified": 1,
        "unverified_ledger_or_gap": 2,
        "missing_health": 1,
        "settings_changed": 1,
    }
    assert all(p["fill_time_ms"] is None for p in walk.selected.values())


def test_guard_frozen_estimates_wait_for_labels_then_stay_flat(tmp_path):
    runs = []
    for _ in range(2):
        walk = mini(tmp_path)
        for i in range(9):
            case = sample(i, 2 <= i < 7)
            walk.process(case, case, T + DAY * i + 12 * BAR, train=i < 2, score=i >= 2)
        assert walk.history.baseline.n == 2
        assert walk.guard.trip["reason"] == "loss_streak"
        assert walk.guard.trip["known_at_ms"] == T + 6 * DAY + 12 * BAR
        assert walk.selected["test6"]["net_r"] < 0
        assert walk.selected["test7"]["reason"] == walk.selected["test8"]["reason"] == "guard_paused"
        assert walk.reference["test7"]["net_r"] > 0
        runs.append(walk.guard.report())
        walk.tracker.store.close()
    assert runs[0] == runs[1]


def test_nonfills_and_unknown_paths_are_distinct():
    guard = Guard()
    base = {"net_r": 0.2}
    for i in range(50):
        guard.observe(i, {"plan_status": "UNKNOWN"}, base)
    assert not guard.trip and guard.observations == 0
    for i in range(50):
        guard.observe(50 + i, {"plan_status": "SKIP", "fill_time_ms": None, "net_r": 0}, base)
    assert guard.trip == {"known_at_ms": 99, "reason": "lagging_E0", "observations": 50}
    guard = Guard()
    for i in range(50):
        guard.observe(
            i,
            {"plan_status": "SL" if i % 2 else "TP1", "fill_time_ms": i, "net_r": -1 if i % 2 else 1},
            {"net_r": 0},
        )
    assert guard.trip["reason"] == "nonpositive_net"


def test_integrity_is_a_final_audit():
    checks = integrity(
        {"source_ledger": {"status": "unverified"}},
        {
            "parity": {"discrepancies": {"net_r": 1}},
            "paired_setups": 1,
            "book": {"reconciled": True, "status": "shadow"},
            "baseline_book": {"reconciled": True, "status": "missing_marks"},
        },
    )
    assert checks == ["source_ledger_unverified", "E0_discrepancy", "baseline_book_unverified"]


def test_later_funding_data_cannot_change_earlier_coverage(tmp_path):
    tracker = mini(tmp_path).tracker
    row = sample(0).row
    with tracker.store._connect() as conn:
        conn.execute(
            "INSERT INTO funding_rates VALUES (?,?,?,?,?,?)",
            ("binance", row["symbol"], T + 20 * BAR, 0.002, None, T + 20 * BAR),
        )
    assert realized_funding_sum(tracker, row, T, T + 5 * BAR) == 0
    row["_research_horizon_ms"] = T + 12 * BAR
    assert realized_funding_sum(tracker, row, T, T + 5 * BAR) is None
