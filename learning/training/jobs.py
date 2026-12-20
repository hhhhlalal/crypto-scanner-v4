"""Lịch maintenance hằng ngày và job ledger an toàn cho adaptive learning.

Module này không tự train theo mỗi vòng quét. Nó tạo đúng một slot UTC mỗi
ngày, claim slot qua SQLite và gọi pipeline đã có. Nhờ khóa DB, nhiều process
cùng mở cũng không thể train trùng một slot.
"""

from __future__ import annotations

import math
import logging
import time
from datetime import datetime, timedelta, timezone
from numbers import Integral, Real
from typing import Any, Callable, Dict, Optional

from config import LEARNING
from learning.store import LearningStore
log = logging.getLogger("learning.training_jobs")

DAILY_JOB_TYPE = "DAILY_ADAPTIVE_MAINTENANCE"
DAY_MS = 86_400_000


def _now_ms() -> int:
    return int(time.time() * 1000)


def _json_safe(value: Any) -> Any:
    """Chuẩn hóa kết quả numpy/pandas trước khi lưu JSON audit."""
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, Integral):
        return int(value)
    if isinstance(value, Real):
        number = float(value)
        return number if math.isfinite(number) else str(number)
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    return str(value)


def training_diagnostics(job: Dict[str, Any]) -> Dict[str, Any]:
    """Summarize the recorded slot only. Do not infer old reasons from today's config."""
    result = job.get("result")
    result = result if isinstance(result, dict) else {}

    def describe(data):
        data = data if isinstance(data, dict) else {}
        return {
            "status": data.get("status") or "not_recorded",
            "reason": data.get("reason") or data.get("decision_reason") or data.get("skip_reason") or "not_recorded",
            **{k: data[k] for k in ("samples", "new_labels", "span_days", "promoted") if k in data},
        }

    return {
        "primary": describe(result),
        **{k: describe(result.get(k)) for k in ("meta_label_candidate", "economic_setup_shadow",
                                                "outcome_factory", "policy_governance")},
        "training_inputs": result.get("training_inputs"),
        "prediction_sources": result.get("prediction_sources"),
    }


def daily_slot_ms(
    now_ms: int,
    *,
    hour_utc: int,
    minute_utc: int,
) -> int:
    """Slot gần nhất không nằm trong tương lai, theo UTC và không DST."""
    current = datetime.fromtimestamp(int(now_ms) / 1000.0, tz=timezone.utc)
    slot = current.replace(
        hour=int(hour_utc), minute=int(minute_utc), second=0, microsecond=0
    )
    if slot > current:
        slot -= timedelta(days=1)
    return int(slot.timestamp() * 1000)


def _today_slot_ms(now_ms: int, *, hour_utc: int, minute_utc: int) -> int:
    current = datetime.fromtimestamp(int(now_ms) / 1000.0, tz=timezone.utc)
    slot = current.replace(
        hour=int(hour_utc), minute=int(minute_utc), second=0, microsecond=0
    )
    return int(slot.timestamp() * 1000)


def training_schedule_snapshot(
    store: LearningStore,
    config: Any = LEARNING,
    *,
    now_ms: Optional[int] = None,
) -> Dict[str, Any]:
    current_ms = int(_now_ms() if now_ms is None else now_ms)
    enabled = bool(getattr(config, "daily_maintenance_enabled", True))
    hour = int(getattr(config, "daily_maintenance_hour_utc", 0))
    minute = int(getattr(config, "daily_maintenance_minute_utc", 15))
    if not enabled:
        jobs = store.list_training_jobs(1)
        return {
            "enabled": False,
            "timezone": "UTC",
            "hour_utc": hour,
            "minute_utc": minute,
            "due_now": False,
            "next_run_ms": None,
            "latest_job": jobs[0] if jobs else None,
        }

    today_slot_ms = _today_slot_ms(current_ms, hour_utc=hour, minute_utc=minute)
    if today_slot_ms > current_ms:
        # Trước giờ chạy của ngày đầu tiên, đợi slot hôm nay thay vì "bù"
        # slot hôm qua rồi lại chạy lần nữa chỉ vài phút sau. Ngoại lệ duy
        # nhất là một job hôm qua còn RUNNING để lease có thể recovery.
        previous_slot_ms = today_slot_ms - DAY_MS
        previous_job = store.get_training_job(DAILY_JOB_TYPE, previous_slot_ms)
        if previous_job and previous_job.get("status") == "RUNNING":
            slot_ms = previous_slot_ms
            current_job = previous_job
        else:
            slot_ms = today_slot_ms
            current_job = None
        due_now = False
        next_run_ms = today_slot_ms
    else:
        slot_ms = today_slot_ms
        current_job = store.get_training_job(DAILY_JOB_TYPE, slot_ms)
        due_now = current_job is None
        next_run_ms = slot_ms if due_now else slot_ms + DAY_MS
    jobs = store.list_training_jobs(1)
    return {
        "enabled": True,
        "timezone": "UTC",
        "hour_utc": hour,
        "minute_utc": minute,
        "current_slot_ms": slot_ms,
        "due_now": due_now,
        "next_run_ms": next_run_ms,
        "current_job_status": current_job.get("status") if current_job else None,
        "latest_job": jobs[0] if jobs else None,
    }


