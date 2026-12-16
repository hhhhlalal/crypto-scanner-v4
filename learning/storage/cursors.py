"""Outcome factory cursor tracking and count aggregation."""

from __future__ import annotations

from typing import Any, Dict, List, Optional
from learning.storage.helpers import _now_ms


def load_outcome_factory_cursors(
    store: Any,
    *,
    factory_version: str,
    strategy_version: str,
    exchange: Optional[str] = None,
) -> List[Dict[str, Any]]:
    clauses = ["factory_version=?", "strategy_version=?"]
    params: List[Any] = [str(factory_version), str(strategy_version)]
    if exchange:
        clauses.append("exchange=?")
        params.append(str(exchange))
    with store._connect() as conn:
        rows = conn.execute(
            "SELECT * FROM outcome_factory_cursors WHERE "
            + " AND ".join(clauses)
            + " ORDER BY updated_at_ms, symbol",
            params,
        ).fetchall()
    return [dict(row) for row in rows]


def upsert_outcome_factory_cursor(
    store: Any,
    *,
    factory_version: str,
    strategy_version: str,
    exchange: str,
    symbol: str,
    label_timeframe: str,
    last_event_time_ms: Optional[int],
    examined_events: int,
    samples_upserted: int,
    plans_created: int,
    last_status: str,
) -> None:
    """Cập nhật cursor và cộng counter theo một write nhỏ, idempotent theo key."""
    with store._connect() as conn:
        conn.execute(
            """
            INSERT INTO outcome_factory_cursors(
                factory_version, strategy_version, exchange, symbol,
                label_timeframe, last_event_time_ms, examined_events,
                samples_upserted, plans_created, last_status, updated_at_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(
                factory_version, strategy_version, exchange, symbol,
                label_timeframe
            ) DO UPDATE SET
                last_event_time_ms=CASE
                    WHEN excluded.last_event_time_ms IS NULL
                    THEN outcome_factory_cursors.last_event_time_ms
                    ELSE MAX(
                        COALESCE(outcome_factory_cursors.last_event_time_ms, 0),
                        excluded.last_event_time_ms
                    ) END,
                examined_events=outcome_factory_cursors.examined_events
                    + excluded.examined_events,
                samples_upserted=outcome_factory_cursors.samples_upserted
                    + excluded.samples_upserted,
                plans_created=outcome_factory_cursors.plans_created
                    + excluded.plans_created,
                last_status=excluded.last_status,
                updated_at_ms=excluded.updated_at_ms
            """,
            (
                str(factory_version),
                str(strategy_version),
                str(exchange),
                str(symbol),
                str(label_timeframe),
                int(last_event_time_ms) if last_event_time_ms is not None else None,
                max(0, int(examined_events)),
                max(0, int(samples_upserted)),
                max(0, int(plans_created)),
                str(last_status or "UNKNOWN")[:64],
                _now_ms(),
            ),
        )


def outcome_factory_counts(store: Any, sample_source: str) -> Dict[str, Any]:
    """Snapshot nhỏ cho CLI/dashboard, không đọc payload feature lớn."""
    with store._connect() as conn:
        row = conn.execute(
            """
            SELECT COUNT(*) AS samples,
                   SUM(CASE WHEN label_status='PENDING' THEN 1 ELSE 0 END) AS pending,
                   SUM(CASE WHEN label_status IN ('RESOLVED', 'AMBIGUOUS') THEN 1 ELSE 0 END) AS labeled,
                   SUM(CASE WHEN actionable=1 AND side IS NOT NULL THEN 1 ELSE 0 END) AS plans,
                   MIN(event_time_ms) AS first_ms,
                   MAX(event_time_ms) AS last_ms
            FROM signal_samples WHERE sample_source=?
            """,
            (str(sample_source),),
        ).fetchone()
        evaluations = conn.execute(
            """
            SELECT e.policy_version, COUNT(*) AS n
            FROM plan_evaluations e
            JOIN signal_samples s ON s.sample_id=e.sample_id
            WHERE s.sample_source=?
            GROUP BY e.policy_version ORDER BY e.policy_version
            """,
            (str(sample_source),),
        ).fetchall()
    return {
        "samples": int(row["samples"] or 0),
        "pending": int(row["pending"] or 0),
        "labeled": int(row["labeled"] or 0),
        "plans": int(row["plans"] or 0),
        "first_ms": row["first_ms"],
        "last_ms": row["last_ms"],
        "policy_evaluations": {
            str(item["policy_version"]): int(item["n"])
            for item in evaluations
        },
    }
