import json
import tempfile
import types
import unittest

import pandas as pd

from learning.labs.entry_policy import EntryPolicyLab, _diagnostics
from learning.store import LearningStore
from learning.tracking.trade_lifecycle import simulate_retest_plan


def _policy(mode="directional_midpoint", *, expiry=1):
    return types.SimpleNamespace(
        policy_version=f"test-{mode}",
        require_retest_confirmation=True,
        entry_confirmation_mode=mode,
        entry_expiry_bars=expiry,
        confirmation_max_bars=1,
        partial_tp_r=0.8,
        partial_tp_fraction=0.5,
        break_even_trigger_r=1.0,
        time_stop_bars=6,
        time_stop_min_mfe_r=0.3,
    )


def _future(start_ms):
    return [
        {
            "event_time_ms": start_ms,
            "open": 99.40,
            "high": 100.20,
            "low": 99.00,
            "close": 99.80,
            "volume": 1000.0,
        },
        {
            "event_time_ms": start_ms + 3_600_000,
            "open": 99.80,
            "high": 104.20,
            "low": 99.70,
            "close": 103.80,
            "volume": 1200.0,
        },
        {
            "event_time_ms": start_ms + 7_200_000,
            "open": 103.80,
            "high": 104.00,
            "low": 103.20,
            "close": 103.50,
            "volume": 800.0,
        },
        {
            "event_time_ms": start_ms + 10_800_000,
            "open": 103.50,
            "high": 103.70,
            "low": 103.00,
            "close": 103.20,
            "volume": 700.0,
        },
    ]


def _plan(start_ms):
    return {
        "exchange": "binance",
        "symbol": "BTC/USDT",
        "timeframe": "1h",
        "event_time_ms": start_ms,
        "tracking_horizon_bars": 4,
        "side": "LONG",
        "entry_low": 99.0,
        "entry_high": 101.0,
        "entry_price": 100.0,
        "stop_loss": 98.0,
        "take_profit_1": 104.0,
        "funding_rate": 0.0,
        "funding_interval_hours": 8.0,
    }


class EntryConfirmationModeTests(unittest.TestCase):
    def test_directional_zone_is_research_extension_and_default_stays_strict(self):
        start = 1_700_000_000_000
        plan = _plan(start)
        strict_without_new_field = types.SimpleNamespace(
            policy_version="legacy-compatible",
            require_retest_confirmation=True,
            entry_expiry_bars=1,
            confirmation_max_bars=1,
            partial_tp_r=0.8,
            partial_tp_fraction=0.5,
            break_even_trigger_r=1.0,
            time_stop_bars=6,
            time_stop_min_mfe_r=0.3,
        )
        strict = simulate_retest_plan(
            plan,
            _future(start),
            interval_ms=3_600_000,
            policy=strict_without_new_field,
        )
        relaxed = simulate_retest_plan(
            plan,
            _future(start),
            interval_ms=3_600_000,
            policy=_policy("directional_zone"),
        )

        self.assertEqual(strict["plan_status"], "NO_CONFIRMATION_EXPIRED")
        self.assertEqual(relaxed["plan_status"], "TP1")
        self.assertEqual(relaxed["actual_entry_price"], 99.8)

    def test_unknown_confirmation_mode_fails_closed(self):
        start = 1_700_000_000_000
        result = simulate_retest_plan(
            _plan(start),
            _future(start),
            interval_ms=3_600_000,
            policy=_policy("future_magic"),
        )
        self.assertEqual(result["plan_status"], "INVALID_PLAN")


class _MemoryStore:
    def __init__(self, rows):
        self.plans = pd.DataFrame.from_records(rows)
        self.metadata = {}
        self.load_bars_calls = 0
        bars = {}
        for row in rows:
            for bar in _future(int(row["event_time_ms"])):
                bars[int(bar["event_time_ms"])] = bar
        self.bars = bars

    def load_paper_trade_plans(self, **_kwargs):
        return self.plans.copy()

    def load_bars(
        self, _exchange, _symbol, _timeframe, *, start_ms=None, end_ms=None
    ):
        self.load_bars_calls += 1
        records = [
            value
            for key, value in sorted(self.bars.items())
            if (start_ms is None or key >= start_ms)
            and (end_ms is None or key <= end_ms)
        ]
        frame = pd.DataFrame.from_records(records)
        frame.index = pd.to_datetime(frame.pop("event_time_ms"), unit="ms", utc=True)
        return frame

    def set_metadata(self, key, value):
        self.metadata[key] = value

    def get_metadata(self, key):
        return self.metadata.get(key)