class DailyTrainingScheduler:
    """Điều phối job hằng ngày; callback chính là coordinator.maintenance."""

    def __init__(
        self,
        store: LearningStore,
        maintenance: Callable[[], Dict[str, Any]],
        config: Any = LEARNING,
    ):
        self.store = store
        self.maintenance = maintenance
        self.config = config

    @staticmethod
    def _final_status(result: Dict[str, Any]) -> str:
        primary = str(result.get("status") or "").lower()
        meta = result.get("meta_label_candidate")
        meta_status = str(meta.get("status") or "").lower() if isinstance(meta, dict) else ""
        factory = result.get("outcome_factory")
        factory_worked = bool(factory.get("work_performed")) if isinstance(factory, dict) else False
        economic = result.get("economic_setup_shadow")
        economic_worked = isinstance(economic, dict) and economic.get("status") == "trained_shadow"
        if (
            primary == "trained"
            or meta_status == "trained_candidate_only"
            or factory_worked
            or economic_worked
        ):
            return "SUCCEEDED"
        return "SKIPPED"

    def status(self, *, now_ms: Optional[int] = None) -> Dict[str, Any]:
        return training_schedule_snapshot(self.store, self.config, now_ms=now_ms)

    def run_due(
        self,
        *,
        now_ms: Optional[int] = None,
        trigger_source: str = "scanner",
    ) -> Dict[str, Any]:
        current_ms = int(_now_ms() if now_ms is None else now_ms)
        schedule = self.status(now_ms=current_ms)
        if not schedule["enabled"]:
            return {"status": "disabled", "schedule": schedule}

        slot_ms = int(schedule["current_slot_ms"])
        if slot_ms > current_ms:
            return {"status": "not_due", "schedule": schedule}
        claim = self.store.claim_training_job(
            job_type=DAILY_JOB_TYPE,
            scheduled_for_ms=slot_ms,
            trigger_source=trigger_source,
            now_ms=current_ms,
            stale_after_ms=int(
                getattr(self.config, "maintenance_stale_hours", 2)
            ) * 3_600_000,
        )
        if not claim["claimed"]:
            current = dict(claim.get("job") or {})
            return {
                "status": "running" if current.get("status") == "RUNNING" else "not_due",
                "job": current,
                "schedule": self.status(now_ms=current_ms),
            }

        job = dict(claim["job"])
        log.info(
            f"Bắt đầu daily learning job {str(job['job_id'])[:8]} "
            f"(slot={slot_ms}, attempt={job.get('attempt_count')})"
        )
        try:
            raw = self.maintenance()
            result = _json_safe(raw if isinstance(raw, dict) else {"result": raw})
            final_status = self._final_status(result)
            reason = result.get("reason") or result.get("decision_reason")
            if final_status == "SKIPPED":
                result["skip_reason"] = reason or "no_training_or_factory_work"
                reason = result["skip_reason"]
            finished = self.store.finish_training_job(
                str(job["job_id"]),
                status=final_status,
                result=result,
                now_ms=int(_now_ms() if now_ms is None else now_ms),
            )
            log.info(
                f"Daily learning job {str(job['job_id'])[:8]} kết thúc: "
                f"{final_status} ({reason or 'ok'})"
            )
            return {
                "status": "completed",
                "job_status": final_status,
                "job": finished,
                "schedule": self.status(now_ms=current_ms),
            }
        except Exception as exc:  # noqa: BLE001 - phải chốt ledger trước khi fail-open
            error = str(exc) or exc.__class__.__name__
            failed = self.store.finish_training_job(
                str(job["job_id"]),
                status="FAILED",
                result={"status": "error", "error_type": exc.__class__.__name__},
                error_message=error,
                now_ms=int(_now_ms() if now_ms is None else now_ms),
            )
            log.warning(
                f"Daily learning job {str(job['job_id'])[:8]} thất bại: {error}"
            )
            return {
                "status": "error",
                "job_status": "FAILED",
                "job": failed,
                "schedule": self.status(now_ms=current_ms),
            }
