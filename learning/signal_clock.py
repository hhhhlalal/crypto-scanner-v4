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
# scalp-clock-v3 (R5): capital needs the 1m candle to have closed by the decision
# and to be the newest closed one at the data cutoff the scanner fetched it at.
# Closed bars are kept only when open + 1m <= cutoff - grace, so the newest one
# closes at most 60 s + grace before the cutoff; older means the frame lagged.
# The cutoff, not the registration time, is the reference: a full scan can take
# minutes between fetching the 1m frame and registering the signal.
CAPITAL_CLOCK_VERSION = "scalp-clock-v3"
ONE_MINUTE_MS = 60_000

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
                  "fine_clock_status": "TEXT", "fine_data_cutoff_ms": "INTEGER"}
_SWING_COLUMNS = {"swing_cutoff_ms": "INTEGER", "swing_close_ms": "INTEGER",
                  "swing_bar_status": "TEXT", "swing_timeframe": "TEXT"}
_ADDED_COLUMNS.update(_SWING_COLUMNS)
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


def swing_clock(ta: Any, bundle: Any, timeframe: str, decided_ms: int) -> Dict[str, Any]:
    """Explain SWING bar freshness without changing the raw 300s age label.

    TA.as_of_ms is the maximum close across frames, not necessarily the primary
    candle. Compare that candle itself to both the frozen data cutoff and the
    decision. The difference between decision and cutoff also includes clock skew.
    """
    from learning.data_quality import timeframe_to_milliseconds
    interval = timeframe_to_milliseconds(timeframe)
    cutoff = getattr(bundle, "as_of_ms", None)
    primary = (getattr(ta, "per_tf", None) or {}).get(timeframe)
    opened = getattr(primary, "event_time_ms", None)
    close = int(opened) + interval if opened is not None else None
    grace = _close_grace_ms()
    if cutoff is None:
        status = "missing_cutoff"
    elif close is None:
        status = "missing_frame"
    elif close + grace > cutoff:
        status = "not_closed_at_cutoff"
    elif cutoff > decided_ms:
        status = "cutoff_after_decision"
    elif close + interval + grace <= cutoff:
        status = "behind_at_cutoff"
    elif close + interval + grace <= decided_ms:
        status = "advanced_during_scan"
    else:
        status = "current"
    return {"swing_timeframe": timeframe, "swing_close_ms": close,
            "swing_cutoff_ms": cutoff, "swing_bar_status": status}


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


def _close_grace_ms() -> int:
    try:
        from config import DATA_QUALITY
        return max(0, int(DATA_QUALITY.candle_close_grace_ms))
    except Exception:  # noqa: BLE001 - config is optional in pure callers
        return 2_000


def data_cutoff(signal: Any) -> Optional[int]:
    """The exchange-time cutoff the scalp frames were sanitized against, if known."""
    value = getattr(signal, "data_as_of_ms", None)
    return int(value) if value is not None else None


def capital_clock(fine_1m_close_ms: Any, fine_5m_close_ms: Any, decided_ms: Any,
                  data_cutoff_ms: Any = None) -> Tuple[Optional[int], Optional[str]]:
    """(age of the 1m candle at the decision, reason capital is refused or None).

    Applies to signals that report their fine candles (scalp-clock-v2 and on); a
    signal with neither close is legacy input and gets ``(None, None)``. The 5m
    candle cannot stand in for the 1m one: the 1m RSI-2 confirms the entry and
    gives its price.

    * ``1m_candle_not_closed``: the 1m close is after the decision (or after the
      data cutoff).
    * ``stale_1m_candle``: a newer 1m candle had closed by the data cutoff
      (cutoff minus close over 60 s plus the close grace), or, whatever the
      cutoff, the decision came ``MAX_FRESH_AGE_MS`` or more after the 1m close.
      Without a recorded cutoff (rows from before scalp-clock-v3) only the second
      test applies, so an older row is not refused for scan latency it never
      measured.
    """
    if fine_1m_close_ms is None and fine_5m_close_ms is None:
        return None, None
    if fine_1m_close_ms is None:
        return None, "missing_1m_candle"
    if decided_ms is None:
        return None, "missing_decision_clock"
    close = int(fine_1m_close_ms)
    age = int(decided_ms) - close
    if age < 0 or (data_cutoff_ms is not None and close > int(data_cutoff_ms)):
        return age, "1m_candle_not_closed"
    if data_cutoff_ms is not None and int(data_cutoff_ms) - close > ONE_MINUTE_MS + _close_grace_ms():
        return age, "stale_1m_candle"
    if age >= MAX_FRESH_AGE_MS:
        return age, "stale_1m_candle"
    return age, None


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
               fine_5m_close_ms, fine_age_ms, fine_clock_status, fine_data_cutoff_ms,
               swing_cutoff_ms, swing_close_ms, swing_bar_status, swing_timeframe)
           VALUES (:intent_id, :signal_decided_at_ms, :exchange, :symbol, :side,
               :strategy_version, :policy_version, :trading_mode, :feature_available_at_ms,
               :signal_age_ms, :clock_status, :outcome, :reason, :paper_trade_id, :version,
               :strategy_type, :source, :signal_rank, :ranked_count, :fine_1m_close_ms,
               :fine_5m_close_ms, :fine_age_ms, :fine_clock_status, :fine_data_cutoff_ms,
               :swing_cutoff_ms, :swing_close_ms, :swing_bar_status, :swing_timeframe)""",
        {"paper_trade_id": None, "reason": None, "version": CLOCK_VERSION,
         "strategy_type": "SCALP", "source": "scanner", "signal_rank": None,
         "ranked_count": None, "fine_data_cutoff_ms": None,
         **dict.fromkeys(_SWING_COLUMNS), **dict.fromkeys(FINE_COLUMNS), **row},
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
        "signals": 0, "swing_bar": Counter(), "outcomes": Counter(), "clock": Counter(), "fine_clock": Counter(),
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
        if strategy == "SWING":
            bar = row["swing_bar_status"] if "swing_bar_status" in keys else None
            entry["swing_bar"][str(bar or "unknown_legacy")] += 1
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
