"""Per-contract funding schedule over time (funding-schedule-v1).

P0.4 asked for one place that knows, for each contract and period, when
funding is due: listing, delisting, interval changes, and a separate state when
sources disagree. Three append-only tables hold what the sources said:

``contract_lifecycle``
    listing and delisting time per contract and source (exchange metadata:
    Binance ``onboardDate`` and ``deliveryDate``). A perpetual that is not being
    delisted carries a far-future delivery date, stored as no delisting.
``funding_interval_observations``
    the funding interval in force for each settlement, per source. On
    data.binance.vision the row at time *t* with interval *h* says the period
    that ended at *t* lasted *h* hours, so the previous settlement was at
    ``t - h``.
``funding_conflicts``
    settlements whose sources disagree: a rate restated with another value, two
    interval values for one settlement, or a settlement outside the listed life.

``schedule_for`` reads them for a window and ``funding_coverage`` in
``learning._store_datasets`` uses the result: a conflict makes the window
``conflicting`` (sum unknown), a window outside the listed life is a confirmed
zero, and observed intervals replace the assumed 8 hours when every nearby
settlement has one.
"""

from __future__ import annotations

import json
import math
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence

# v2 (R2a): table funding_mark_supplements and the conflict kind mark_disagrees,
# which research does not count (it reads rates) and paper cash does.
FUNDING_SCHEDULE_VERSION = "funding-schedule-v2"
# Binance perpetuals that are not being delisted carry deliveryDate 4133404800000
# (year 2100). Anything past this bound is "no delisting announced".
_NO_DELIVERY_MS = 4_000_000_000_000
_RATE_TOLERANCE = 1e-12
# Archive rows are snapped to the minute; exchange rows are exact.
SAME_SETTLEMENT_MS = 120_000
# R2a: two marks for one settlement agree within 0.05% (as delisting settlement prices do).
MARK_TOLERANCE = 5e-4

SCHEMA = """
CREATE TABLE IF NOT EXISTS contract_lifecycle (
    exchange TEXT NOT NULL,
    symbol TEXT NOT NULL,
    source TEXT NOT NULL,
    listed_at_ms INTEGER,
    delisted_at_ms INTEGER,
    contract_status TEXT,
    first_observed_at_ms INTEGER NOT NULL,
    observed_at_ms INTEGER NOT NULL,
    PRIMARY KEY (exchange, symbol, source)
);
CREATE TABLE IF NOT EXISTS funding_interval_observations (
    exchange TEXT NOT NULL,
    symbol TEXT NOT NULL,
    funding_time_ms INTEGER NOT NULL,
    source TEXT NOT NULL,
    interval_hours REAL NOT NULL,
    recorded_at_ms INTEGER NOT NULL,
    PRIMARY KEY (exchange, symbol, funding_time_ms, source)
);
CREATE TABLE IF NOT EXISTS funding_mark_supplements (
    exchange TEXT NOT NULL,
    symbol TEXT NOT NULL,
    funding_time_ms INTEGER NOT NULL,
    source TEXT NOT NULL,
    mark_price REAL NOT NULL,
    known_at_ms INTEGER NOT NULL,
    PRIMARY KEY (exchange, symbol, funding_time_ms, source)
);
CREATE TABLE IF NOT EXISTS funding_conflicts (
    exchange TEXT NOT NULL,
    symbol TEXT NOT NULL,
    funding_time_ms INTEGER NOT NULL,
    kind TEXT NOT NULL,
    detail_json TEXT NOT NULL,
    recorded_at_ms INTEGER NOT NULL,
    PRIMARY KEY (exchange, symbol, funding_time_ms, kind)
);
"""


def _now_ms() -> int:
    return int(time.time() * 1000)


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def canonical(symbol: str) -> str:
    """Same key as ``funding_rates``: BTC/USDT and BTC/USDT:USDT share funding."""
    return str(symbol).split(":", 1)[0].upper()


def ensure_schema(conn: Any) -> None:
    conn.executescript(SCHEMA)


def _conflict(conn: Any, exchange: str, symbol: str, funding_time_ms: int, kind: str,
              detail: Dict[str, Any], now: int) -> None:
    conn.execute(
        """INSERT OR IGNORE INTO funding_conflicts VALUES (?,?,?,?,?,?)""",
        (exchange, symbol, int(funding_time_ms), kind,
         json.dumps({**detail, "version": FUNDING_SCHEDULE_VERSION}, sort_keys=True), now))