def _paper_rows(count=60, *, spacing_ms=86_400_000):
    start = 1_700_000_000_000
    rows = []
    for index in range(count):
        event_ms = start + index * spacing_ms
        row = {
            **_plan(event_ms),
            "paper_trade_id": f"trade-{index}",
            "strategy_version": "strategy-v1",
            "source_policy_version": "active-v1",
            "observed_plan_status": "NO_CONFIRMATION_EXPIRED",
            "observed_plan_r_multiple": 0.0,
            "observed_fill_time_ms": None,
            "observed_outcome_time_ms": event_ms,
        }
        rows.append(row)
    return rows


class EntryPolicyLabTests(unittest.TestCase):
    def test_diagnostics_report_both_no_touch_and_confirmation_bottlenecks(self):
        notes = _diagnostics(
            {
                "terminal_plans": 170,
                "filled": 9,
                "fill_rate": 9 / 170,
                "no_touch_rate": 87 / 170,
                "touched_no_confirmation": 74,
                "touched_no_confirmation_rate": 74 / 170,
                "confirmation_rate_after_touch": 9 / 83,
                "average_net_r": 0.34,
            }
        )

        self.assertTrue(any("không chạm vùng entry" in note for note in notes))
        self.assertTrue(any("Gate xác nhận" in note for note in notes))
        self.assertTrue(any("Fill dưới 10%" in note for note in notes))

    def _lab(self, store, *, minimum=40, preview=False):
        learning = types.SimpleNamespace(
            strategy_version="strategy-v1",
            fee_bps_per_side=0.0,
            slippage_bps_per_side=0.0,
            funding_bps_per_8h=0.0,
        )
        lifecycle = _policy("directional_midpoint")
        lifecycle.policy_version = "active-v1"
        config = types.SimpleNamespace(
            enabled=True,
            lab_version="entry-test-v1",
            research_fraction=0.70,
            min_total_terminal=minimum,
            min_research_terminal=20,
            min_holdout_terminal=10,
            min_research_filled=10,
            min_holdout_filled=5,
            preview_enabled=preview,
            preview_min_total_terminal=40,
            preview_min_observation_days=7.0,
            preview_min_research_terminal=20,
            preview_min_research_filled=5,
            min_holdout_fill_rate_lift=0.02,
            min_holdout_utility_improvement_r=0.01,
            max_holdout_filled_expectancy_degradation_r=0.05,
            min_holdout_profit_factor=1.0,
            max_drawdown_worsening_r=0.5,
        )
        return EntryPolicyLab(store, learning, lifecycle, config)

    def test_early_preview_replays_research_but_keeps_holdout_locked(self):
        store = _MemoryStore(_paper_rows(60, spacing_ms=6 * 3_600_000))
        report = self._lab(store, minimum=300, preview=True).run()

        self.assertEqual(report["status"], "research_preview")
        self.assertEqual(
            report["decision_reason"], "early_shadow_hypothesis_available"
        )
        self.assertEqual(report["preview_leader"]["name"], "directional_zone")
        self.assertTrue(report["split"]["holdout_locked"])
        self.assertNotIn("holdout", report["preview_leader"])
        self.assertGreater(report["preview_research_fill_rate_delta"], 0.0)
        # Một series research được đọc đúng một lần; holdout chưa hề fetch.
        self.assertEqual(store.load_bars_calls, 1)
        self.assertFalse(report["auto_applied"])

    def test_early_preview_waits_below_its_own_gate_without_loading_bars(self):
        store = _MemoryStore(_paper_rows(20, spacing_ms=6 * 3_600_000))
        report = self._lab(store, minimum=300, preview=True).run()

        self.assertEqual(report["status"], "insufficient_data")
        self.assertEqual(
            report["decision_reason"], "not_enough_terminal_entry_outcomes"
        )
        self.assertEqual(store.load_bars_calls, 0)

    def test_selects_directional_zone_without_applying_it(self):
        store = _MemoryStore(_paper_rows())
        report = self._lab(store).run()

        self.assertEqual(report["status"], "candidate_ready")
        self.assertEqual(report["selected_candidate"]["name"], "directional_zone")
        self.assertGreater(report["holdout_fill_rate_delta"], 0)
        self.assertGreater(report["holdout_utility_delta_r_per_setup"], 0)
        self.assertFalse(report["auto_applied"])
        upper_bound = next(
            item
            for item in report["candidates"]
            if item["name"] == "touch_only_upper_bound"
        )
        self.assertFalse(upper_bound["selection_eligible"])
        saved = json.loads(store.metadata["entry_policy_lab_latest:strategy-v1"])
        self.assertEqual(saved["status"], "candidate_ready")

    def test_small_sample_only_reports_observed_bottleneck(self):
        store = _MemoryStore(_paper_rows(8))
        report = self._lab(store, minimum=40).run()

        self.assertEqual(report["status"], "insufficient_data")
        self.assertEqual(
            report["decision_reason"], "not_enough_terminal_entry_outcomes"
        )
        self.assertEqual(report["observed_active"]["touched_no_confirmation"], 8)
        self.assertEqual(store.load_bars_calls, 0)

    def test_enough_events_from_one_short_regime_still_does_not_replay(self):
        store = _MemoryStore(_paper_rows(60, spacing_ms=6 * 3_600_000))
        report = self._lab(store).run()

        self.assertEqual(report["status"], "insufficient_data")
        self.assertEqual(
            report["decision_reason"], "not_enough_entry_observation_days"
        )
        self.assertLess(report["observed_active"]["span_days"], 30)
        self.assertEqual(store.load_bars_calls, 0)

    def test_real_store_loader_and_batched_bar_replay(self):
        rows = _paper_rows(40)
        with tempfile.TemporaryDirectory() as directory:
            store = LearningStore(f"{directory}/learning.db")
            with store._connect() as conn:
                for row in rows:
                    conn.execute(
                        """
                        INSERT INTO paper_trades (
                            paper_trade_id, exchange, symbol, timeframe,
                            signal_time_ms, strategy_version, policy_version,
                            tracking_horizon_bars,
                            require_retest_confirmation, entry_expiry_bars,
                            confirmation_max_bars, partial_tp_r,
                            partial_tp_fraction, break_even_trigger_r,
                            time_stop_bars, time_stop_min_mfe_r, side,
                            entry_low, entry_high, planned_entry, stop_loss,
                            take_profit_1, status, gross_r, exit_time_ms,
                            created_at_ms, updated_at_ms
                        ) VALUES (
                            :paper_trade_id, :exchange, :symbol, :timeframe,
                            :event_time_ms, :strategy_version,
                            :source_policy_version, :tracking_horizon_bars,
                            1, 1, 1, 0.8, 0.5, 1.0, 6, 0.3, :side,
                            :entry_low, :entry_high, :entry_price, :stop_loss,
                            :take_profit_1, :observed_plan_status,
                            :observed_plan_r_multiple,
                            :observed_outcome_time_ms,
                            :event_time_ms, :event_time_ms
                        )
                        """,
                        row,
                    )
                    for bar in _future(int(row["event_time_ms"])):
                        conn.execute(
                            """
                            INSERT INTO bars (
                                exchange, symbol, timeframe, event_time_ms,
                                open, high, low, close, volume, ingested_at_ms
                            ) VALUES (
                                'binance', 'BTC/USDT', '1h', :event_time_ms,
                                :open, :high, :low, :close, :volume,
                                :event_time_ms
                            )
                            """,
                            bar,
                        )

            loaded = store.load_paper_trade_plans(
                strategy_version="strategy-v1", policy_version="active-v1"
            )
            self.assertEqual(len(loaded), 40)
            report = self._lab(store, minimum=20).run()

            self.assertEqual(report["status"], "candidate_ready")
            self.assertEqual(
                report["selected_candidate"]["name"], "directional_zone"
            )
            self.assertEqual(
                report["selected_candidate"]["research_replay"]["bar_coverage"],
                1.0,
            )


if __name__ == "__main__":
    unittest.main()
