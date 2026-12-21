"""Observed WAVE decisions and outcomes. Attempts and registered IDs use separate denominators."""

from collections import Counter, defaultdict

from learning.tracking.helpers import NO_FILL_STATUSES


def _outcome(db, key, stages, end):
    trade = db.execute(
        """SELECT entry_touch_time_ms, confirmation_time_ms, fill_time_ms,
                  exit_time_ms, status, terminal_known_at_ms, require_retest_confirmation
           FROM paper_trades WHERE paper_trade_id=? AND strategy_type='WAVE'""",
        (key,),
    ).fetchone()
    if trade is None:
        stages["missing_trade"] += 1
        return "missing_trade"
    touch, confirm, fill, _exit_ms, status, known, required = trade
    # Historic snapshots lack a first-observed clock for each intermediate
    # transition. Never project their final state back into a shorter window.
    if end is not None and (known is None or known >= end):
        return "pending_or_unknown"
    if end is not None and any(t is not None and t >= end for t in trade[:4]):
        return "inconsistent_clocks"
    for name, stamp in zip(("touched", "confirmed", "filled", "closed"), trade):
        stages[name] += stamp is not None
    if fill is None:
        if status not in NO_FILL_STATUSES:
            return "pending_or_unknown"
        if touch is None:
            return "no_touch"
        if required and confirm is None:
            return "no_confirmation"
        return "no_fill"
    allocations = {
        status
        for status, opened, created in db.execute(
            """SELECT allocation_status,opened_at_ms,created_at_ms
               FROM paper_portfolio_positions WHERE paper_trade_id=?""",
            (key,),
        )
        if end is None
        or (created is not None and created < end and (opened is None or opened < end))
    }
    funded = bool(allocations.intersection(("OPEN", "CLOSED")))
    stages["funded"] += funded
    if funded:
        return "funded"
    return "not_funded" if allocations else "allocation_unknown"


def measure(scans, db, *, end=None):
    attempts, reasons, stages = Counter(), Counter(), Counter()
    ids = {}
    sides = defaultdict(lambda: {"attempts": Counter(), "outcomes": Counter()})
    for scan in scans:
        for row in scan["rows"]:
            if end is not None and row["decision_ms"] >= end:
                continue
            side = row.get("side") or "UNKNOWN"
            stages["before_filter"] += 1
            stages["selected"] += row.get("selected_rank") is not None
            outcome = row["outcome"]
            attempts[outcome] += 1
            sides[side]["attempts"][outcome] += 1
            if row.get("reason"):
                reasons[row["reason"]] += 1
            if outcome == "registered":
                if row.get("intent_id"):
                    ids.setdefault(row["intent_id"], side)
                else:
                    stages["missing_intent"] += 1
    outcomes = Counter()
    for key, side in ids.items():
        label = _outcome(db, key, stages, end)
        sides[side]["outcomes"][label] += 1
        outcomes[label] += 1
    return {
        "scans": len(scans),
        "decisions": dict(attempts),
        "reasons": dict(reasons),
        "registered_ids": len(ids),
        "stages": dict(stages),
        "outcomes": dict(outcomes),
        "by_side": dict(sides),
    }
