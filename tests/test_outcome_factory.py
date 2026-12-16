import tempfile
import types
import unittest
from unittest import mock
import sys

import pandas as pd

try:
    import loguru  # noqa: F401
except ImportError:
    class _Logger:
        def bind(self, **_kwargs):
            return self

        def __getattr__(self, _name):
            return lambda *_args, **_kwargs: None

    sys.modules["loguru"] = types.SimpleNamespace(logger=_Logger())

from learning.sources.historical import BootstrapBatchResult
from learning.training.outcome_factory import OutcomeFactory
from learning.store import LearningStore
from learning.training.jobs import DailyTrainingScheduler


def _bars(start_ms: int, count: int, interval_ms: int = 3_600_000) -> pd.DataFrame:
    index = pd.to_datetime(
        [start_ms + offset * interval_ms for offset in range(count)],
        unit="ms",
        utc=True,
    )
    return pd.DataFrame(
        [[100.0, 102.0, 100.0, 101.0, 10.0] for _ in range(count)],
        index=index,
        columns=["open", "high", "low", "close", "volume"],
    )


class OutcomeFactoryStoreTests(unittest.TestCase):
    start_ms = 1_800_000_000_000

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = LearningStore(f"{self.tmp.name}/learning.db")

    def tearDown(self):
        self.tmp.cleanup()

    def _sample(self, symbol: str, source: str) -> None:
        self.store.append_bars(
            "binance", symbol, "1h", _bars(self.start_ms, 3)
        )
        self.store.upsert_signal_sample(
            exchange="binance",
            symbol=symbol,
            timeframe="1h",
            event_time_ms=self.start_ms,
            strategy_version="alpha9-test",
            features={"trend_score": 60.0},
            total_score=70.0,
            verdict="QUALIFIED_BULLISH",
            current_price=100.0,
            atr=1.0,
            sample_source=source,
            research_only=source != "live_scanner",
        )

    def test_source_scoped_resolver_does_not_consume_live_queue(self):
        self._sample("BTC/USDT", "live_scanner")
        self._sample("ETH/USDT", "historical_ohlcv_proxy")

        result = self.store.resolve_pending(
            2,
            1.0,
            sample_source="historical_ohlcv_proxy",
            max_samples=1,
        )
        self.assertEqual(result["selected"], 1)
        self.assertEqual(result["resolved"], 1)
        with self.store._connect() as conn:
            rows = conn.execute(
                "SELECT symbol, label_status, sample_source, research_only "
                "FROM signal_samples ORDER BY symbol"
            ).fetchall()
        by_symbol = {row["symbol"]: dict(row) for row in rows}
        self.assertEqual(by_symbol["BTC/USDT"]["label_status"], "PENDING")
        self.assertEqual(by_symbol["ETH/USDT"]["label_status"], "RESOLVED")
        self.assertEqual(by_symbol["ETH/USDT"]["research_only"], 1)

    def test_cursor_counters_survive_restart_and_accumulate(self):
        payload = dict(
            factory_version="factory-test-v1",
            strategy_version="alpha9-test",
            exchange="binance",
            symbol="BTC/USDT",
            label_timeframe="15m",
            last_status="IN_PROGRESS",
        )
        self.store.upsert_outcome_factory_cursor(
            **payload,
            last_event_time_ms=100,
            examined_events=4,
            samples_upserted=3,
            plans_created=1,
        )
        LearningStore(self.store.database_path).upsert_outcome_factory_cursor(
            **payload,
            last_event_time_ms=200,
            examined_events=2,
            samples_upserted=2,
            plans_created=1,
        )
        row = self.store.load_outcome_factory_cursors(
            factory_version="factory-test-v1",
            strategy_version="alpha9-test",
            exchange="binance",
        )[0]
        self.assertEqual(row["last_event_time_ms"], 200)
        self.assertEqual(row["examined_events"], 6)
        self.assertEqual(row["samples_upserted"], 5)
        self.assertEqual(row["plans_created"], 2)

    def test_historical_proxy_cannot_overwrite_same_live_sample(self):
        self.store.upsert_signal_sample(
            exchange="binance",
            symbol="BTC/USDT",
            timeframe="1h",
            event_time_ms=self.start_ms,
            strategy_version="alpha9-test",
            features={"trend_score": 55.0},
            total_score=55.0,
            verdict="NEUTRAL",
            current_price=100.0,
            atr=1.0,
        )
        plan = types.SimpleNamespace(
            side="LONG",
            entry_low=99.0,
            entry_high=100.0,
            entry=99.5,
            stop_loss=98.0,
            take_profit_1=102.0,
            funding_cost_pct=0.0,
            funding_adjusted_rr1=1.5,
        )
        changed = self.store.upsert_signal_sample(
            exchange="binance",
            symbol="BTC/USDT",
            timeframe="1h",
            event_time_ms=self.start_ms,
            strategy_version="alpha9-test",
            features={"trend_score": 99.0},
            total_score=99.0,
            verdict="STRONG_BULLISH",
            current_price=100.0,
            atr=1.0,
            trade_plan=plan,
            actionable=True,
            sample_source="historical_ohlcv_proxy",
            research_only=True,
        )
        self.assertEqual(changed, 0)
        with self.store._connect() as conn:
            row = conn.execute(
                "SELECT sample_source, research_only, verdict, side "
                "FROM signal_samples"
            ).fetchone()
        self.assertEqual(row["sample_source"], "live_scanner")
        self.assertEqual(row["research_only"], 0)
        self.assertEqual(row["verdict"], "NEUTRAL")
        self.assertIsNone(row["side"])

    def test_old_bootstrap_rows_are_migrated_to_research_provenance(self):
        self.store.upsert_signal_sample(
            exchange="binance",
            symbol="SOL/USDT",
            timeframe="1h",
            event_time_ms=self.start_ms,
            strategy_version="alpha9-test",
            features={"trend_score": 55.0},
            total_score=55.0,
            verdict="HISTORICAL_BOOTSTRAP",
            current_price=100.0,
            atr=1.0,
        )
        LearningStore(self.store.database_path)
        with self.store._connect() as conn:
            row = conn.execute(
                "SELECT sample_source, research_only FROM signal_samples"
            ).fetchone()
        self.assertEqual(row["sample_source"], "historical_feature_bootstrap")
        self.assertEqual(row["research_only"], 1)


class OutcomeFactoryOrchestrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = LearningStore(f"{self.tmp.name}/learning.db")
        # Một row mỗi timeframe là đủ cho bước khám phá; builder được fake để
        # test riêng orchestration/cursor mà không chạy indicator nặng.
        for timeframe, interval in (
            ("15m", 900_000),
            ("1h", 3_600_000),
            ("4h", 14_400_000),
            ("1d", 86_400_000),
        ):
            self.store.append_bars(
                "binance", "BTC/USDT", timeframe, _bars(2_000_000_000_000, 1, interval)
            )
        self.learning = types.SimpleNamespace(
            strategy_version="alpha9-test",
            label_timeframe="15m",
            label_horizon_bars=1,
            label_barrier_atr=1.0,
            sample_stride_bars=4,
            fee_bps_per_side=4,
            slippage_bps_per_side=2,
            funding_bps_per_8h=1,
        )
        self.config = types.SimpleNamespace(
            enabled=True,
            auto_run_daily=True,
            factory_version="factory-test-v1",
            sample_source="historical_ohlcv_proxy",
            max_symbols_per_run=1,
            samples_per_symbol=8,
            max_runtime_seconds=10,
            resolve_batch_size=16,
            replay_batch_size=16,
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_bounded_run_persists_progress_and_remains_research_only(self):
        batch = BootstrapBatchResult(
            symbol="BTC/USDT",
            examined_events=8,
            samples_upserted=5,
            plans_created=2,
            last_event_time_ms=1_999_999_999_999,
            complete=False,
        )
        fake_builder = mock.Mock()
        fake_builder.build_symbol_batch.return_value = batch
        with mock.patch(
            "learning.training.outcome_factory.HistoricalFeatureBootstrapper",
            return_value=fake_builder,
        ), mock.patch.object(
            OutcomeFactory, "_eligible_symbols",
            return_value=[{
                "symbol": "BTC/USDT",
                "latest_signal_with_outcome_ms": 2_000_000_000_000,
                "label_bars": 1,
            }],
        ):
            report = OutcomeFactory(
                self.store, self.learning, self.config, exchange="binance"
            ).run()
        self.assertTrue(report["work_performed"])
        self.assertEqual(report["attempted_symbols"], 1)
        self.assertEqual(report["generated_samples"], 5)
        self.assertIn("research_only", report["safety"])
        cursor = self.store.load_outcome_factory_cursors(
            factory_version="factory-test-v1",
            strategy_version="alpha9-test",
            exchange="binance",
        )[0]
        self.assertEqual(cursor["last_event_time_ms"], batch.last_event_time_ms)
        self.assertEqual(cursor["last_status"], "IN_PROGRESS")

    def test_runtime_budget_defers_resolve_and_replay(self):
        batch = BootstrapBatchResult(
            symbol="BTC/USDT",
            examined_events=8,
            samples_upserted=5,
            plans_created=2,
            last_event_time_ms=1_999_999_999_999,
            complete=False,
            deadline_reached=True,
        )
        fake_builder = mock.Mock()
        fake_builder.build_symbol_batch.return_value = batch
        ticks = iter([0.0, 0.0] + [11.0] * 20)
        with mock.patch(
            "learning.training.outcome_factory.HistoricalFeatureBootstrapper",
            return_value=fake_builder,
        ), mock.patch.object(
            OutcomeFactory,
            "_eligible_symbols",
            return_value=[{
                "symbol": "BTC/USDT",
                "latest_signal_with_outcome_ms": 2_000_000_000_000,
                "label_bars": 1,
            }],
        ), mock.patch(
            "learning.training.outcome_factory.time.monotonic",
            side_effect=lambda: next(ticks),
        ), mock.patch.object(
            self.store, "resolve_pending", wraps=self.store.resolve_pending
        ) as resolve, mock.patch.object(
            self.store, "replay_plan_policy", wraps=self.store.replay_plan_policy
        ) as replay:
            report = OutcomeFactory(
                self.store, self.learning, self.config, exchange="binance"
            ).run()

        self.assertTrue(report["deadline_reached"])
        self.assertEqual(report["resolution"]["reason"], "runtime_budget_exhausted")
        self.assertTrue(all(row["skipped"] for row in report["policy_replays"]))
        resolve.assert_not_called()
        replay.assert_not_called()

    def test_daily_job_is_success_when_factory_produces_research(self):
        scheduler_config = types.SimpleNamespace(
            daily_maintenance_enabled=True,
            daily_maintenance_hour_utc=0,
            daily_maintenance_minute_utc=15,
            maintenance_stale_hours=2,
        )
        scheduler = DailyTrainingScheduler(
            self.store,
            lambda: {
                "status": "skipped",
                "reason": "not_enough_new_labels",
                "meta_label_candidate": {"status": "skipped"},
                "outcome_factory": {"work_performed": True},
            },
            scheduler_config,
        )
        result = scheduler.run_due(now_ms=1_900_000_000_000)
        self.assertEqual(result["job_status"], "SUCCEEDED")


if __name__ == "__main__":
    unittest.main()
