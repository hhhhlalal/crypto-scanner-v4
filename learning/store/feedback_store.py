"""Immutable prediction/label journals and incremental diagnostic statistics."""
from __future__ import annotations

import json
import math
from typing import Any

class FeedbackStore:
    def __init__(self, store: Any):
        self.store = store
        with store._connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS feedback_predictions (
                    prediction_id TEXT PRIMARY KEY,
                    strategy_version TEXT NOT NULL, policy_version TEXT NOT NULL,
                    source TEXT NOT NULL CHECK(source IN ('paper_forward','rejected_shadow')),
                    paper_trade_id TEXT REFERENCES paper_trades(paper_trade_id),
                    exchange TEXT NOT NULL, symbol TEXT NOT NULL, side TEXT NOT NULL,
                    signal_time_ms INTEGER NOT NULL, recorded_at_ms INTEGER NOT NULL,
                    horizon_end_ms INTEGER NOT NULL, model_run_id TEXT NOT NULL,
                    forecast_status TEXT NOT NULL, snapshot_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS feedback_progress (
                    prediction_id TEXT PRIMARY KEY REFERENCES feedback_predictions(prediction_id),
                    status TEXT NOT NULL DEFAULT 'pending', next_check_ms INTEGER NOT NULL,
                    last_checked_ms INTEGER, reason TEXT
                );
                CREATE TABLE IF NOT EXISTS feedback_labels (
                    label_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    prediction_id TEXT NOT NULL REFERENCES feedback_predictions(prediction_id),
                    target TEXT NOT NULL CHECK(target IN ('fill','profit','utility')),
                    value REAL NOT NULL, available_at_ms INTEGER NOT NULL,
                    recorded_at_ms INTEGER NOT NULL, provenance TEXT NOT NULL,
                    UNIQUE(prediction_id,target), CHECK(available_at_ms<=recorded_at_ms)
                );
                CREATE TABLE IF NOT EXISTS feedback_statistics (
                    strategy_version TEXT NOT NULL, policy_version TEXT NOT NULL,
                    source TEXT NOT NULL, model_run_id TEXT NOT NULL,
                    regime_version TEXT NOT NULL, regime TEXT NOT NULL, target TEXT NOT NULL,
                    n INTEGER NOT NULL, sum_value REAL NOT NULL,
                    prediction_n INTEGER NOT NULL, sum_prediction REAL NOT NULL,
                    squared_error REAL NOT NULL, absolute_error REAL NOT NULL,
                    last_label_id INTEGER NOT NULL,
                    PRIMARY KEY(strategy_version,policy_version,source,model_run_id,regime_version,regime,target)
                );
                CREATE TABLE IF NOT EXISTS feedback_cursors (
                    strategy_version TEXT PRIMARY KEY, last_label_id INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS feedback_selection_batches (
                    batch_id TEXT PRIMARY KEY, strategy_version TEXT NOT NULL,
                    policy_version TEXT NOT NULL, exchange TEXT NOT NULL,
                    signal_time_ms INTEGER NOT NULL, recorded_at_ms INTEGER NOT NULL,
                    summary_json TEXT NOT NULL,
                    UNIQUE(strategy_version,policy_version,exchange,signal_time_ms));
                CREATE TRIGGER IF NOT EXISTS feedback_selection_batches_no_update
                    BEFORE UPDATE ON feedback_selection_batches BEGIN
                    SELECT RAISE(ABORT,'selection batches are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS feedback_selection_batches_no_delete
                    BEFORE DELETE ON feedback_selection_batches BEGIN
                    SELECT RAISE(ABORT,'selection batches are immutable'); END;
                CREATE INDEX IF NOT EXISTS ix_feedback_report ON feedback_predictions
                    (strategy_version,policy_version,source,signal_time_ms);
                CREATE INDEX IF NOT EXISTS ix_feedback_symbol ON feedback_predictions
                    (strategy_version,policy_version,source,exchange,symbol,side,signal_time_ms);
                CREATE INDEX IF NOT EXISTS ix_feedback_due ON feedback_progress(status,next_check_ms);
                CREATE INDEX IF NOT EXISTS ix_feedback_model_window ON feedback_predictions
                    (strategy_version,policy_version,source,model_run_id,signal_time_ms,prediction_id);
                CREATE INDEX IF NOT EXISTS ix_feedback_coverage ON feedback_predictions
                    (strategy_version,policy_version,signal_time_ms,prediction_id);
                CREATE TRIGGER IF NOT EXISTS feedback_predictions_no_update
                    BEFORE UPDATE ON feedback_predictions BEGIN
                    SELECT RAISE(ABORT,'feedback predictions are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS feedback_predictions_no_delete
                    BEFORE DELETE ON feedback_predictions BEGIN
                    SELECT RAISE(ABORT,'feedback predictions are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS feedback_labels_no_update
                    BEFORE UPDATE ON feedback_labels BEGIN
                    SELECT RAISE(ABORT,'feedback labels are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS feedback_labels_no_delete
                    BEFORE DELETE ON feedback_labels BEGIN
                    SELECT RAISE(ABORT,'feedback labels are immutable'); END;
            """)

    def insert_prediction(self, conn, row):
        cursor = conn.execute("""INSERT OR IGNORE INTO feedback_predictions
            (prediction_id,strategy_version,policy_version,source,paper_trade_id,exchange,symbol,side,
             signal_time_ms,recorded_at_ms,horizon_end_ms,model_run_id,forecast_status,snapshot_json)
            VALUES (:prediction_id,:strategy_version,:policy_version,:source,:paper_trade_id,
             :exchange,:symbol,:side,:signal_time_ms,:recorded_at_ms,:horizon_end_ms,
             :model_run_id,:forecast_status,:snapshot_json)""", row)
        if cursor.rowcount:
            conn.execute("INSERT INTO feedback_progress(prediction_id,next_check_ms) VALUES (?,?)",
                         (row["prediction_id"], row["recorded_at_ms"]))
        return bool(cursor.rowcount)

    def due(self, strategy, policy, now, limit, source):
        if limit <= 0:
            return []
        with self.store._connect() as conn:
            return [dict(row) for row in conn.execute("""SELECT p.* FROM feedback_progress s
                JOIN feedback_predictions p USING(prediction_id)
                WHERE s.status='pending' AND s.next_check_ms<=?
                  AND p.strategy_version=? AND p.policy_version=? AND p.source=?
                ORDER BY s.next_check_ms,p.prediction_id LIMIT ?""",
                (now, strategy, policy, source, min(1000, int(limit)))).fetchall()]

    def record_result(self, prediction, labels, status, reason, now, next_check):
        """Commit labels and progress atomically; repeated workers are harmless."""
        with self.store._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            progress = conn.execute("SELECT status FROM feedback_progress WHERE prediction_id=?",
                                    (prediction["prediction_id"],)).fetchone()
            if progress is None or progress["status"] != "pending":
                return 0
            for target, value, available, provenance in labels:
                prior = conn.execute("SELECT value,available_at_ms,provenance FROM feedback_labels "
                                     "WHERE prediction_id=? AND target=?",
                                     (prediction["prediction_id"], target)).fetchone()
                if prior and tuple(prior) != (value, available, provenance):
                    conn.execute("UPDATE feedback_progress SET status='quarantined',reason='conflicting_label',"
                                 "last_checked_ms=? WHERE prediction_id=?", (now, prediction["prediction_id"]))
                    return 0
            count = 0
            for target, value, available, provenance in labels:
                if (not math.isfinite(value) or available < prediction["recorded_at_ms"]
                        or available > now or (target in {"fill", "profit"} and value not in {0.0, 1.0})):
                    raise ValueError("Non-causal or invalid feedback label")
                cursor = conn.execute("""INSERT OR IGNORE INTO feedback_labels
                    (prediction_id,target,value,available_at_ms,recorded_at_ms,provenance)
                    VALUES (?,?,?,?,?,?)""",
                    (prediction["prediction_id"], target, value, available, now, provenance))
                count += cursor.rowcount
            conn.execute("""UPDATE feedback_progress SET status=?,next_check_ms=?,last_checked_ms=?,reason=?
                WHERE prediction_id=?""", (status, next_check, now, reason, prediction["prediction_id"]))
        return count

    def consume(self, strategy, limit, *, deadline=None, clock=None):
        """A transaction couples the durable cursor to sufficient statistics.

        Early-label statistics are provisional (delay/selection biased). They
        are diagnostic learners only; mature-cohort metrics live in the report.
        """
        with self.store._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cursor = conn.execute("SELECT last_label_id FROM feedback_cursors WHERE strategy_version=?",
                                  (strategy,)).fetchone()
            last_id = cursor[0] if cursor else 0
            rows = conn.execute("""SELECT l.*,p.strategy_version,p.policy_version,p.source,
                p.model_run_id,p.forecast_status,p.snapshot_json FROM feedback_labels l
                JOIN feedback_predictions p USING(prediction_id)
                WHERE l.label_id>? AND p.strategy_version=? ORDER BY l.label_id LIMIT ?""",
                (last_id, strategy, min(5000, max(1, int(limit))))).fetchall()
            count = 0
            for row in rows:
                if deadline is not None and clock() >= deadline:
                    break
                snapshot = json.loads(row["snapshot_json"])
                forecast = snapshot.get("forecast", {}).get(row["target"])
                valid = row["forecast_status"] == "valid" and forecast is not None
                error = forecast - row["value"] if valid else 0.0
                key = (strategy, row["policy_version"], row["source"], row["model_run_id"],
                       snapshot["regime_version"], snapshot["regime"], row["target"])
                conn.execute("""INSERT INTO feedback_statistics VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(strategy_version,policy_version,source,model_run_id,regime_version,regime,target)
                    DO UPDATE SET n=n+1, sum_value=sum_value+excluded.sum_value,
                     prediction_n=prediction_n+excluded.prediction_n,
                     sum_prediction=sum_prediction+excluded.sum_prediction,
                     squared_error=squared_error+excluded.squared_error,
                     absolute_error=absolute_error+excluded.absolute_error,
                     last_label_id=excluded.last_label_id""",
                    (*key, 1, row["value"], int(valid), forecast if valid else 0.0,
                     error*error, abs(error), row["label_id"]))
                last_id = row["label_id"]
                count += 1
            conn.execute("""INSERT INTO feedback_cursors VALUES (?,?) ON CONFLICT(strategy_version)
                DO UPDATE SET last_label_id=excluded.last_label_id""", (strategy, last_id))
        return {"consumed_labels": count, "last_label_id": last_id,
                "learner": "incremental_diagnostic_statistics", "model_weights_changed": False}
