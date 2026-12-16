"""Model registry, background training jobs, metadata store, and DB status reporting."""

from __future__ import annotations

import json
import os
import uuid
from typing import Any, Dict, List, Optional, Sequence

from learning.storage.helpers import _now_ms


def save_model_run(
    store: Any,
    *,
    strategy_version: str,
    sample_count: int,
    feature_order: Sequence[str],
    metrics: Dict[str, Any],
    model_path: str,
    promoted: bool,
    decision_reason: str,
    train_end_ms: Optional[int] = None,
    test_start_ms: Optional[int] = None,
    test_end_ms: Optional[int] = None,
    run_id: Optional[str] = None,
) -> str:
    run_id = run_id or uuid.uuid4().hex
    with store._connect() as conn:
        conn.execute(
            """
            INSERT INTO model_runs(
                run_id, created_at_ms, strategy_version, sample_count,
                train_end_ms, test_start_ms, test_end_ms, feature_json,
                metrics_json, model_path, promoted, decision_reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id, _now_ms(), strategy_version, sample_count, train_end_ms,
                test_start_ms, test_end_ms, json.dumps(list(feature_order)),
                json.dumps(metrics, sort_keys=True), model_path, int(promoted), decision_reason,
            ),
        )
    return run_id


def set_metadata(store: Any, key: str, value: str) -> None:
    with store._connect() as conn:
        conn.execute(
            """
            INSERT INTO learning_metadata(key, value, updated_at_ms) VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at_ms=excluded.updated_at_ms
            """,
            (key, value, _now_ms()),
        )


def get_metadata(store: Any, key: str) -> Optional[str]:
    with store._connect() as conn:
        row = conn.execute("SELECT value FROM learning_metadata WHERE key=?", (key,)).fetchone()
    return str(row["value"]) if row else None


def decode_training_job(row: Any) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    item = dict(row)
    try:
        item["result"] = json.loads(item.pop("result_json") or "{}")
    except (TypeError, json.JSONDecodeError):
        item["result"] = {}
        item.pop("result_json", None)
    return item


def get_training_job(
    store: Any, job_type: str, scheduled_for_ms: int
) -> Optional[Dict[str, Any]]:
    with store._connect() as conn:
        row = conn.execute(
            """
            SELECT * FROM training_jobs
            WHERE job_type=? AND scheduled_for_ms=?
            """,
            (str(job_type), int(scheduled_for_ms)),
        ).fetchone()
    return decode_training_job(row)


def claim_training_job(
    store: Any,
    *,
    job_type: str,
    scheduled_for_ms: int,
    trigger_source: str,
    now_ms: Optional[int] = None,
    stale_after_ms: int = 7_200_000,
) -> Dict[str, Any]:
    started_ms = int(_now_ms() if now_ms is None else now_ms)
    safe_type = str(job_type).strip().upper()
    safe_trigger = str(trigger_source or "scanner").strip()[:64]
    if not safe_type:
        raise ValueError("job_type không được để trống")
    with store._connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            """
            SELECT * FROM training_jobs
            WHERE job_type=? AND scheduled_for_ms=?
            """,
            (safe_type, int(scheduled_for_ms)),
        ).fetchone()
        if existing is not None:
            recoverable = (
                str(existing["status"]) == "RUNNING"
                and started_ms - int(existing["started_at_ms"])
                >= max(60_000, int(stale_after_ms))
            )
            if not recoverable:
                return {
                    "claimed": False,
                    "job": decode_training_job(existing),
                }
            conn.execute(
                """
                UPDATE training_jobs
                SET trigger_source=?, status='RUNNING',
                    attempt_count=attempt_count+1, started_at_ms=?,
                    finished_at_ms=NULL, result_json='{}',
                    error_message=NULL, updated_at_ms=?
                WHERE job_id=?
                """,
                (safe_trigger, started_ms, started_ms, existing["job_id"]),
            )
            row = conn.execute(
                "SELECT * FROM training_jobs WHERE job_id=?",
                (existing["job_id"],),
            ).fetchone()
            return {"claimed": True, "recovered": True, "job": decode_training_job(row)}

        job_id = uuid.uuid4().hex
        conn.execute(
            """
            INSERT INTO training_jobs(
                job_id, job_type, scheduled_for_ms, trigger_source,
                status, attempt_count, started_at_ms, created_at_ms,
                updated_at_ms
            ) VALUES (?, ?, ?, ?, 'RUNNING', 1, ?, ?, ?)
            """,
            (
                job_id,
                safe_type,
                int(scheduled_for_ms),
                safe_trigger,
                started_ms,
                started_ms,
                started_ms,
            ),
        )
        row = conn.execute(
            "SELECT * FROM training_jobs WHERE job_id=?", (job_id,)
        ).fetchone()
    return {"claimed": True, "recovered": False, "job": decode_training_job(row)}


def finish_training_job(
    store: Any,
    job_id: str,
    *,
    status: str,
    result: Optional[Dict[str, Any]] = None,
    error_message: Optional[str] = None,
    now_ms: Optional[int] = None,
) -> Dict[str, Any]:
    final_status = str(status).strip().upper()
    if final_status not in {"SUCCEEDED", "SKIPPED", "FAILED"}:
        raise ValueError("Trạng thái kết thúc training job không hợp lệ")
    finished_ms = int(_now_ms() if now_ms is None else now_ms)
    payload = json.dumps(
        result or {}, ensure_ascii=False, sort_keys=True, allow_nan=False
    )
    safe_error = str(error_message)[:1000] if error_message else None
    with store._connect() as conn:
        cursor = conn.execute(
            """
            UPDATE training_jobs
            SET status=?, finished_at_ms=?, result_json=?,
                error_message=?, updated_at_ms=?
            WHERE job_id=? AND status='RUNNING'
            """,
            (
                final_status,
                finished_ms,
                payload,
                safe_error,
                finished_ms,
                str(job_id),
            ),
        )
        if cursor.rowcount != 1:
            raise ValueError("Training job không tồn tại hoặc đã kết thúc")
        row = conn.execute(
            "SELECT * FROM training_jobs WHERE job_id=?", (str(job_id),)
        ).fetchone()
    decoded = decode_training_job(row)
    if decoded is None:
        raise RuntimeError("Không đọc lại được training job")
    return decoded


def list_training_jobs(store: Any, limit: int = 20) -> List[Dict[str, Any]]:
    safe_limit = max(1, min(100, int(limit)))
    with store._connect() as conn:
        rows = conn.execute(
            """
            SELECT * FROM training_jobs
            ORDER BY scheduled_for_ms DESC, created_at_ms DESC
            LIMIT ?
            """,
            (safe_limit,),
        ).fetchall()
    return [decode_training_job(row) or {} for row in rows]


def status(store: Any) -> Dict[str, Any]:
    with store._connect() as conn:
        bars = conn.execute("SELECT COUNT(*) AS n FROM bars").fetchone()["n"]
        funding_rows = conn.execute(
            "SELECT COUNT(*) AS n FROM funding_rates"
        ).fetchone()["n"]
        samples = conn.execute("SELECT COUNT(*) AS n FROM signal_samples").fetchone()["n"]
        samples_with_funding = conn.execute(
            "SELECT COUNT(*) AS n FROM signal_samples WHERE funding_rate IS NOT NULL"
        ).fetchone()["n"]
        labeled = conn.execute(
            "SELECT COUNT(*) AS n FROM signal_samples WHERE label_status='RESOLVED'"
        ).fetchone()["n"]
        label_range = conn.execute(
            """SELECT MIN(event_time_ms) AS first_ms, MAX(event_time_ms) AS last_ms
               FROM signal_samples WHERE label_status='RESOLVED'"""
        ).fetchone()
        pending = conn.execute(
            "SELECT COUNT(*) AS n FROM signal_samples WHERE label_status='PENDING'"
        ).fetchone()["n"]
        label_statuses = conn.execute(
            "SELECT label_status, COUNT(*) AS n FROM signal_samples GROUP BY label_status"
        ).fetchall()
        plans = conn.execute(
            """SELECT plan_status, COUNT(*) AS n FROM signal_samples
               WHERE plan_status!='NOT_APPLICABLE' GROUP BY plan_status"""
        ).fetchall()
        plan_evaluations = conn.execute(
            """SELECT policy_version, plan_status, COUNT(*) AS n
               FROM plan_evaluations
               GROUP BY policy_version, plan_status
               ORDER BY policy_version, plan_status"""
        ).fetchall()
        sample_sources = conn.execute(
            """
            SELECT sample_source, research_only, COUNT(*) AS n,
                   SUM(CASE WHEN label_status='PENDING' THEN 1 ELSE 0 END) AS pending,
                   SUM(CASE WHEN actionable=1 THEN 1 ELSE 0 END) AS actionable
            FROM signal_samples
            GROUP BY sample_source, research_only
            ORDER BY sample_source
            """
        ).fetchall()
        last_run = conn.execute(
            """
            SELECT * FROM model_runs
            WHERE strategy_version NOT LIKE 'meta:%'
              AND strategy_version NOT LIKE 'economic:%'
            ORDER BY created_at_ms DESC LIMIT 1
            """
        ).fetchone()
    last_model = dict(last_run) if last_run else None
    if last_model:
        for key in ("feature_json", "metrics_json"):
            try:
                last_model[key] = json.loads(last_model[key])
            except (TypeError, json.JSONDecodeError):
                pass
    return {
        "database_path": os.path.abspath(store.database_path),
        "bars": int(bars),
        "funding_rows": int(funding_rows),
        "samples": int(samples),
        "samples_with_funding_snapshot": int(samples_with_funding),
        "labeled": int(labeled),
        "labeled_first_ms": label_range["first_ms"],
        "labeled_last_ms": label_range["last_ms"],
        "pending": int(pending),
        "label_status": {row["label_status"]: int(row["n"]) for row in label_statuses},
        "plan_status": {row["plan_status"]: int(row["n"]) for row in plans},
        "plan_evaluations": {
            str(policy): {
                row["plan_status"]: int(row["n"])
                for row in plan_evaluations
                if row["policy_version"] == policy
            }
            for policy in sorted({row["policy_version"] for row in plan_evaluations})
        },
        "sample_sources": {
            str(row["sample_source"]): {
                "samples": int(row["n"]),
                "pending": int(row["pending"] or 0),
                "actionable": int(row["actionable"] or 0),
                "research_only": bool(row["research_only"]),
            }
            for row in sample_sources
        },
        "last_model_run": last_model,
    }
