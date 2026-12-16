import json
import types
import unittest

import pandas as pd

from learning.labs.exit_policy import ExitPolicyLab


class _MemoryStore:
    def __init__(self, baseline):
        self.frames = {"active-v1": baseline}
        self.metadata = {}
        self.replayed = []

    def load_plan_outcomes(self, *, plan_policy_version=None):
        return self.frames.get(plan_policy_version, pd.DataFrame()).copy()

    def replay_plan_policy(self, horizon_bars, *, policy):
        self.replayed.append(policy.name)
        base = self.frames["active-v1"].copy()
        research_mask = base["event_time_ms"] < base["event_time_ms"].iloc[42]
        values = {
            "balanced_protect": (0.30, 0.25),
            "early_protect": (0.20, -0.10),
            "patient_runner": (0.10, 0.05),
            # rr-guard candidates keep the whole position to the target.
            "rr_full_target_no_be": (0.15, 0.12),
            "rr_full_target_late_be": (0.12, 0.08),
            "rr_full_target_patient": (0.08, 0.05),
        }[policy.name]
        base.loc[research_mask, "plan_r_multiple"] = values[0]
        base.loc[~research_mask, "plan_r_multiple"] = values[1]
        base["plan_status"] = "TP1"
        base["plan_policy_version"] = policy.policy_version
        self.frames[policy.policy_version] = base
        return {
            "policy_version": policy.policy_version,
            "eligible": len(base),
            "evaluated": len(base),
            "waiting": 0,
            "invalid_gap": 0,
        }

    def set_metadata(self, key, value):
        self.metadata[key] = value

    def get_metadata(self, key):
        return self.metadata.get(key)


def _frame(rows=60):
    start = 1_700_000_000_000
    return pd.DataFrame(
        {
            "event_time_ms": [start + index * 86_400_000 for index in range(rows)],
            "strategy_version": ["strategy-v1"] * rows,
            "plan_policy_version": ["active-v1"] * rows,
            "plan_status": ["TP1"] * rows,
            "plan_r_multiple": [0.05] * rows,
            "side": ["LONG"] * rows,
            "timeframe": ["15m"] * rows,
            "actual_entry_price": [100.0] * rows,
            "entry_price": [100.0] * rows,
            "stop_loss": [99.0] * rows,
            "take_profit_1": [102.0] * rows,
            "fill_time_ms": [start + index * 86_400_000 for index in range(rows)],
            "outcome_time_ms": [
                start + index * 86_400_000 + 900_000 for index in range(rows)
            ],
            "holding_bars": [1] * rows,
            "wait_bars": [1] * rows,
            "mfe_pct": [1.0] * rows,
            "mae_pct": [-0.2] * rows,
        }
    )


class ExitPolicyLabTests(unittest.TestCase):
    def _lab(self, store, *, minimum=20, min_net_rr=None):
        learning = types.SimpleNamespace(
            strategy_version="strategy-v1",
            label_timeframe="15m",
            label_horizon_bars=48,
            fee_bps_per_side=0.0,
            slippage_bps_per_side=0.0,
            funding_bps_per_8h=0.0,
        )
        lifecycle = types.SimpleNamespace(
            policy_version="active-v1",
            require_retest_confirmation=True,
            entry_expiry_bars=8,
            confirmation_max_bars=2,
            partial_tp_r=0.8,
            partial_tp_fraction=0.5,
            break_even_trigger_r=1.0,
            time_stop_bars=12,
            time_stop_min_mfe_r=0.3,
        )
        if min_net_rr is not None:
            lifecycle.min_net_risk_reward = min_net_rr
        config = types.SimpleNamespace(
            enabled=True,
            lab_version="test-lab-v1",
            research_fraction=0.70,
            min_total_filled=minimum,
            min_research_filled=10,
            min_holdout_filled=10,
            min_holdout_improvement_r=0.05,
            min_holdout_profit_factor=1.0,
            max_drawdown_worsening_r=0.5,
        )
        return ExitPolicyLab(store, learning, lifecycle, config)

    def test_selects_on_research_then_requires_holdout_gates(self):
        store = _MemoryStore(_frame())
        report = self._lab(store).run()

        self.assertEqual(report["status"], "candidate_ready")
        self.assertEqual(
            report["selected_candidate"]["name"], "balanced_protect"
        )
        self.assertGreater(report["holdout_average_net_r_delta"], 0.05)
        self.assertTrue(all(report["gates"].values()))
        self.assertFalse(report["auto_applied"])
        self.assertGreater(report["split"]["purge_ms"], 0)
        saved = json.loads(store.metadata["exit_policy_lab_latest:strategy-v1"])
        self.assertEqual(saved["status"], "candidate_ready")

    def test_minimum_net_rr_selects_among_candidates_that_keep_the_target(self):
        store = _MemoryStore(_frame())
        report = self._lab(store, min_net_rr=1.2).run()

        self.assertEqual(report["status"], "candidate_ready")
        self.assertEqual(report["selected_candidate"]["name"], "rr_full_target_no_be")
        flags = {item["name"]: item["min_rr_compliant"] for item in report["candidates"]}
        self.assertFalse(flags["balanced_protect"])
        self.assertTrue(flags["rr_full_target_no_be"])

    def test_small_sample_does_not_replay_candidates(self):
        store = _MemoryStore(_frame(8))
        report = self._lab(store, minimum=20).run()

        self.assertEqual(report["status"], "insufficient_data")
        self.assertEqual(report["decision_reason"], "not_enough_filled_outcomes")
        self.assertEqual(store.replayed, [])


if __name__ == "__main__":
    unittest.main()

