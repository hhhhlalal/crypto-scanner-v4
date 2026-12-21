"""Offline-only feature reuse benchmark and purged direction candidate."""

import itertools
import json
from collections import defaultdict
from dataclasses import asdict
from hashlib import sha256
from time import perf_counter

import numpy as np
import pandas as pd

from config import LEARNING, TIMEFRAMES
from learning.evaluation.paper_observations import funnel, r6
from learning.research.indicator_reuse import FrameProbe
from learning.storage.data_quality import timeframe_to_milliseconds
from learning.wave.training import diagnostics, verified_walk
from market.technical import analyze_symbol

from .books import tracker_for
from .cohort import select_wave
from .journal import DAY

IV = 900000


def distribution(values):
    if not values:
        return {"n": 0}
    return {"n": len(values), "p95": float(np.percentile(values, 95))}


def _load(db, exchange, symbol, at):
    bundle = {}
    for tf in TIMEFRAMES.timeframes:
        iv = timeframe_to_milliseconds(tf)
        rows = db.execute(
            """SELECT event_time_ms,open,high,low,close,volume FROM bars
             WHERE exchange=? AND symbol=? AND timeframe=? AND event_time_ms<=? AND ingested_at_ms<=?
             ORDER BY event_time_ms DESC LIMIT ?""",
            (exchange, symbol, tf, at - iv, at, TIMEFRAMES.ohlcv_limit),
        ).fetchall()
        if (
            len(rows) < 60
            or rows[0][0] + 2 * iv <= at
            or any(a[0] - b[0] != iv for a, b in itertools.pairwise(rows))
        ):
            continue
        frame = pd.DataFrame.from_records(
            rows[::-1], columns=["t", "open", "high", "low", "close", "volume"]
        )
        frame.index = pd.to_datetime(frame.pop("t"), utc=True, unit="ms")
        bundle[tf] = frame
    return bundle


def _order(rows):
    return sorted(rows, key=lambda k: (-rows[k].trend_score, -rows[k].volume_score, k))


def benchmark(db, start, end, *, cycles=24, limit=8):
    if not 1 <= cycles <= 200 or not 1 <= limit <= 100:
        raise ValueError("Out of benchmark range")
    cache = FrameProbe()
    universe = db.execute(
        """SELECT exchange,symbol FROM bars WHERE timeframe='15m'
        AND event_time_ms>=? AND event_time_ms<? GROUP BY 1,2 ORDER BY 1,2 LIMIT ?""",
        (start, end, limit),
    ).fetchall()
    anchors = [
        r[0]
        for r in db.execute(
            """SELECT DISTINCT event_time_ms+? FROM bars WHERE timeframe='15m'
        AND event_time_ms>=? AND event_time_ms+?<? ORDER BY 1 DESC LIMIT ?""",
            (IV, start, IV, end, cycles),
        )
    ]
    mismatch = rank_changes = skipped = 0
    times = defaultdict(list)
    for i, anchor in enumerate(reversed(anchors)):
        for offset, group in ((30000, "minute0"), (150000, "other")):
            if anchor + offset >= end:
                continue
            data = {(ex, s): _load(db, ex, s, anchor + offset) for ex, s in universe}
            batch = {k: v for k, v in data.items() if "15m" in v}
            skipped += len(data) - len(batch)
            if not batch:
                continue
            output = {}
            for cached in (bool(i % 2), not bool(i % 2)):
                before = perf_counter()
                output[cached] = {}
                for key, frames in batch.items():

                    def compute(tf, frame, identity=key):
                        return cache.compute(identity, tf, frame)

                    output[cached][key] = analyze_symbol(
                        key[1], frames, compute=compute if cached else None
                    )
                times[group, cached].append((perf_counter() - before) * 1000)
            for key in batch:
                mismatch += asdict(output[True][key]) != asdict(output[False][key])

            rank_changes += _order(output[True]) != _order(output[False])
    groups = {}
    for group in ("minute0", "other"):
        a = distribution(times[group, False])
        b = distribution(times[group, True])
        groups[group] = {
            "uncached_ms": a,
            "cached_ms": b,
            "reduction": 1 - b["p95"] / a["p95"] if a.get("p95") else None,
        }
    first = groups["minute0"]
    return {
        "scope": "TA only",
        "groups": groups,
        "cache_hits": cache.hits,
        "calls": cache.calls,
        "skipped": skipped,
        "mismatches": mismatch,
        "rank_changes": rank_changes,
        "target_met": not (skipped or mismatch or rank_changes)
        and first["cached_ms"]["n"] >= 20
        and (first["reduction"] or 0) >= 0.2,
        "enabled_in_scanner": False,
    }


def candidate(rows):
    rows = sorted(rows, key=lambda r: r[0])
    cutoff = rows[len(rows) * 4 // 5][0] if rows else 0
    train = [r for r in rows if r[0] < cutoff and r[1] < cutoff]
    test = [r for r in rows if r[0] >= cutoff]
    days = (train[-1][0] - train[0][0]) / DAY if train else 0
    reasons = []
    if len(train) < max(500, LEARNING.min_training_samples):
        reasons.append("training_samples")
    if days < max(30, LEARNING.min_training_days):
        reasons.append("days")
    if not test or len({r[3] for r in train}) != 2:
        reasons.append("classes_or_holdout")
    info = {
        "train": len(train),
        "test": len(test),
        "cutoff_ms": cutoff,
        "purged": len(rows) - len(test) - len(train),
        "train_days": days,
        "blockers": reasons,
        "target": "price_up_12h",
        "features": ["score", "atr_fraction", "direction"],
    }
    if reasons:
        return dict(info, status="insufficient_data")
    from sklearn.linear_model import LogisticRegression
    from sklearn.preprocessing import StandardScaler

    scaler = StandardScaler().fit([r[2] for r in train])
    model = LogisticRegression(random_state=0, max_iter=500).fit(
        scaler.transform([r[2] for r in train]), [r[3] for r in train]
    )
    p = model.predict_proba(scaler.transform([r[2] for r in test]))[:, 1]
    y = np.array([r[3] for r in test])
    return dict(
        info,
        status="offline_candidate",
        method="logistic",
        train_hash=sha256(json.dumps(train).encode()).hexdigest(),
        mean=scaler.mean_.tolist(),
        scale=scaler.scale_.tolist(),
        coef=model.coef_[0].tolist(),
        intercept=float(model.intercept_[0]),
        brier=float(np.mean((p - y) ** 2)),
        base_brier=float(np.mean((np.mean([r[3] for r in train]) - y) ** 2)),
        accuracy=float(np.mean((p >= 0.5) == y)),
    )


def ml(store, journal, start, end, strategy, policy, *, exchange="binance"):
    if journal.scope != f"{exchange}:{strategy}:{policy}:15m" or journal.window != (start, end):
        raise ValueError("ML and observation scopes differ")
    rows = []
    labels = r6(journal.scans, examples=rows)
    with store._connect() as db:
        stages = funnel(journal.scans, db, end=end)
    cases, scope, _ = select_wave(store, strategy, policy, start, end, exchange)
    times = sorted({c.row["signal_decided_at_ms"] for c in cases})
    return {
        "snapshot": store.snapshot_sha256,
        "scope": scope,
        "observation_continuity": journal.continuity,
        "policy": policy,
        "strategy": strategy,
        "auto_promote": False,
        "direction": candidate(rows),
        "r6": labels,
        "wave_funnel": stages,
        "jobs": diagnostics(store, strategy),
        "execution": verified_walk(
            tracker_for(store), cases, strategy, policy, False, times
        ),
    }
