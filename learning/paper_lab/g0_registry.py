"""Fenced G0 checkpoints in the existing, non-overlapping PAPER registry."""

import json

from . import registry
from .journal import DAY
from .trial import digest

VERSION = "paper-g0-v1"
FINAL = ("stop", "descriptive_only", "manual_design_review")


def _state(db, key):
    row = registry._get(db, key)
    plan = json.loads(row["plan"])
    if plan.get("version") != VERSION or digest(plan) != key:
        raise ValueError("Expected an intact G0 plan")
    state = json.loads(row["evidence"]) if row["evidence"] else {"history": []}
    return row, plan, state


def history(key):
    with registry._transaction() as db:
        return _state(db, key)[2]["history"]


def claim(key, day, evidence):
    with registry._transaction(write=True) as db:
        row, plan, state = _state(db, key)
        now = registry.now_ms()
        if row["result"] is not None:
            raise ValueError("G0 closed")
        if plan["milestones"][len(state["history"])] != day:
            raise ValueError("Unexpected G0 checkpoint")
        if now < plan["start_ms"] + day * DAY:
            raise ValueError("Checkpoint not due")
        if (row["lease_until"] or 0) > now:
            raise ValueError("G0 review in progress")
        pending = {"day": day, "evidence": evidence}
        if state.setdefault("pending", pending) != pending:
            raise ValueError("Different G0 evidence on retry")
        attempt = row["attempt"] + 1
        db.execute(
            "UPDATE paper_review_periods SET evidence=?,attempt=?,lease_until=? WHERE digest=?",
            (registry.canonical(state), attempt, now + registry.LEASE_MS, key),
        )
        return attempt


def finish(key, attempt, report):
    with registry._transaction(write=True) as db:
        row, plan, state = _state(db, key)
        if (
            row["attempt"] != attempt
            or row["result"] is not None
            or (row["lease_until"] or 0) <= registry.now_ms()
        ):
            raise ValueError("G0 lease lost")
        pending = state.pop("pending")
        if pending["day"] != report["day"] or report["evidence"] != pending["evidence"]:
            raise ValueError("Checkpoint changed")
        done = report["status"] in FINAL
        if not done and report["day"] == plan["budget_days"]:
            raise ValueError("Cannot extend a G0 window")
        state["history"].append(report)
        db.execute(
            "UPDATE paper_review_periods SET evidence=?,lease_until=NULL,result=? WHERE digest=?",
            (
                registry.canonical(state),
                registry.canonical(report) if done else None,
                key,
            ),
        )


def abort(key):
    """Explicitly end observation even after lost media or a change of software."""
    with registry._transaction(write=True) as db:
        row, _, state = _state(db, key)
        if row["result"] is not None:
            raise ValueError("G0 closed")
        report = {
            "status": "stop",
            "reason": "operator_stop",
            "trial_sha256": key,
            "auto_promote": False,
            "reviewed_ms": registry.now_ms(),
        }
        state["history"].append(report)
        db.execute(
            "UPDATE paper_review_periods SET evidence=?,lease_until=NULL,result=? WHERE digest=?",
            (registry.canonical(state), registry.canonical(report), key),
        )
        return report
