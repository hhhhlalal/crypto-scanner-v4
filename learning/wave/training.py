"""Offline diagnostics. Job state and model registry counts have distinct scopes."""

from collections import Counter

from learning.tracking.helpers import _json_dict


def diagnostics(store, strategy):
    counts, reasons, recent = Counter(), Counter(), []
    with store._connect() as conn:
        for job in conn.execute(
            "SELECT scheduled_for_ms, status, result_json FROM training_jobs "
            "ORDER BY scheduled_for_ms DESC, job_id"
        ):
            counts[job["status"]] += 1
            if job["status"] != "SKIPPED":
                continue
            raw = _json_dict(job["result_json"])
            parts = {
                "primary": raw,
                **{
                    k: raw[k]
                    for k in ("economic_setup_shadow", "meta_label_candidate", "outcome_factory")
                    if isinstance(raw.get(k), dict)
                },
            }
            why = {
                k: str(v.get("reason") or v.get("decision_reason") or v.get("status") or "unknown")
                for k, v in parts.items()
            }
            reasons.update(f"{k}.{v}" for k, v in why.items())
            if len(recent) < 10:
                recent.append({"slot_ms": job["scheduled_for_ms"], "reasons": why})
        runs = conn.execute(
            "SELECT COUNT(*), COUNT(CASE WHEN strategy_version=? THEN 1 END) FROM model_runs", (strategy,)
        ).fetchone()
    return {
        "all_jobs": dict(counts),
        "skipped_reasons": dict(reasons),
        "latest_skipped": recent,
        "all_model_runs": runs[0],
        "strategy_model_runs": runs[1],
    }


def verified_walk(tracker, cases, strategy, policy, holdout, times):
    from learning.economic_learning import build_economic_learning_frame
    from learning.research.shadow_walk import walk_forward

    frame = build_economic_learning_frame(
        tracker.store,
        tracker.cost_model,
        strategy_version=strategy,
        policy_version=policy,
        shadow_context=True,
    )
    clocks = {c.key: c.row.get("_evidence_available_ms") for c in cases}
    frame = frame.loc[frame.paper_trade_id.isin(list(clocks))].copy()
    if not frame.empty and any(clock is not None for clock in clocks.values()):
        # The same information constraint applies to each training fold and
        # its validation labels. walk_forward purges timestamps at the boundary.
        available = frame.paper_trade_id.map(clocks)
        frame["label_available_at_ms"] = frame.label_available_at_ms.clip(lower=available)
    return walk_forward(frame, holdout=holdout, decision_times=times)