def lifecycle_from_market(market: Any) -> Dict[str, Any]:
    """Listing and delisting time from ccxt market metadata (Binance fields)."""
    info = (market or {}).get("info") or {}
    listed = _number(info.get("onboardDate"))
    delivery = _number(info.get("deliveryDate"))
    return {
        "listed_at_ms": int(listed) if listed and listed > 0 else None,
        "delisted_at_ms": int(delivery) if delivery and 0 < delivery < _NO_DELIVERY_MS else None,
        "contract_status": str(info.get("status") or info.get("contractStatus") or "") or None,
    }


def record_lifecycle(conn: Any, exchange: str, symbol: str, *, listed_at_ms: Any,
                     delisted_at_ms: Any, contract_status: Any = None,
                     source: str = "exchange_metadata", now_ms: Optional[int] = None) -> bool:
    """Store what one source says about a contract's listed life.

    The listing time is kept from the first observation. A delisting time can
    appear later (when it is announced) and is updated; ``observed_at_ms`` says
    when the source last said so. Returns True when something was stored.
    """
    listed, delisted = _number(listed_at_ms), _number(delisted_at_ms)
    if listed is None and delisted is None:
        return False
    ensure_schema(conn)
    now = int(now_ms if now_ms is not None else _now_ms())
    conn.execute(
        """INSERT INTO contract_lifecycle VALUES (?,?,?,?,?,?,?,?)
           ON CONFLICT(exchange, symbol, source) DO UPDATE SET
               listed_at_ms=COALESCE(contract_lifecycle.listed_at_ms, excluded.listed_at_ms),
               delisted_at_ms=COALESCE(excluded.delisted_at_ms, contract_lifecycle.delisted_at_ms),
               contract_status=COALESCE(excluded.contract_status, contract_lifecycle.contract_status),
               observed_at_ms=excluded.observed_at_ms""",
        (exchange, canonical(symbol), source, int(listed) if listed is not None else None,
         int(delisted) if delisted is not None else None,
         str(contract_status) if contract_status else None, now, now))
    return True


def record_settlements(conn: Any, exchange: str, symbol: str, rows: Iterable[Dict[str, Any]],
                       *, source: str = "unknown", now_ms: Optional[int] = None) -> int:
    """Check incoming settlements against stored ones before they are inserted.

    Call inside the same transaction, before ``INSERT OR IGNORE`` into
    ``funding_rates``: a rate that differs from the stored one at the same time
    is recorded as a conflict (the insert would otherwise drop it silently).
    Rows with ``funding_interval_hours`` also store the interval. Returns the
    number of conflicts found.
    """
    ensure_schema(conn)
    now = int(now_ms if now_ms is not None else _now_ms())
    key = canonical(symbol)
    found = 0
    batch = {}
    for row in rows:
        at = _number(row.get("funding_time_ms", row.get("timestamp")))
        rate = _number(row.get("funding_rate", row.get("fundingRate")))
        if at is None:
            continue
        at = int(at)
        if rate is not None:
            stored = conn.execute(
                "SELECT funding_rate, mark_price FROM funding_rates WHERE exchange=? AND symbol=? "
                "AND funding_time_ms=?", (exchange, key, at)).fetchone()
            # INSERT OR IGNORE has not run yet for other rows in this batch.
            if stored is None:
                stored = batch.get(at)
                if stored is None:
                    batch[at] = (rate, _number(row.get("mark_price", row.get("markPrice"))))
            if stored is not None and abs(float(stored[0]) - rate) > _RATE_TOLERANCE:
                _conflict(conn, exchange, key, at, "rate_disagrees",
                          {"stored_rate": float(stored[0]), "incoming_rate": rate, "source": source}, now)
                found += 1
            elif stored is not None:
                found += _record_mark(conn, exchange, key, at, stored[1],
                                      _number(row.get("mark_price", row.get("markPrice"))), source, now)
        hours = _number(row.get("funding_interval_hours"))
        if hours is None or hours <= 0:
            continue
        others = conn.execute(
            """SELECT source, interval_hours FROM funding_interval_observations
               WHERE exchange=? AND symbol=? AND funding_time_ms=?""",
            (exchange, key, at)).fetchall()
        for other in others:
            if abs(float(other[1]) - hours) > 1e-9:
                _conflict(conn, exchange, key, at, "interval_disagrees",
                          {"stored_hours": float(other[1]), "stored_source": str(other[0]),
                           "incoming_hours": hours, "source": source}, now)
                found += 1
                break
        conn.execute(
            "INSERT OR IGNORE INTO funding_interval_observations VALUES (?,?,?,?,?,?)",
            (exchange, key, at, source, hours, now))
    return found


