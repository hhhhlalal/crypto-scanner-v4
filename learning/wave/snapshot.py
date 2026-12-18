"""Strict WAVE cohort. Migrate a private backup and never write to the supplied file."""

import hashlib
import json
import sqlite3
from collections import Counter
from contextlib import closing, contextmanager
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory

from config import DATA_QUALITY, PAPER_PORTFOLIO
from learning.tracking.helpers import (
    NO_FILL_STATUSES,
    RESOLVED_EXIT_STATUSES,
    _json_dict,
)
from learning.storage.data_quality import timeframe_to_milliseconds
from learning.evaluation.paper_vps_audit import _decisions, _evidence
from learning.store import LearningStore
from learning.wave.cash import original_ledgers
from learning.wave.entry import number
from learning.wave.replay import Case


@contextmanager
def snapshot(path, *, fingerprint=False):
    uri = Path(path).resolve(strict=True).as_uri() + "?mode=ro"
    with TemporaryDirectory() as tmp:
        clone = str(Path(tmp) / "wave.db")
        with closing(sqlite3.connect(uri, uri=True)) as source, closing(sqlite3.connect(clone)) as dest:
            source.execute("PRAGMA query_only=ON")
            if not source.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='paper_trades'"
            ).fetchone():
                raise ValueError("Expected a paper snapshot")
            source.backup(dest)
        # Hash a consistent backup (including WAL), before private migrations.
        if fingerprint:
            digest = hashlib.sha256()
            with open(clone, "rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
        with closing(LearningStore(clone)) as store:
            if fingerprint:
                store.snapshot_sha256 = digest.hexdigest()
            yield store


def _verify(row, decision, iv):
    status = _evidence(row, decision)
    if status != "current":
        return status
    signature = ("signal_decided_at_ms", "exchange", "symbol", "side", "strategy_version", "policy_version")
    if (
        decision["strategy_type"] != "SWING"
        or decision["swing_timeframe"] != row["timeframe"]
        or any(decision[k] != row[k] for k in signature)
    ):
        return "decision_mismatch"
    signal, decided, eligible = (
        row[k] for k in ("signal_time_ms", "signal_decided_at_ms", "fill_eligible_at_ms")
    )
    cutoff = decision["swing_cutoff_ms"]
    grace = DATA_QUALITY.candle_close_grace_ms
    if (
        not all(type(v) is int and v > 0 for v in (signal, decided, eligible, cutoff))
        or signal != decision["swing_close_ms"]
        or signal != decision["feature_available_at_ms"]
        or not signal + grace <= cutoff <= decided < signal + iv + grace
        or eligible < decided
    ):
        return "clock_mismatch"
    if any(
        row[k] is not None and row[k] < eligible
        for k in ("entry_touch_time_ms", "confirmation_time_ms", "fill_time_ms")
    ):
        return "early_event"
    if row["status"] not in RESOLVED_EXIT_STATUSES | NO_FILL_STATUSES:
        return "not_terminal"
    fill = row["fill_time_ms"]
    terminal = row["terminal_at_ms"] or row["exit_time_ms"]
    if (
        not terminal
        or terminal + iv < eligible
        or (row["status"] in RESOLVED_EXIT_STATUSES) != (fill is not None)
        or (
            fill is not None
            and (
                fill < eligible + iv
                or terminal < fill
                or row["confirmation_time_ms"] != fill
                or row["entry_touch_time_ms"] is None
                or row["entry_touch_time_ms"] + iv > fill
            )
        )
        or (
            row["partial_time_ms"] is not None
            and (not fill or not fill <= row["partial_time_ms"] <= terminal)
        )
    ):
        return "inconsistent_events"
    if not row["require_retest_confirmation"] or row["execution_model"] == "bid-ask-single-entry-v1":
        return "unsupported_execution"
    if (
        row["decision_snapshot_version"] != 1
        or number(row["decision_spread_bps"]) is None
        or row["decision_spread_bps"] < 0
    ):
        return "missing_decision_spread"
    if row["side"] not in ("LONG", "SHORT") or any(
        (number(row[k]) or 0) <= 0
        for k in (
            "entry_low",
            "entry_high",
            "planned_entry",
            "stop_loss",
            "take_profit_1",
            "tracking_horizon_bars",
        )
    ):
        return "invalid_plan"
    sign = 1 if row["side"] == "LONG" else -1
    p = row["planned_entry"]
    if (
        not row["entry_low"] <= p <= row["entry_high"]
        or sign * (p - row["stop_loss"]) <= 0
        or sign * (row["take_profit_1"] - p) <= 0
    ):
        return "invalid_plan"


def _valid(bar):
    return (
        all(number(bar[k]) is not None for k in ("low", "high", "open", "close"))
        and 0 < bar["low"] <= min(bar["open"], bar["close"]) <= max(bar["open"], bar["close"]) <= bar["high"]
    )


def verified(store, strategy, policy, as_of):
    cases, excluded, versions, settings = [], Counter(), Counter(), Counter()
    with store._connect() as conn:
        registered, _ = _decisions(conn)
        ledger = original_ledgers(conn)
        rows = conn.execute(
            """SELECT * FROM paper_trades WHERE strategy_type='WAVE'
            AND strategy_version=? AND policy_version=? ORDER BY signal_decided_at_ms,paper_trade_id""",
            (strategy, policy),
        )
        for item in rows:
            row = dict(item)
            try:
                iv = timeframe_to_milliseconds(row["timeframe"])
            except ValueError:
                excluded["invalid_timeframe"] += 1
                continue
            reason = _verify(row, registered.get(row["paper_trade_id"]), iv)
            if reason:
                excluded[reason] += 1
                continue
            n, start = row["tracking_horizon_bars"], row["signal_time_ms"]
            if (
                start + n * iv + DATA_QUALITY.candle_close_grace_ms > as_of
                or (row["terminal_known_at_ms"] or 0) > as_of
            ):
                excluded["immature"] += 1
                continue
            bars = store._future_bars(dict(row, event_time_ms=start), n, conn=conn)
            if len(bars) != n or any(
                b["event_time_ms"] != start + i * iv or not _valid(b) for i, b in enumerate(bars)
            ):
                excluded["missing_or_invalid_bars"] += 1
                continue
            row.update(spread_bps_at_signal=row["decision_spread_bps"])
            ctx = _json_dict(row["wave_context_json"])
            versions[ctx.get("sha") or "unknown"] += 1
            settings[ctx.get("settings_sha256") or "unknown"] += 1
            cases.append(Case(row, bars, iv))
    return cases, {
        "scoped": len(cases) + sum(excluded.values()),
        "verified": len(cases),
        "excluded": dict(excluded),
        "source_ledger": ledger,
        "source_commits": dict(versions),
        "source_settings": dict(settings),
    }


def split(cases, holdout):
    times = sorted({c.row["signal_decided_at_ms"] for c in cases})
    boundary = times[len(times) * 85 // 100] if len(times) >= 2 else None
    if not boundary:
        return ([] if holdout else cases), boundary
    if holdout:
        return [c for c in cases if c.row["signal_decided_at_ms"] >= boundary], boundary
    return [
        c
        for c in cases
        if c.row["signal_decided_at_ms"] < boundary
        and c.row["signal_time_ms"] + len(c.bars) * c.interval + DATA_QUALITY.candle_close_grace_ms
        < boundary
        and (c.row.get("terminal_known_at_ms") or 0) < boundary
    ], boundary


def locked_split(store, cases, as_of, config, holdout, expected):
    """Verify the complete private backup, frozen cohort, cutoff and run parameters before scoring."""
    development, boundary = split(cases, False)
    test, _ = split(cases, True)
    sizing = asdict(PAPER_PORTFOLIO)
    sizing.pop("account_id", None)
    manifest = dict(version="paired-e0-v1", database_sha256=store.snapshot_sha256, as_of_ms=as_of,
                    boundary_ms=boundary, config=config, portfolio=sizing,
                    grace=DATA_QUALITY.candle_close_grace_ms,
                    development=[c.key for c in development], reserved=[c.key for c in test])
    digest = hashlib.sha256(json.dumps(manifest, sort_keys=True, allow_nan=False).encode()).hexdigest()
    if expected and expected != digest:
        raise ValueError("Split mismatch: snapshot, cohort, as-of time or configuration changed")
    if holdout and test and not expected:
        raise ValueError("Run development first, reuse --as-of-ms and supply --expect-split from split.sha256")
    return development, test, {
        "sha256": digest, "database_sha256": store.snapshot_sha256, "locked": bool(expected),
        "holdout": holdout, "boundary_ms": boundary, "development": len(development), "reserved": len(test),
        "purged": len(cases) - len(development) - len(test),
    }
