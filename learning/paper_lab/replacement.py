"""K9 counterfactuals. Replay all attempts in time order on a disposable copy."""

from collections import Counter

from config import DATA_QUALITY
from learning.tracking.helpers import (
    NO_FILL_STATUSES,
    RESOLVED_EXIT_STATUSES,
    _policy_for_trade,
)
from learning.tracking.trade_lifecycle import simulate_retest_plan
from learning.wave.replay import Case, replay
from learning.wave.snapshot import _valid


def deadline(case):
    return case.row["signal_time_ms"] + case.row["entry_expiry_bars"] * case.interval


def classify(old, path, blocker, row, iv, at, *, received_through, allow_replace):
    """Read only events whose bars have closed by this decision, never future outcomes."""
    until = deadline(old)
    grace = DATA_QUALITY.candle_close_grace_ms
    if (
        blocker["paper_trade_id"] != old.key
        or old.row["symbol"] != row["symbol"]
        or old.row["exchange"] != row["exchange"]
        or old.interval != iv
        or old.row["timeframe"] != row["timeframe"]
        or at <= old.row["signal_decided_at_ms"]
    ):
        return "different_blocker", 0
    last = min(until, ((at - grace) // iv) * iv)
    if received_through < last:
        return "late_bars", 0
    if any(
        p.get("fill_time_ms") is not None and p["fill_time_ms"] <= last
        for p in (path, blocker)
    ):
        return "already_filled", 0
    signal = row["signal_time_ms"]
    expiry = row["entry_expiry_bars"]
    if at >= until + grace:
        if path["plan_status"] not in NO_FILL_STATUSES:
            return "unverified_expiry", 0
        status = "released"
    else:
        if (
            not allow_replace
            or row["side"] != old.row["side"]
            or signal <= old.row["signal_time_ms"]
        ):
            return "keep", 0
        if any(
            p.get("entry_touch_time_ms") is not None
            and p["entry_touch_time_ms"] + iv <= last
            for p in (path, blocker)
        ):
            return "already_touched", 0
        expiry = min(expiry, (until - signal) // iv)
        status = "replaced"
    if signal + expiry * iv < ((at + iv - 1) // iv + 1) * iv:
        return "no_complete_bar", 0
    return status, expiry


def _prefix(conn, row, iv, limit, at):
    start = row["signal_time_ms"]
    bars = []
    for bar in conn.execute(
        """SELECT event_time_ms,ingested_at_ms,open,high,low,close,volume
           FROM bars WHERE exchange=? AND symbol=? AND timeframe=?
           AND event_time_ms>=? AND event_time_ms<? ORDER BY event_time_ms""",
        (row["exchange"], row["symbol"], row["timeframe"], start, limit),
    ):
        t, arrival = bar["event_time_ms"], bar["ingested_at_ms"]
        if (
            t != start + len(bars) * iv
            or type(arrival) is not int
            or not t + iv <= arrival <= at
            or not _valid(bar)
        ):
            break
        bars.append(dict(bar))
    return bars


def visible(conn, case, at):
    """Recompute the state from the received prefix, independently of the final label."""
    r, iv = case.row, case.interval
    start = r["signal_time_ms"]
    horizon = start + r["tracking_horizon_bars"] * iv
    limit = min(horizon, ((at - DATA_QUALITY.candle_close_grace_ms) // iv) * iv)
    bars = _prefix(conn, r, iv, limit, at)
    through = start + len(bars) * iv
    try:
        if not r["require_retest_confirmation"] or r["fill_eligible_at_ms"] is None:
            raise ValueError("Cannot verify reservation")
        current = simulate_retest_plan(
            r,
            bars,
            interval_ms=iv,
            policy=_policy_for_trade(r),
            observation_complete=through == horizon,
        )
    except (TypeError, ValueError, KeyError, OverflowError):
        return {"plan_status": "UNKNOWN"}, through, "invalid_snapshot"
    if current["plan_status"] in RESOLVED_EXIT_STATUSES | NO_FILL_STATUSES:
        reason = None
    elif through < limit:
        reason = (
            "late_exit_bars" if current.get("fill_time_ms") is not None else "late_bars"
        )
    else:
        reason = "slot_reserved"
    return current, through, reason


def _case(conn, row, iv, end):
    start, n = row["signal_time_ms"], row["tracking_horizon_bars"]
    if not 0 < n <= 1000 or start + n * iv + DATA_QUALITY.candle_close_grace_ms > end:
        return None
    # Incomplete outcome data cannot undo an earlier admission. Keep the
    # reservation and account for the unknown label separately.
    bars = _prefix(conn, row, iv, start + n * iv, end)
    # Only schema fields can enter SQL. Reuse an intent ID if registered later.
    columns = {r[1] for r in conn.execute("PRAGMA table_info(paper_trades)")}
    record = {k: v for k, v in row.items() if k in columns}
    fresh = dict.fromkeys(columns)
    fresh["_replacement_record"] = record
    fresh.update(record)
    fresh["_research_horizon_ms"] = end
    fresh.update(spread_bps_at_signal=row["decision_spread_bps"])
    return Case(fresh, bars, iv)


def stage_replacements(db, cases):
    """Called inside the same savepoint as the trial, before any fills."""
    for case in cases:
        record = case.row.get("_replacement_record")
        if not record:
            continue
        cols = ",".join(record)
        marks = ",".join("?" for _ in record)
        db.execute(
            f"INSERT OR IGNORE INTO paper_trades ({cols}) VALUES ({marks})",
            tuple(record.values()),
        )
        if not db.execute(
            "SELECT 1 FROM paper_trades WHERE paper_trade_id=?", (case.key,)
        ).fetchone():
            raise ValueError("Conflicting replacement identity")


def _unlabelled(conn, journal, by_id, start, end):
    # The verified cohort excludes incomplete outcomes. Those orders still
    # occupied a slot when the next setup arrived. Reconstruct only their
    # reservation from registration-time fields, never their cash result.
    for key, (at, _) in getattr(journal, "registered", {}).items():
        if key in by_id or not start <= at < end:
            continue
        item = conn.execute(
            """SELECT * FROM paper_trades WHERE paper_trade_id=? AND signal_decided_at_ms=?
               AND strategy_type='WAVE' AND timeframe='15m'""",
            (key, at),
        ).fetchone()
        if item is None:
            continue
        row = dict(item)
        if getattr(journal, "scope", None) != (
            f"{row['exchange']}:{row['strategy_version']}:{row['policy_version']}:15m"
        ):
            continue
        n = row["tracking_horizon_bars"]
        if (
            not isinstance(n, int)
            or not isinstance(row["signal_time_ms"], int)
            or not 0 < n <= 1000
            or row["signal_time_ms"] + n * 900000 + DATA_QUALITY.candle_close_grace_ms
            > end
        ):
            continue
        yield Case(row, [], 900000)


def schedule(
    tracker, cases, paths, journal, start, end, replace_once, *, stress_fn=None
):
    counts = Counter()
    by_id = {c.key: c for c in cases}
    selected = {}
    admitted = set()
    changed = set()
    events = [(c.row["signal_decided_at_ms"], 0, c.key, c) for c in cases]
    events.extend(
        (stamp, 1, key, p) for stamp, key, p in journal.blocked if start <= stamp < end
    )
    slots = {}
    outcomes = {}
    trace = []
    with tracker.store._connect() as conn:
        for case in _unlabelled(conn, journal, by_id, start, end):
            if stress_fn and case.row.get("fill_eligible_at_ms") is not None:
                case = stress_fn(case)
            by_id[case.key] = case
            events.append((case.row["signal_decided_at_ms"], 0, case.key, case))
        for at, blocked, _, item in sorted(events, key=lambda x: x[:3]):
            r = item["row"] if blocked else item.row
            symbol = (r["exchange"], r["symbol"])
            key = r["paper_trade_id"]
            if key in admitted:
                counts["later_duplicate"] += 1
                continue
            slot = slots.get(symbol)
            if not blocked:
                if slot:
                    _, through, reason = visible(conn, slot, at)
                    if reason:
                        counts[reason] += 1
                        trace.append(
                            {
                                "action": "hold",
                                "reason": reason,
                                "old": slot.key,
                                "new": key,
                                "at_ms": at,
                                "through_ms": through,
                            }
                        )
                        continue
                case = item
                path = paths.get(key)
                if path is None:
                    path = {
                        "paper_trade_id": key,
                        "plan_status": "UNKNOWN",
                        "fill_time_ms": None,
                        "reason": "unverified_registration",
                    }
            else:
                if (
                    r["signal_time_ms"]
                    + r["tracking_horizon_bars"] * 900000
                    + DATA_QUALITY.candle_close_grace_ms
                    > end
                ):
                    counts["immature"] += 1
                    continue
                blockers = item["blockers"]
                if len(blockers) == 1 and blockers[0]["signal_time_ms"] < start:
                    counts["prior_window"] += 1
                    continue
                if len(blockers) != 1 or blockers[0]["paper_trade_id"] not in by_id:
                    counts["missing_blocker"] += 1
                    continue
                old = by_id[blockers[0]["paper_trade_id"]]
                if not slot or slot.key != old.key or old.key in changed:
                    counts["already_changed"] += 1
                    continue
                if (
                    r["strategy_version"] != old.row["strategy_version"]
                    or r["policy_version"] != old.row["policy_version"]
                    or not r["require_retest_confirmation"]
                    or r["signal_time_ms"] > at
                    or r["signal_decided_at_ms"] != at
                    or r["decision_spread_bps"] is None
                    or r["fill_eligible_at_ms"] != at
                ):
                    counts["invalid_snapshot"] += 1
                    continue
                current, through, hold = visible(conn, old, at)
                if hold == "invalid_snapshot":
                    counts[hold] += 1
                    continue
                action, expiry = classify(
                    old,
                    current,
                    blockers[0],
                    r,
                    old.interval,
                    at,
                    received_through=through,
                    allow_replace=replace_once,
                )
                if not expiry:
                    counts[action] += 1
                    continue
                case = _case(
                    conn,
                    dict(r, entry_expiry_bars=expiry),
                    old.interval,
                    end,
                )
                if not case:
                    counts["missing_path"] += 1
                    continue
                if stress_fn:
                    case = stress_fn(case)
                if len(case.bars) == r["tracking_horizon_bars"]:
                    path = replay(tracker, case, "E0")
                else:
                    path = {
                        "paper_trade_id": case.key,
                        "plan_status": "UNKNOWN",
                        "fill_time_ms": None,
                        "reason": "missing_path",
                    }
                if action == "replaced":
                    del selected[old.key]
                    del outcomes[old.key]
                changed.add(old.key)
                counts[action] += 1
                trace.append(
                    {
                        "action": action,
                        "at_ms": at,
                        "old": old.key,
                        "new": key,
                        "deadline_ms": deadline(case),
                    }
                )
            admitted.add(key)
            selected[key] = case
            outcomes[key] = path
            slots[symbol] = case
    return list(selected.values()), outcomes, {"counts": counts, "trace": trace}