def _marks_agree(a: float, b: float) -> bool:
    return abs(float(a) - float(b)) <= MARK_TOLERANCE * max(abs(float(a)), abs(float(b)))


def _record_mark(conn: Any, exchange: str, key: str, at: int, stored_mark: Any, mark: Optional[float],
                 source: str, now: int) -> int:
    """R2a: keep a mark price that arrives after its settlement was stored without one.

    ``funding_rates`` ignores a repeated settlement, so an archive that first gave only
    the rate never got its mark. The mark is kept here with its source and when it was
    known; the stored row is not changed. Marks that disagree (more than
    ``MARK_TOLERANCE`` apart) are a ``mark_disagrees`` conflict and none of them is used.
    """
    if mark is None or mark <= 0:
        return 0
    if stored_mark is not None:
        if _marks_agree(stored_mark, mark):
            return 0
        _conflict(conn, exchange, key, at, "mark_disagrees",
                  {"stored_mark": float(stored_mark), "incoming_mark": mark, "source": source}, now)
        return 1
    found = 0
    for other_source, other in conn.execute(
            """SELECT source, mark_price FROM funding_mark_supplements
               WHERE exchange=? AND symbol=? AND funding_time_ms=?""", (exchange, key, at)).fetchall():
        if not _marks_agree(other, mark):
            _conflict(conn, exchange, key, at, "mark_disagrees",
                      {"stored_mark": float(other), "stored_source": str(other_source),
                       "incoming_mark": mark, "source": source}, now)
            found = 1
    conn.execute("INSERT OR IGNORE INTO funding_mark_supplements VALUES (?,?,?,?,?,?)",
                 (exchange, key, at, source, float(mark), now))
    return found


def supplemented_marks(conn: Any, exchange: str, symbol: str, moments: Sequence[int], *,
                       known_by_ms: Optional[int] = None) -> Dict[int, float]:
    """Mark prices kept for settlements stored without one, where every source agrees."""
    if not moments or not _has_table(conn, "funding_mark_supplements"):
        return {}
    key = canonical(symbol)
    out: Dict[int, float] = {}
    for at in moments:
        values = [float(r[0]) for r in conn.execute(
            """SELECT mark_price FROM funding_mark_supplements
               WHERE exchange=? AND symbol=? AND funding_time_ms=? AND known_at_ms<=? ORDER BY source""",
            (exchange, key, int(at), int(known_by_ms) if known_by_ms is not None else 2**62)).fetchall()]
        if values and all(_marks_agree(values[0], v) for v in values):
            out[int(at)] = values[0]
    return out


def _has_table(conn: Any, name: str) -> bool:
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchall())


