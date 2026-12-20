"""K9 counterfactuals. Replay all attempts in time order on a disposable copy."""

from collections import Counter

from config import DATA_QUALITY
from learning.tracking.helpers import NO_FILL_STATUSES
from learning.wave.replay import Case, replay
from learning.wave.snapshot import _valid


def deadline(case):
    return case.row["signal_time_ms"] + case.row["entry_expiry_bars"] * case.interval


def release(case, path):
    if path["plan_status"] in NO_FILL_STATUSES:
        return deadline(case)
    return path.get("known_at_ms") or 2**63 - 1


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
    if (
        blocker["fill_time_ms"] is not None
        or (path.get("fill_time_ms") or 2**63 - 1) <= at
    ):
        return "already_filled", 0
    last = min(until, ((at - grace) // iv) * iv)
    if received_through < last:
        return "late_bars", 0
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
        touched = path.get("entry_touch_time_ms")
        if blocker["entry_touch_time_ms"] is not None or (
            touched is not None and touched + iv <= at
        ):
            return "already_touched", 0
        expiry = min(expiry, (until - signal) // iv)
        status = "replaced"
    if signal + expiry * iv < ((at + iv - 1) // iv + 1) * iv:
        return "no_complete_bar", 0
    return status, expiry


def received(conn, case, at):
    r = case.row
    start = r["signal_time_ms"]
    stamp = start
    for t, arrival in conn.execute(
        """SELECT event_time_ms,ingested_at_ms FROM bars WHERE exchange=?
        AND symbol=? AND timeframe=? AND event_time_ms>=? AND event_time_ms<? ORDER BY event_time_ms""",
        (r["exchange"], r["symbol"], r["timeframe"], start, min(deadline(case), at)),
    ):
        if t != stamp or not t + case.interval <= arrival <= at:
            break
        stamp += case.interval
    return stamp


def _case(conn, store, row, iv, end):
    start, n = row["signal_time_ms"], row["tracking_horizon_bars"]
    if not 0 < n <= 1000 or start + n * iv + DATA_QUALITY.candle_close_grace_ms > end:
        return None
    bars = store._future_bars(dict(row, event_time_ms=start), n, conn=conn)
    if len(bars) != n or any(
        not _valid(b) or b["event_time_ms"] != start + i * iv
        for i, b in enumerate(bars)
    ):
        return None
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
        for at, blocked, _, item in sorted(events, key=lambda x: x[:3]):
            r = item["row"] if blocked else item.row
            symbol = (r["exchange"], r["symbol"])
            key = r["paper_trade_id"]
            if key in admitted:
                counts["later_duplicate"] += 1
                continue
            slot = slots.get(symbol)
            if not blocked:
                if (
                    slot
                    and release(slot, outcomes[slot.key])
                    + DATA_QUALITY.candle_close_grace_ms
                    > at
                ):
                    counts["slot_reserved"] += 1
                    continue
                case, path = item, paths[key]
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
                action, expiry = classify(
                    old,
                    paths[old.key],
                    blockers[0],
                    r,
                    old.interval,
                    at,
                    received_through=received(conn, old, at),
                    allow_replace=replace_once,
                )
                if not expiry:
                    counts[action] += 1
                    continue
                case = _case(
                    conn,
                    tracker.store,
                    dict(r, entry_expiry_bars=expiry),
                    old.interval,
                    end,
                )
                if not case:
                    counts["missing_path"] += 1
                    continue
                if stress_fn:
                    case = stress_fn(case)
                path = replay(tracker, case, "E0")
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
