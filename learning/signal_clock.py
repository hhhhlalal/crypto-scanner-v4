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
# scalp-clock-v2: also records the newest 1m/5m candle the scalp screens used.
FINE_CLOCK_VERSION = "scalp-clock-v2"
FINE_TIMEFRAMES = ("1m", "5m")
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


# decision-funnel-v1 (P0.7): which strategy and entry point made each decision,
# and the rank a scalp signal had before the top-N cut.
FUNNEL_VERSION = "decision-funnel-v1"
_ADDED_COLUMNS = {"strategy_type": "TEXT", "source": "TEXT", "signal_rank": "INTEGER",
                  "ranked_count": "INTEGER", "fine_1m_close_ms": "INTEGER",
                  "fine_5m_close_ms": "INTEGER", "fine_age_ms": "INTEGER",
                  "fine_clock_status": "TEXT"}
FINE_COLUMNS = ("fine_1m_close_ms", "fine_5m_close_ms", "fine_age_ms", "fine_clock_status")


def ensure_schema(conn: Any) -> None:
    conn.executescript(SCHEMA)
    have = {row[1] for row in conn.execute("PRAGMA table_info(paper_signal_decisions)")}
    for column, kind in _ADDED_COLUMNS.items():
        if column not in have:
            conn.execute(f"ALTER TABLE paper_signal_decisions ADD COLUMN {column} {kind}")


def classify(feature_available_ms: Optional[int], decided_ms: int) -> Tuple[str, Optional[int]]:
    if feature_available_ms is None:
        return "missing", None
    age = int(decided_ms) - int(feature_available_ms)
    if age < 0:
        return "future", age
    return ("fresh" if age < MAX_FRESH_AGE_MS else "stale"), age


def fine_clock(signal: Any, decided_ms: int) -> Dict[str, Any]:
    """Newest 1m and 5m candle the scalp screens used, and the decision's age from it.

    ``fine_age_ms`` counts from the newer of the two closes. Its status uses the
    same cut-offs as the feature clock: ``future`` would mean a candle that had
    not closed at the decision, ``missing`` that the signal carried no 1m or 5m
    frame (signals from before scalp-clock-v2, or other strategies).
    """
    closes = getattr(signal, "candle_close_ms", None) or {}
    out: Dict[str, Any] = {}
    for tf in FINE_TIMEFRAMES:
        value = closes.get(tf) if isinstance(closes, dict) else None
        out[f"fine_{tf}_close_ms"] = int(value) if value is not None else None
    used = [v for v in (out["fine_1m_close_ms"], out["fine_5m_close_ms"]) if v is not None]
    status, age = classify(max(used) if used else None, decided_ms)
    out["fine_age_ms"], out["fine_clock_status"] = age, status
    return out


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
               clock_status, outcome, reason, paper_trade_id, version,
               strategy_type, source, signal_rank, ranked_count, fine_1m_close_ms,
               fine_5m_close_ms, fine_age_ms, fine_clock_status)
           VALUES (:intent_id, :signal_decided_at_ms, :exchange, :symbol, :side,
               :strategy_version, :policy_version, :trading_mode, :feature_available_at_ms,
               :signal_age_ms, :clock_status, :outcome, :reason, :paper_trade_id, :version,
               :strategy_type, :source, :signal_rank, :ranked_count, :fine_1m_close_ms,
               :fine_5m_close_ms, :fine_age_ms, :fine_clock_status)""",
        {"paper_trade_id": None, "reason": None, "version": CLOCK_VERSION,
         "strategy_type": "SCALP", "source": "scanner", "signal_rank": None,
         "ranked_count": None, **{column: None for column in FINE_COLUMNS}, **row},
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
        "signals": 0, "outcomes": Counter(), "clock": Counter(), "fine_clock": Counter(),
        "registered_by_cycle_minute": Counter(),
        "signals_by_cycle_minute": Counter()})
    funnel: Dict[str, Dict[str, Dict[str, Counter]]] = defaultdict(
        lambda: defaultdict(lambda: defaultdict(Counter)))
    for row in conn.execute(sql, args):
        keys = row.keys()
        mode = str(row["trading_mode"] or "UNKNOWN")
        strategy = str((row["strategy_type"] if "strategy_type" in keys else None) or "SCALP")
        source = str((row["source"] if "source" in keys else None) or "scanner")
        funnel[mode][strategy][source][row["outcome"]] += 1
        entry = modes[mode]
        minute = (int(row["signal_decided_at_ms"]) // 60_000) % CYCLE_MINUTES
        entry["signals"] += 1
        entry["outcomes"][row["outcome"]] += 1
        entry["clock"][row["clock_status"]] += 1
        if strategy == "SCALP":
            fine = row["fine_clock_status"] if "fine_clock_status" in keys else None
            entry["fine_clock"][str(fine or "missing")] += 1
        entry["signals_by_cycle_minute"][minute] += 1
        if row["outcome"] == "registered":
            entry["registered_by_cycle_minute"][minute] += 1
    return {"version": CLOCK_VERSION, "funnel_version": FUNNEL_VERSION,
            "fine_clock_version": FINE_CLOCK_VERSION,
            "funnel": {mode: {strategy: {source: dict(sorted(c.items()))
                                         for source, c in sorted(sources.items())}
                              for strategy, sources in sorted(strategies.items())}
                       for mode, strategies in sorted(funnel.items())},
            "modes": {
        mode: {**{k: v for k, v in data.items() if not isinstance(v, Counter)},
               **{k: dict(sorted(v.items())) for k, v in data.items() if isinstance(v, Counter)}}
        for mode, data in sorted(modes.items())}}