def schedule_for(conn: Any, exchange: str, symbols: Sequence[str], lower_ms: int,
                 upper_ms: int, *, known_by_ms: Optional[int] = None) -> Dict[str, Any]:
    """What the stored sources say about funding of one contract around a window.

    ``symbols`` are the stored aliases of one canonical contract. Returns
    ``listed_at_ms`` / ``delisted_at_ms`` (None when unknown), ``lifecycle_conflict``
    when sources disagree on them, ``intervals`` {settlement ms: hours} where one
    value is known, and ``conflict_ms`` with every settlement in the range whose
    data is in conflict (including a stored settlement outside the listed life).
    """
    result: Dict[str, Any] = {"version": FUNDING_SCHEDULE_VERSION, "listed_at_ms": None,
                              "delisted_at_ms": None, "lifecycle_conflict": False,
                              "intervals": {}, "conflict_ms": [], "mark_conflict_ms": []}
    names = sorted({canonical(s) for s in symbols} | {str(s) for s in symbols})
    if not names or not _has_table(conn, "contract_lifecycle"):
        return result
    marks = ",".join("?" for _ in names)
    life = conn.execute(
        f"""SELECT listed_at_ms, delisted_at_ms FROM contract_lifecycle
            WHERE exchange=? AND symbol IN ({marks})""", (exchange, *names)).fetchall()
    listed = {int(r[0]) for r in life if r[0] is not None}
    delisted = {int(r[1]) for r in life if r[1] is not None}
    # Sources that disagree on the listed life by more than a day leave it unknown.
    if listed and max(listed) - min(listed) > 86_400_000:
        result["lifecycle_conflict"] = True
    elif listed:
        result["listed_at_ms"] = min(listed)
    if delisted and max(delisted) - min(delisted) > 86_400_000:
        result["lifecycle_conflict"] = True
    elif delisted:
        result["delisted_at_ms"] = max(delisted)
    cutoff = int(known_by_ms) if known_by_ms is not None else 2**63 - 1
    observed: Dict[int, set] = {}
    for row in conn.execute(
            f"""SELECT funding_time_ms, interval_hours FROM funding_interval_observations
                WHERE exchange=? AND symbol IN ({marks}) AND funding_time_ms>=? AND funding_time_ms<=?
                  AND recorded_at_ms<=?""",
            (exchange, *names, int(lower_ms), int(upper_ms), cutoff)).fetchall():
        observed.setdefault(int(row[0]), set()).add(float(row[1]))
    result["intervals"] = {t: next(iter(h)) for t, h in observed.items() if len(h) == 1}
    conflicts = set()
    mark_conflicts = set()
    for row in conn.execute(
            f"""SELECT funding_time_ms, kind FROM funding_conflicts
                WHERE exchange=? AND symbol IN ({marks}) AND funding_time_ms>=? AND funding_time_ms<=?
                  AND recorded_at_ms<=?""",
            (exchange, *names, int(lower_ms), int(upper_ms), cutoff)).fetchall():
        # A mark dispute leaves the rate (what research reads) intact; only cash needs the mark.
        (mark_conflicts if row[1] == "mark_disagrees" else conflicts).add(int(row[0]))
    result["mark_conflict_ms"] = sorted(mark_conflicts)
    conflicts |= {t for t, h in observed.items() if len(h) > 1}
    lo, hi = result["listed_at_ms"], result["delisted_at_ms"]
    if lo is not None or hi is not None:
        for row in conn.execute(
                f"""SELECT funding_time_ms FROM funding_rates
                    WHERE exchange=? AND symbol IN ({marks}) AND funding_time_ms>=? AND funding_time_ms<=?""",
                (exchange, *names, int(lower_ms), int(upper_ms))).fetchall():
            at = int(row[0])
            if (lo is not None and at <= lo) or (hi is not None and at > hi + SAME_SETTLEMENT_MS):
                conflicts.add(at)
    result["conflict_ms"] = sorted(conflicts)
    return result


def summary(conn: Any, exchange: Optional[str] = None) -> Dict[str, Any]:
    """Counts for reports: contracts with a known listed life and conflicts by kind."""
    if not _has_table(conn, "contract_lifecycle"):
        return {"version": FUNDING_SCHEDULE_VERSION, "contracts": 0, "delisted": 0,
                "interval_observations": 0, "conflicts": {}}
    where, params = ("WHERE exchange=?", (exchange,)) if exchange else ("", ())
    contracts = conn.execute(f"SELECT COUNT(DISTINCT symbol) FROM contract_lifecycle {where}", params).fetchone()[0]
    delisted = conn.execute(
        f"SELECT COUNT(DISTINCT symbol) FROM contract_lifecycle {where} "
        f"{'AND' if where else 'WHERE'} delisted_at_ms IS NOT NULL", params).fetchone()[0]
    observations = conn.execute(f"SELECT COUNT(*) FROM funding_interval_observations {where}", params).fetchone()[0]
    kinds = {str(r[0]): int(r[1]) for r in conn.execute(
        f"SELECT kind, COUNT(*) FROM funding_conflicts {where} GROUP BY kind", params).fetchall()}
    return {"version": FUNDING_SCHEDULE_VERSION, "contracts": int(contracts), "delisted": int(delisted),
            "interval_observations": int(observations), "conflicts": kinds}


def window_conflicts(conflict_ms: Sequence[int], start_ms: int, end_ms: int, tolerance_ms: int) -> List[int]:
    return [t for t in conflict_ms if int(start_ms) - tolerance_ms < int(t) <= int(end_ms) + tolerance_ms]
