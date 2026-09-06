import tempfile
import types
import unittest

from learning.store import LearningStore
from learning.training_jobs import DailyTrainingScheduler, daily_slot_ms


class DailyTrainingSchedulerTests(unittest.TestCase):
    # 2026-09-06 12:00:00 UTC
    now_ms = 1_788_696_000_000

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = LearningStore(f"{self.tmp.name}/learning.db")
        self.config = types.SimpleNamespace(
            daily_maintenance_enabled=True,
            daily_maintenance_hour_utc=0,
            daily_maintenance_minute_utc=15,
            maintenance_stale_hours=2,
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_daily_slot_is_claimed_once_across_repeated_scanner_cycles(self):
        calls = []

        def maintenance():
            calls.append("run")
            return {
                "status": "skipped",
                "reason": "not_enough_new_labels",
                "meta_label_candidate": {
                    "status": "skipped",
                    "reason": "not_enough_filled_outcomes",
                },
            }

        scheduler = DailyTrainingScheduler(self.store, maintenance, self.config)
        first = scheduler.run_due(now_ms=self.now_ms)
        second = scheduler.run_due(now_ms=self.now_ms + 60_000)

        self.assertEqual(first["status"], "completed")
        self.assertEqual(first["job_status"], "SKIPPED")
        self.assertEqual(second["status"], "not_due")
        self.assertEqual(calls, ["run"])
        self.assertEqual(len(self.store.list_training_jobs()), 1)

    def test_trained_candidate_marks_job_success_and_next_day_runs_again(self):
        runs = []

        def maintenance():
            runs.append(len(runs) + 1)
            return {
                "status": "trained",
                "run_id": f"run-{len(runs)}",
                "promoted": False,
                "decision_reason": "negative_oos_expectancy",
                "meta_label_candidate": {"status": "skipped"},
            }

        scheduler = DailyTrainingScheduler(self.store, maintenance, self.config)
        first = scheduler.run_due(now_ms=self.now_ms)
        next_day = scheduler.run_due(now_ms=self.now_ms + 86_400_000)

        self.assertEqual(first["job_status"], "SUCCEEDED")
        self.assertEqual(next_day["job_status"], "SUCCEEDED")
        self.assertEqual(runs, [1, 2])
        self.assertEqual(len(self.store.list_training_jobs()), 2)

    def test_slot_boundary_and_recent_index_query_plan(self):
        before = 1_788_653_640_000  # 2026-09-06 00:14 UTC
        slot = daily_slot_ms(before, hour_utc=0, minute_utc=15)
        self.assertLess(slot, before)
        self.assertEqual(before - slot, 86_340_000)

        calls = []
        scheduler = DailyTrainingScheduler(
            self.store, lambda: calls.append("run") or {"status": "skipped"}, self.config
        )
        result = scheduler.run_due(now_ms=before)
        self.assertEqual(result["status"], "not_due")
        self.assertEqual(calls, [])
        self.assertEqual(result["schedule"]["next_run_ms"], before + 60_000)

        with self.store._connect() as conn:
            plan = conn.execute(
                """
                EXPLAIN QUERY PLAN
                SELECT * FROM training_jobs
                ORDER BY scheduled_for_ms DESC LIMIT 10
                """
            ).fetchall()
        self.assertTrue(
            any("idx_training_jobs_recent" in str(row["detail"]) for row in plan)
        )


if __name__ == "__main__":
    unittest.main()
