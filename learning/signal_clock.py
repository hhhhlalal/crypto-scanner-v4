"""Scalp signal clocks and coverage (P0.7, scalp-clock-v1).

Each scalp signal carries separate times:

* ``feature_available_at_ms``: close of the newest candle the features used
  (``ta.as_of_ms``); this is also the trigger candle in the intent id.
* ``signal_decided_at_ms``: when the scanner registered it.
* ``fill_eligible_at_ms``: the earliest a quote may fill it, the decision time,
  because nothing can fill before the system decided.
* exchange and received times stay on the quotes (``live_execution_time_ms``).

The entry window still counts from the trigger candle (``signal_time_ms``):
the setup is about that candle, so a signal that reaches the scanner late gets
less time, not a fresh window. Its age is recorded instead of hidden:
``fresh`` under 300 s, ``stale`` at 300 s or more, ``future`` when the feature
clock is after the decision, ``missing`` when there is no feature clock (the
decision time is then used, as before, and the row says so).

Every signal the scanner hands over is logged in ``paper_signal_decisions``
with its outcome (registered, duplicate, blocked_active, invalid) and reason,
so nothing is filtered silently. ``coverage`` summarises the log by trading
mode, outcome, clock status and minute within the 15-minute cycle.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from typing import Any, Dict, Optional, Tuple

CLOCK_VERSION = "scalp-clock-v1"
MAX_FRESH_AGE_MS = 300_000
CYCLE_MINUTES = 15

SCHEMA = """
CREATE TABLE IF NOT EXISTS paper_signal_decisions (
    intent_id TEXT NOT NULL,
    signal_decided_at_ms INTEGER NOT NULL,
    exchange TEXT NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT,
    strategy_version TEXT,
    policy_version TEXT,
    trading_mode TEXT,
    feature_available_at_ms INTEGER,
    signal_age_ms INTEGER,
    clock_status TEXT NOT NULL,
    outcome TEXT NOT NULL,
    reason TEXT,
    paper_trade_id TEXT,
    version TEXT NOT NULL,
    PRIMARY KEY (intent_id, signal_decided_at_ms)
);
CREATE INDEX IF NOT EXISTS idx_paper_signal_decisions_time
    ON paper_signal_decisions(signal_decided_at_ms);
"""


def ensure_schema(conn: Any) -> None:
    conn.executescript(SCHEMA)


def classify(feature_available_ms: Optional[int], decided_ms: int) -> Tuple[str, Optional[int]]:
    if feature_available_ms is None:
        return "missing", None
    age = int(decided_ms) - int(feature_available_ms)
    if age < 0:
        return "future", age
    return ("fresh" if age < MAX_FRESH_AGE_MS else "stale"), age


def intent_id(exchange: str, symbol: str, side: str, trigger_ms: int,
              strategy_version: str, policy_version: str) -> str:
    """One id per strategy, policy, symbol, side and trigger candle.

    Replaying the same intent gives the same id, so it is never registered
    twice; a different strategy or policy on the same candle is a new intent.
    """
    tag = hashlib.sha256(f"{strategy_version}|{policy_version}".encode()).hexdigest()[:8]
    return f"scalp_{exchange}_{symbol.replace('/', '_')}_{int(trigger_ms)}_{side}_{tag}"


def log_decision(conn: Any, **row: Any) -> None:
    conn.execute(
        """INSERT OR IGNORE INTO paper_signal_decisions(
               intent_id, signal_decided_at_ms, exchange, symbol, side, strategy_version,
               policy_version, trading_mode, feature_available_at_ms, signal_age_ms,
               clock_status, outcome, reason, paper_trade_id, version)
           VALUES (:intent_id, :signal_decided_at_ms, :exchange, :symbol, :side,
               :strategy_version, :policy_version, :trading_mode, :feature_available_at_ms,
               :signal_age_ms, :clock_status, :outcome, :reason, :paper_trade_id, :version)""",
        {"paper_trade_id": None, "reason": None, "version": CLOCK_VERSION, **row},
    )


def coverage(conn: Any, start_ms: Optional[int] = None, end_ms: Optional[int] = None) -> Dict[str, Any]:
    sql = "SELECT * FROM paper_signal_decisions WHERE 1=1"
    args: list = []
    if start_ms is not None:
        sql += " AND signal_decided_at_ms>=?"
        args.append(int(start_ms))
    if end_ms is not None:
        sql += " AND signal_decided_at_ms<?"
        args.append(int(end_ms))
    modes: Dict[str, Dict[str, Any]] = defaultdict(lambda: {
        "signals": 0, "outcomes": Counter(), "clock": Counter(), "registered_by_cycle_minute": Counter(),
        "signals_by_cycle_minute": Counter()})
    for row in conn.execute(sql, args):
        entry = modes[str(row["trading_mode"] or "UNKNOWN")]
        minute = (int(row["signal_decided_at_ms"]) // 60_000) % CYCLE_MINUTES
        entry["signals"] += 1
        entry["outcomes"][row["outcome"]] += 1
        entry["clock"][row["clock_status"]] += 1
        entry["signals_by_cycle_minute"][minute] += 1
        if row["outcome"] == "registered":
            entry["registered_by_cycle_minute"][minute] += 1
    return {"version": CLOCK_VERSION, "modes": {
        mode: {**{k: v for k, v in data.items() if not isinstance(v, Counter)},
               **{k: dict(sorted(v.items())) for k, v in data.items() if isinstance(v, Counter)}}
        for mode, data in sorted(modes.items())}}
