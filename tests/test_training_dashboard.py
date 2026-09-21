import json
import tempfile
import types
import unittest

from app_dashboard.service import API_SCHEMA_VERSION, DashboardService
from config import LEARNING


class TrainingDashboardServiceTests(unittest.TestCase):
    start_ms = 1_900_000_000_000

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tracker_config = types.SimpleNamespace(
            enabled=True,
            timeframe="1h",
            horizon_bars=8,
            max_active_per_symbol=1,
            board_waiting_limit=20,
            board_position_limit=20,
            board_recent_events_limit=10,
            board_mark_stale_seconds=900,
        )
        self.policy = types.SimpleNamespace(
            policy_version="dashboard-test-v1",
            require_retest_confirmation=True,
            entry_expiry_bars=3,
            confirmation_max_bars=1,
            partial_tp_r=0.8,
            partial_tp_fraction=0.5,
            break_even_trigger_r=1.0,
            time_stop_bars=6,
            time_stop_min_mfe_r=0.3,
        )
        self.account_config = types.SimpleNamespace(
            enabled=True,
            account_id="dashboard-test-usdt",
            initial_balance_usdt=100.0,
            risk_per_trade_pct=1.0,
            max_margin_per_trade_pct=1.0,
            fallback_max_leverage=20.0,
            hard_max_leverage=125.0,
            include_existing_closed_trades=False,
        )
        self.service = DashboardService(
            f"{self.tmp.name}/learning.db",
            cache_seconds=0,
            refresh_seconds=5,
            tracker_config=self.tracker_config,
            portfolio_config=self.account_config,
            policy=self.policy,
            learning_config=LEARNING,
        )

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def _score(symbol, side):
        if side == "LONG":
            stop, target, verdict = 98.0, 104.0, "STRONG_BULLISH"
        else:
            stop, target, verdict = 102.0, 96.0, "STRONG_BEARISH"
        return types.SimpleNamespace(
            symbol=symbol,
            trade_plan=types.SimpleNamespace(
                side=side,
                entry_low=99.0,
                entry_high=101.0,
                entry=100.0,
                stop_loss=stop,
                take_profit_1=target,
                take_profit_2=None,
                current_price=101.0,
            ),
            ml_features={"trend_score": 70.0},
            setup_score=78.0,
            setup_grade="A",
            total_score=80.0 if side == "LONG" else 20.0,
            verdict=verdict,
            funding_rate=0.0001,
            funding_rate_mean=0.0001,
            funding_interval_hours=8.0,
            next_funding_time_ms=None,
            mark_index_basis_pct=0.01,
            max_leverage=20.0,
        )

    def test_empty_snapshot_has_stable_contract_and_paper_balance(self):
        payload = self.service.dashboard(force=True)
        self.assertEqual(payload["schema_version"], API_SCHEMA_VERSION)
        self.assertTrue(payload["read_only"])
        self.assertEqual(payload["mode"], "paper")
        self.assertEqual(payload["account"]["initial_balance_usdt"], 100.0)
        self.assertEqual(payload["board"]["waiting_total"], 0)
        self.assertEqual(payload["board"]["long_open_total"], 0)
        self.assertEqual(payload["history"], [])
        self.assertIsNone(payload["learning"]["regime_evaluation"])
        self.assertEqual(self.service.health()["database_name"], "learning.db")

    def test_learning_summary_exposes_latest_source_isolated_regime_report(self):
        report = {
            "status": "evaluated",
            "requested_source": "all",
            "advisory_only": True,
            "datasets": {
                "paper_forward": {"terminal_outcomes": 12},
                "historical_proxy": {"terminal_outcomes": 40},
            },
        }
        self.service.store.set_metadata(
            f"regime_evaluation_latest:{LEARNING.strategy_version}",
            json.dumps(report),
        )
        actual = self.service.learning_summary(force=True)["regime_evaluation"]
        self.assertEqual({key: value for key, value in actual.items() if key != "lifecycle"}, report)
        self.assertEqual(actual["lifecycle"]["status"], "active")
        self.assertEqual(actual["lifecycle"]["scope"], LEARNING.strategy_version)
        self.assertEqual(actual["lifecycle"]["revision"], 0)
        self.assertNotIn("terminal_outcomes", actual)

    def test_snapshot_separates_waiting_and_open_with_account_pnl(self):
        scores = [
            self._score("BTC/USDT:USDT", "LONG"),
            self._score("ETH/USDT:USDT", "SHORT"),
        ]
        ta = {
            score.symbol: types.SimpleNamespace(
                as_of_ms=self.start_ms,
                last_close=101.0,
                atr_primary=1.0,
            )
            for score in scores
        }
        registered = self.service.tracker.register_setups(
            exchange="binance",
            setups=scores,
            ta_by_symbol=ta,
            strategy_version="dashboard-strategy-v1",
            timeframe="1h",
        )
        self.assertEqual(registered["registered"], 2)
        with self.service.store._connect() as conn:
            conn.execute(
                """
                UPDATE paper_trades
                SET status='OPEN', actual_entry_price=100.0,
                    fill_time_ms=?, live_mark_price=102.0,
                    live_mark_time_ms=?, live_mark_source='futures_mark', cost_r=0.1
                WHERE symbol='BTC/USDT:USDT'
                """,
                (self.start_ms, self.start_ms + 3_600_000),
            )
            conn.execute(
                """
                UPDATE paper_trades
                SET live_mark_price=100.0, live_mark_time_ms=?,
                    live_mark_source='futures_mark'
                WHERE symbol='ETH/USDT:USDT'
                """,
                (self.start_ms + 3_600_000,),
            )
        self.service.tracker.portfolio.sync()

        payload = self.service.dashboard(force=True)
        self.assertEqual(payload["board"]["waiting_total"], 1)
        self.assertEqual(payload["board"]["long_open_total"], 1)
        self.assertEqual(payload["board"]["short_open_total"], 0)
        waiting = payload["board"]["waiting"][0]
        self.assertEqual(waiting["entry_stage"], "LIVE_TOUCH_PENDING_CLOSE")
        self.assertTrue(waiting["live_in_entry_zone"])
        self.assertFalse(waiting["entry_fill_confirmed"])
        self.assertEqual(payload["board"]["waiting_live_touch_total"], 1)
        position = payload["board"]["long_positions"][0]
        self.assertAlmostEqual(position["pnl_pct"], 2.0)
        self.assertIn("account_unrealized_pnl_usdt", position)
        self.assertEqual(payload["account"]["open_positions"], 1)

    def test_closed_candle_touch_is_waiting_confirmation_not_open(self):
        score = self._score("ETH/USDT:USDT", "SHORT")
        self.service.tracker.register_setups(
            exchange="binance",
            setups=[score],
            ta_by_symbol={
                score.symbol: types.SimpleNamespace(
                    as_of_ms=self.start_ms,
                    last_close=101.0,
                    atr_primary=1.0,
                )
            },
            strategy_version="dashboard-strategy-v1",
            timeframe="1h",
        )
        with self.service.store._connect() as conn:
            conn.execute(
                """
                UPDATE paper_trades
                SET status='WAIT_CONFIRMATION', entry_touch_time_ms=?,
                    live_mark_price=100.0, live_mark_time_ms=?,
                    live_mark_source='futures_mark'
                """,
                (self.start_ms, self.start_ms + 3_600_000),
            )
        board = self.service.tracker.active_board(
            now_ms=self.start_ms + 3_600_001
        )
        self.assertEqual(board["waiting_confirmation_total"], 1)
        self.assertEqual(board["short_open_total"], 0)
        self.assertEqual(board["waiting"][0]["entry_stage"], "WAIT_CONFIRMATION")
        self.assertIn("chưa khớp", board["waiting"][0]["entry_stage_detail"])

    def test_stale_mark_inside_zone_is_never_presented_as_a_live_fill(self):
        score = self._score("SOL/USDT:USDT", "LONG")
        self.service.tracker.register_setups(
            exchange="binance",
            setups=[score],
            ta_by_symbol={
                score.symbol: types.SimpleNamespace(
                    as_of_ms=self.start_ms,
                    last_close=101.0,
                    atr_primary=1.0,
                )
            },
            strategy_version="dashboard-strategy-v1",
            timeframe="1h",
        )
        with self.service.store._connect() as conn:
            conn.execute(
                """
                UPDATE paper_trades
                SET live_mark_price=100.0, live_mark_time_ms=?,
                    live_mark_source='ticker_last'
                """,
                (self.start_ms,),
            )
        board = self.service.tracker.active_board(
            now_ms=self.start_ms + 901_000
        )
        waiting = board["waiting"][0]
        self.assertEqual(waiting["entry_stage"], "STALE_MARK_IN_ZONE")
        self.assertEqual(waiting["entry_stage_label"], "GIÁ CŨ TRONG VÙNG")
        self.assertFalse(waiting["entry_fill_confirmed"])
        self.assertEqual(board["waiting_stale_in_zone_total"], 1)
        self.assertEqual(board["long_open_total"], 0)

    def test_dashboard_query_indexes_are_present_and_selected(self):
        with self.service.store._connect() as conn:
            indexes = {
                row["name"]
                for row in conn.execute(
                    "SELECT name FROM sqlite_schema WHERE type='index'"
                )
            }
            history_plan = conn.execute(
                """
                EXPLAIN QUERY PLAN
                SELECT * FROM paper_portfolio_positions
                WHERE account_id=? AND allocation_status='CLOSED'
                ORDER BY closed_at_ms DESC LIMIT 50
                """,
                (self.account_config.account_id,),
            ).fetchall()
        self.assertIn("idx_paper_trade_events_recent", indexes)
        self.assertIn("idx_paper_portfolio_history", indexes)
        self.assertIn("idx_training_jobs_recent", indexes)
        self.assertTrue(
            any(
                "idx_paper_portfolio_history" in str(row["detail"])
                for row in history_plan
            )
        )

    def test_trade_id_validation_rejects_placeholder_or_sql_like_input(self):
        for trade_id in ("<paper_trade_id>", "x' OR 1=1 --", "short"):
            with self.subTest(trade_id=trade_id):
                with self.assertRaises(ValueError):
                    self.service.trade_events(trade_id)

    def test_daily_job_summary_labels_early_entry_preview_as_research(self):
        summary = DashboardService._training_job_summary(
            {
                "job_id": "job-preview",
                "status": "SUCCEEDED",
                "result": {
                    "entry_policy_lab": {
                        "status": "research_preview",
                        "evidence_scope": "research_only_holdout_locked",
                        "preview_leader": {"name": "directional_zone"},
                        "preview_research_fill_rate_delta": 0.12,
                        "preview_research_utility_delta_r_per_setup": 0.04,
                    }
                },
            }
        )

        self.assertEqual(summary["entry_lab_candidate"], "directional_zone")
        self.assertEqual(
            summary["entry_lab_evidence_scope"],
            "research_only_holdout_locked",
        )
        self.assertEqual(summary["entry_lab_fill_delta"], 0.12)
        self.assertEqual(summary["entry_lab_utility_delta_r"], 0.04)
        self.assertIsNone(summary["entry_lab_holdout_fill_delta"])


if __name__ == "__main__":
    unittest.main()
