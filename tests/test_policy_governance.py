import tempfile
import unittest

import pytest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from config import ExecutionLabConfig, PolicyGovernanceConfig, RegimeEvaluationConfig
from learning.execution.replay import POLICY_DEFAULTS
from learning.governance.policy_governance import DAY_MS, PolicyGovernance
from learning.governance.policy_registry import encode
from learning.store import LearningStore
from test_execution_replay import START, INTERVAL, bars_fixture, insert_plan, plan_fixture


class PolicyGovernanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = LearningStore(str(Path(self.tmp.name) / "registry.db"))
        self.learning = SimpleNamespace(strategy_version="test-strategy", fee_bps_per_side=4,
                                        slippage_bps_per_side=2, funding_bps_per_8h=1)
        self.lifecycle = SimpleNamespace(policy_version="test-policy", **POLICY_DEFAULTS)
        self.config = replace(PolicyGovernanceConfig(), min_shadow_pairs=4, min_canary_pairs=4,
            min_filled=2, min_signal_times=4, min_days=3, min_regime_pairs=2,
            canary_percent=50, rollback_min_pairs=3, rollback_window=10, max_stale_days=10)
        self.g = self.manager()
        self.candidate = {**POLICY_DEFAULTS, "entry_confirmation_mode": "directional_zone"}

    def tearDown(self):
        self.tmp.cleanup()

    def manager(self):
        return PolicyGovernance(self.store, self.learning, self.lifecycle, self.config,
                                ExecutionLabConfig(), RegimeEvaluationConfig())

    def register(self):
        return self.g.register("zone", self.candidate, now_ms=START)

    def seed_pairs(self, *, candidate_utility=0.3, regime="TREND_UP__NORMAL_VOL", assigned=True):
        state = self.g.status(now_ms=START)["state"]
        start = state["phase_started_at_ms"]
        base = state["previous_id"] if state["phase"] == "monitoring" else state["champion_id"]
        candidate = state["champion_id"] if state["phase"] == "monitoring" else state["challenger_id"]
        for index in range(4):
            timestamp = start + index * DAY_MS
            pid = f"epoch-{state['epoch']}-{index}"
            plan = plan_fixture(pid, timestamp)
            insert_plan(self.store, plan)
            baseline = {"terminal": True, "filled": True, "utility_r": 0.1,
                        "outcome_time_ms": timestamp+3*INTERVAL}
            challenger = {**baseline, "utility_r": candidate_utility}
            with self.store._connect() as conn:
                conn.execute("""INSERT INTO shadow_policy_pairs
                    (strategy,epoch,paper_trade_id,baseline_id,candidate_id,assigned_id,signal_time_ms,
                     mature_at_ms,plan_json,regime,status,baseline_json,candidate_json,evaluated_at_ms)
                     VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (state["strategy"], state["epoch"], pid, base, candidate,
                     candidate if assigned else base, timestamp, timestamp+4*INTERVAL, encode(plan),
                     regime, "terminal", encode(baseline), encode(challenger), timestamp+4*INTERVAL))
        return start + 3*DAY_MS + 5*INTERVAL

    def test_register_is_immutable_idempotent_and_uses_frozen_scenario(self):
        first = self.register()
        second = self.g.register("new label", self.candidate, now_ms=START+100)
        self.assertEqual(first["state"]["challenger_id"], second["state"]["challenger_id"])
        self.assertEqual(first["state"]["epoch"], second["state"]["epoch"])
        self.assertEqual(len(first["events"]), len(second["events"]))
        with self.store._connect() as conn:
            a = self.g.registry.policy(conn, first["state"]["champion_id"])
            b = self.g.registry.policy(conn, first["state"]["challenger_id"])
        self.assertEqual(a["scenario"], b["scenario"])
        with self.assertRaises(ValueError):
            self.g.register("other", {**self.candidate, "time_stop_bars": 6}, now_ms=START+200)

    def test_empty_or_forged_cached_report_cannot_promote(self):
        self.register()
        self.store.set_metadata("policy_governance_latest:test-strategy", '{"promotion_eligible":true}')
        with self.assertRaisesRegex(ValueError, "Promotion blocked"):
            self.g.promote("canary", now_ms=START+100)
        self.assertEqual(self.g.status()["status"], "shadow")

    def test_full_stage_transitions_require_new_cohorts_and_rollback_survives_restart(self):
        initial = self.register()["state"]["champion_id"]
        now = self.seed_pairs()
        canary = self.g.promote("canary", now_ms=now)
        self.assertEqual(canary["evidence"]["matched_pairs"], 0)
        with self.assertRaises(ValueError):
            self.g.promote("champion", now_ms=now)
        now = self.seed_pairs()
        promoted = self.g.promote("champion", now_ms=now)
        self.assertNotEqual(promoted["state"]["champion_id"], initial)
        self.assertEqual(promoted["state"]["previous_id"], initial)
        restored = self.manager().rollback("operator test", now_ms=now+1)
        self.assertEqual(restored["state"]["champion_id"], initial)
        self.assertEqual(restored["status"], "idle")
        self.assertEqual(restored["events"][0]["event_type"], "rollback")

    def test_canary_gate_only_uses_assigned_subset(self):
        self.register()
        now = self.seed_pairs()
        self.g.promote("canary", now_ms=now)
        now = self.seed_pairs(assigned=False)
        with self.assertRaises(ValueError):
            self.g.promote("champion", now_ms=now)
        self.assertEqual(self.g.status(now_ms=now)["evidence"]["matched_pairs"], 0)

    def test_automatic_rollback_on_post_promotion_degradation(self):
        original = self.register()["state"]["champion_id"]
        now = self.seed_pairs()
        self.g.promote("canary", now_ms=now)
        now = self.seed_pairs()
        self.g.promote("champion", now_ms=now)
        now = self.seed_pairs(candidate_utility=-0.5)
        result = self.g.run(now_ms=now)
        self.assertEqual(result["status"], "idle")
        self.assertEqual(result["state"]["champion_id"], original)
        self.assertIn("paired_utility_degradation", result["events"][0]["details_json"])

    def test_stale_canary_rolls_back(self):
        self.register()
        now = self.seed_pairs()
        self.g.promote("canary", now_ms=now)
        result = self.g.run(now_ms=now+11*DAY_MS)
        self.assertEqual(result["status"], "idle")
        self.assertIn("stale_forward_evidence", result["events"][0]["details_json"])

    def test_unknown_regime_cannot_pass_gates(self):
        self.register()
        now = self.seed_pairs(regime="UNKNOWN")
        with self.assertRaisesRegex(ValueError, "regime"):
            self.g.promote("canary", now_ms=now)

    def test_unenrolled_backlog_blocks_promotion(self):
        self.register()
        now = self.seed_pairs()
        insert_plan(self.store, plan_fixture("not-yet-enrolled", START+INTERVAL))
        with self.assertRaisesRegex(ValueError, "enrollment_caught_up"):
            self.g.promote("canary", now_ms=now)

    def test_real_replay_is_prospective_bounded_and_does_not_rewrite_paper(self):
        self.register()
        old = plan_fixture("old", START-10*INTERVAL)
        wrong = {**plan_fixture("wrong", START+INTERVAL), "strategy_version": "other"}
        new = plan_fixture("new", START+INTERVAL)
        for plan in (old, wrong, new):
            insert_plan(self.store, plan)
        bars = bars_fixture(START+INTERVAL)
        with self.store._connect() as conn:
            for b in bars:
                conn.execute("INSERT INTO bars VALUES (?,?,?,?,?,?,?,?,?,?)",
                    ("binance", "BTC/USDT", "15m", b["event_time_ms"], b["open"], b["high"],
                     b["low"], b["close"], b["volume"], START))
            before = [tuple(r) for r in conn.execute("SELECT * FROM paper_trades ORDER BY paper_trade_id")]
        now = START+6*INTERVAL
        result = self.g.run(now_ms=now)
        self.assertEqual(result["evidence"]["matched_pairs"], 1)
        with self.store._connect() as conn:
            pair = dict(conn.execute("SELECT * FROM shadow_policy_pairs").fetchone())
            self.assertEqual(pair["paper_trade_id"], "new")
            after = [tuple(r) for r in conn.execute("SELECT * FROM paper_trades ORDER BY paper_trade_id")]
        self.assertEqual(before, after)
        repeated = self.g.run(now_ms=now+1)
        self.assertEqual(repeated["evidence"]["matched_pairs"], 1)
        with self.store._connect() as conn:
            self.assertEqual(pair["evaluated_at_ms"], conn.execute("SELECT evaluated_at_ms FROM shadow_policy_pairs").fetchone()[0])

    def test_two_registration_writers_cannot_replace_each_other(self):
        self.g._ensure(START)
        def register(index):
            try:
                return self.g.register(str(index), {**self.candidate, "time_stop_bars": 6+index}, now_ms=START)
            except ValueError:
                return None
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(register, (0, 1)))
        self.assertEqual(sum(r is not None for r in results), 1)
        with self.store._connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM shadow_policies").fetchone()[0], 2)

    def test_policy_version_change_and_touch_only_are_rejected(self):
        self.register()
        self.g.lifecycle = SimpleNamespace(**{**vars(self.lifecycle), "policy_version": "new"})
        with self.assertRaises(ValueError):
            self.g.run(now_ms=START+1)
        self.g.lifecycle = self.lifecycle
        self.g.rollback("cancel", now_ms=START+2)
        with self.assertRaises(ValueError):
            self.g.register("touch", {**self.candidate, "require_retest_confirmation": False}, now_ms=START+3)

    def test_reusing_label_with_new_gate_starts_a_new_prospective_window(self):
        self.lifecycle.min_net_risk_reward = 1.2
        self.g = self.manager()
        original = self.register()
        self.lifecycle = SimpleNamespace(**{**vars(self.lifecycle), "min_net_risk_reward": 1.4})
        changed = self.manager().run(now_ms=START+1)
        self.assertEqual(changed["status"], "idle")
        self.assertNotEqual(original["registry_key"], changed["registry_key"])
        self.assertEqual(self.g.status()["state"], original["state"])
        with self.assertRaisesRegex(ValueError, "source policy"):
            self.manager().register("invalid", dict(self.candidate, policy_version="unrelated"), now_ms=START+2)

    def test_disabled_research_does_not_validate_unsupported_policy_at_startup(self):
        self.lifecycle.require_retest_confirmation = False
        self.config = replace(self.config, enabled=False)
        self.assertEqual(self.manager().run()["status"], "disabled")

    def test_schema_initialization_is_idempotent(self):
        report = self.register()
        self.store.initialize()
        restarted = self.manager().status(now_ms=START)
        self.assertEqual(report["state"], restarted["state"])

    def test_corrupted_artifact_triggers_automatic_canary_rollback(self):
        original = self.register()["state"]["champion_id"]
        now = self.seed_pairs()
        canary = self.g.promote("canary", now_ms=now)
        with self.store._connect() as conn:
            conn.execute("UPDATE shadow_policies SET payload_json='{}' WHERE policy_id=?",
                         (canary["state"]["challenger_id"],))
        result = self.g.run(now_ms=now+1)
        self.assertEqual(result["status"], "idle")
        self.assertEqual(result["state"]["champion_id"], original)
        self.assertIn("artifact_integrity_error", result["events"][0]["details_json"])

    def test_old_worker_cannot_write_results_after_operator_rollback(self):
        self.register()
        insert_plan(self.store, plan_fixture("race", START+INTERVAL))
        def rollback_during_read(store, plans, now):
            self.g.rollback("operator won", now_ms=now)
            return {"race": bars_fixture(START+INTERVAL)}
        with patch("learning.governance.policy_governance.load_paths", side_effect=rollback_during_read):
            result = self.g.run(now_ms=START+6*INTERVAL)
        self.assertEqual(result["status"], "idle")
        with self.store._connect() as conn:
            row = conn.execute("SELECT status,baseline_json FROM shadow_policy_pairs").fetchone()
            self.assertEqual(tuple(row), ("pending", None))

    def test_monitoring_completion_keeps_champion_and_allows_next_challenger(self):
        self.register()
        now = self.seed_pairs()
        self.g.promote("canary", now_ms=now)
        now = self.seed_pairs()
        champion = self.g.promote("champion", now_ms=now)["state"]["champion_id"]
        now = self.seed_pairs()
        result = self.g.promote("complete", now_ms=now)
        self.assertEqual(result["status"], "idle")
        self.assertEqual(result["state"]["champion_id"], champion)
        next_result = self.g.register("next", {**self.candidate, "time_stop_bars": 16}, now_ms=now+1)
        self.assertEqual(next_result["state"]["champion_id"], champion)


def test_registry_preserves_legacy_and_isolates_policy_cohorts(tmp_path):
    from learning.governance.policy_registry import PolicyRegistry
    from learning.governance.policy_governance import load_latest_policy_governance
    from learning.execution.replay import ExecutionScenario, policy_snapshot
    store = LearningStore(str(tmp_path / "upgrade.db"))
    learning = SimpleNamespace(strategy_version="test-strategy", fee_bps_per_side=4,
                               slippage_bps_per_side=2, funding_bps_per_8h=1)
    config = replace(PolicyGovernanceConfig(), enabled=True)
    old = SimpleNamespace(policy_version="confirmed-partial-v1", **POLICY_DEFAULTS)
    new = SimpleNamespace(policy_version="rr-adaptive-exit-v1", min_net_risk_reward=1.2,
                          wave_min_zone_atr=.1, **POLICY_DEFAULTS)
    legacy = PolicyRegistry(store, learning.strategy_version)
    original = legacy.ensure(old, ExecutionScenario(), config, RegimeEvaluationConfig(), START)
    # A scoped registry for the same version must never overwrite the old pointer.
    old_manager = PolicyGovernance(store, learning, old, config)
    assert old_manager.status()["status"] == "not_initialized"
    def manager(policy):
        return PolicyGovernance(store, learning, policy, config)

    current = manager(new)
    new_state = current.run(now_ms=START+1)["state"]
    assert original["champion_id"] != new_state["champion_id"]
    assert policy_snapshot(new) != policy_snapshot(old)
    current.register("zone", {"entry_confirmation_mode": "directional_zone"}, now_ms=START+2)
    for name, policy in (("other", old), ("expected", new), ("other-strategy", new)):
        row = plan_fixture(name, START+INTERVAL)
        row["policy_version"] = policy.policy_version
        if name == "other-strategy":
            row["strategy_version"] = "different"
        insert_plan(store, row)
    for i in range(2):
        report = manager(new).run(now_ms=START+2*INTERVAL+i)
        assert report["status"] == "shadow" and not report["auto_promote"]
        assert report["evidence"]["gates"]["enrollment_caught_up"]
        assert report["strategy_version"] == learning.strategy_version
    with store._connect() as conn:
        assert legacy.state(conn) == original
        assert conn.execute("SELECT count(*) FROM shadow_policy_state").fetchone()[0] == 2
        assert [r[0] for r in conn.execute("SELECT paper_trade_id FROM shadow_policy_pairs")] == ["expected"]
        assert conn.execute("SELECT count(*) FROM shadow_policy_events").fetchone()[0] == 3
        for key in ["champion_id", "challenger_id"]:
            data = current.registry.policy(conn, report["state"][key])
            assert data["strategy"] == "test-strategy"
            assert data["policy"]["partial_mode"] == "adaptive"
            assert data["policy"]["min_net_risk_reward"] == 1.2
            assert data["policy"]["wave_min_zone_atr"] == .1
    assert load_latest_policy_governance(store, "test-strategy", new)["state"] == report["state"]
    assert load_latest_policy_governance(store, "test-strategy", old) is None
    with pytest.raises(ValueError, match="source policy"):
        current.registry.ensure(old, ExecutionScenario(), config, RegimeEvaluationConfig(), START)


if __name__ == "__main__":
    unittest.main()
