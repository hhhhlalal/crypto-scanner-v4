"""Market data persistence and retrieval: bars, funding rates, and liquidity depth."""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional
import pandas as pd

from learning.storage.data_quality import timestamp_to_milliseconds
from learning.storage.helpers import (
    _now_ms,
    _canonical_contract_symbol,
    _finite,
)


def append_bars(
    store: Any,
    exchange: str,
    symbol: str,
    timeframe: str,
    df: pd.DataFrame,
    *,
    tail: Optional[int] = None,
) -> int:
    if df is None or df.empty:
        return 0
    selected = df.tail(tail) if tail else df
    ingested_at = _now_ms()
    rows = [
        (
            exchange,
            symbol,
            timeframe,
            timestamp_to_milliseconds(index),
            float(row.open),
            float(row.high),
            float(row.low),
            float(row.close),
            float(row.volume),
            ingested_at,
        )
        for index, row in selected.iterrows()
    ]
    with store._connect() as conn:
        before = conn.total_changes
        conn.executemany(
            """
            INSERT OR IGNORE INTO bars(
                exchange, symbol, timeframe, event_time_ms,
                open, high, low, close, volume, ingested_at_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        return conn.total_changes - before


def append_mark_price_bars(
    store: Any, exchange: str, symbol: str, timeframe: str, df: pd.DataFrame
) -> int:
    """Lưu nến giá mark đã đóng; bỏ qua nến trùng."""
    if df is None or df.empty:
        return 0
    ingested_at = _now_ms()
    rows = []
    for index, row in df.iterrows():
        values = [_finite(getattr(row, key)) for key in ("open", "high", "low", "close")]
        if any(value is None or value <= 0 for value in values):
            continue
        rows.append((exchange, symbol, timeframe, timestamp_to_milliseconds(index),
                     *values, ingested_at))
    with store._connect() as conn:
        before = conn.total_changes
        conn.executemany(
            """
            INSERT OR IGNORE INTO mark_price_bars(
                exchange, symbol, timeframe, event_time_ms,
                open, high, low, close, ingested_at_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        return conn.total_changes - before


def load_mark_price_bars(
    store: Any, exchange: str, symbol: str, timeframe: str, start_ms: int, end_ms: int
) -> List[Dict[str, Any]]:
    with store._connect() as conn:
        rows = conn.execute(
            """
            SELECT event_time_ms, open, high, low, close FROM mark_price_bars
            WHERE exchange=? AND symbol=? AND timeframe=?
              AND event_time_ms>=? AND event_time_ms<=?
            ORDER BY event_time_ms LIMIT 2048
            """,
            (exchange, symbol, timeframe, int(start_ms), int(end_ms)),
        ).fetchall()
    return [dict(row) for row in rows]


def record_universe(store: Any, exchange: str, universe: Dict[str, Any], tail: int = 3) -> int:
    inserted = 0
    for symbol, bundle in universe.items():
        for timeframe, frame in getattr(bundle, "ohlcv", {}).items():
            inserted += store.append_bars(exchange, symbol, timeframe, frame, tail=tail)
        store.append_funding_rates(
            exchange, symbol, getattr(bundle, "funding_history", None) or [],
            source="exchange_api",
        )
        life = getattr(bundle, "contract_lifecycle", None)
        if isinstance(life, dict) and life:
            from learning.sources import funding_schedule

            with store._connect() as conn:
                funding_schedule.record_lifecycle(conn, exchange, symbol, **life)
    return inserted


def append_funding_rates(
    store: Any, exchange: str, symbol: str, rows: Iterable[Dict[str, Any]],
    *, source: str = "unknown", replay_received_ms: Optional[int] = None,
) -> int:
    """Lưu settlement funding thật; INSERT OR IGNORE chống trùng.

    funding-schedule-v1: trước khi chèn, một rate khác với rate đã lưu ở cùng
    thời điểm được ghi vào ``funding_conflicts`` thay vì bị bỏ qua âm thầm, và
    chu kỳ funding của từng kỳ (nếu nguồn có) được lưu theo ``source``.
    """
    from learning.sources import funding_schedule

    rows = list(rows)
    # A historical capture can be replayed years later. Never infer the
    # receipt from a payload in normal ingestion. Validate before any write.
    if replay_received_ms is None:
        ingested_at = _now_ms()
    else:
        if type(replay_received_ms) is not int or not 0 <= replay_received_ms < 2**63:
            raise ValueError("replay_received_ms must be a non-negative SQLite integer")
        ingested_at = replay_received_ms
    values = []
    for row in rows:
        timestamp = row.get("funding_time_ms", row.get("timestamp"))
        rate = row.get("funding_rate", row.get("fundingRate"))
        if replay_received_ms is not None:
            if type(timestamp) is not int or not 0 <= timestamp <= ingested_at:
                raise ValueError("Funding time must be an integer at or before replay receipt")
        timestamp_value = _finite(timestamp)
        rate_value = _finite(rate)
        if timestamp_value is None or rate_value is None:
            continue
        values.append(
            (
                exchange,
                _canonical_contract_symbol(symbol),
                timestamp if replay_received_ms is not None else int(timestamp_value),
                float(rate_value),
                _finite(row.get("mark_price", row.get("markPrice"))),
                ingested_at,
            )
        )
    if not values:
        return 0
    with store._connect() as conn:
        funding_schedule.record_settlements(conn, exchange, symbol, rows, source=source,
                                            now_ms=ingested_at)
        before = conn.total_changes
        conn.executemany(
            """
            INSERT OR IGNORE INTO funding_rates(
                exchange, symbol, funding_time_ms, funding_rate,
                mark_price, ingested_at_ms
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            values,
        )
        return conn.total_changes - before



DERIVATIVES_METRIC_COLUMNS = (
    "open_interest",
    "open_interest_value",
    "top_trader_account_ratio",
    "top_trader_position_ratio",
    "global_account_ratio",
    "taker_buy_sell_ratio",
)


def append_derivatives_metrics(
    store: Any, exchange: str, symbol: str, rows: Iterable[Dict[str, Any]]
) -> int:
    """Store public 5-minute OI / long-short snapshots; INSERT OR IGNORE skips repeats."""
    ingested_at = _now_ms()
    values = []
    for row in rows:
        timestamp = _finite(row.get("event_time_ms"))
        if timestamp is None:
            continue
        metrics = [_finite(row.get(name)) for name in DERIVATIVES_METRIC_COLUMNS]
        if all(value is None for value in metrics):
            continue
        values.append((exchange, _canonical_contract_symbol(symbol), int(timestamp), *metrics, ingested_at))
    if not values:
        return 0
    columns = ", ".join(DERIVATIVES_METRIC_COLUMNS)
    marks = ", ".join("?" for _ in range(len(DERIVATIVES_METRIC_COLUMNS) + 4))
    with store._connect() as conn:
        before = conn.total_changes
        conn.executemany(
            f"INSERT OR IGNORE INTO derivatives_metrics(exchange, symbol, event_time_ms, {columns}, "
            f"ingested_at_ms) VALUES ({marks})",
            values,
        )
        return conn.total_changes - before


def load_derivatives_metrics(
    store: Any,
    exchange: str,
    symbol: str,
    start_ms: Optional[int] = None,
    end_ms: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Snapshots for one contract in time order, optionally within [start, end]."""
    clauses = ["exchange=?", "symbol=?"]
    params: List[Any] = [exchange, _canonical_contract_symbol(symbol)]
    if start_ms is not None:
        clauses.append("event_time_ms>=?")
        params.append(int(start_ms))
    if end_ms is not None:
        clauses.append("event_time_ms<=?")
        params.append(int(end_ms))
    columns = ", ".join(DERIVATIVES_METRIC_COLUMNS)
    with store._connect() as conn:
        rows = conn.execute(
            f"SELECT event_time_ms, {columns} FROM derivatives_metrics WHERE {' AND '.join(clauses)} "
            "ORDER BY event_time_ms",
            params,
        ).fetchall()
    return [dict(row) for row in rows]

def record_liquidity_snapshot(
    store: Any,
    exchange: str,
    liquidity: Any,
    *,
    min_observations: int = 3,
    tolerance_bps: float = 35.0,
    max_age_seconds: int = 600,
) -> Dict[str, Any]:
    """Lưu depth snapshot và xác nhận wall tồn tại qua nhiều lần quét."""
    observed_ms = int(getattr(liquidity, "observed_at_ms"))
    symbol = str(getattr(liquidity, "symbol")).upper()
    bid_clusters = list(getattr(liquidity, "bid_clusters", []) or [])
    ask_clusters = list(getattr(liquidity, "ask_clusters", []) or [])
    bid_wall = max(bid_clusters, key=lambda item: item.notional) if bid_clusters else None
    ask_wall = max(ask_clusters, key=lambda item: item.notional) if ask_clusters else None
    with store._connect() as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO liquidity_snapshots(
                exchange, symbol, observed_at_ms, mid_price, best_bid,
                best_ask, spread_bps, bid_notional, ask_notional, imbalance,
                bid_wall_price, bid_wall_notional,
                ask_wall_price, ask_wall_notional, ingested_at_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(exchange), symbol, observed_ms,
                float(liquidity.mid_price), float(liquidity.best_bid),
                float(liquidity.best_ask), float(liquidity.spread_bps),
                float(liquidity.bid_notional), float(liquidity.ask_notional),
                float(liquidity.imbalance),
                _finite(getattr(bid_wall, "price", None)),
                _finite(getattr(bid_wall, "notional", None)),
                _finite(getattr(ask_wall, "price", None)),
                _finite(getattr(ask_wall, "notional", None)),
                _now_ms(),
            ),
        )
        cutoff = observed_ms - max(1, int(max_age_seconds)) * 1000
        rows = conn.execute(
            """
            SELECT * FROM liquidity_snapshots
            WHERE exchange=? AND symbol=? AND observed_at_ms>=?
              AND observed_at_ms<=?
            ORDER BY observed_at_ms DESC LIMIT ?
            """,
            (
                str(exchange), symbol, cutoff, observed_ms,
                max(int(min_observations) * 4, int(min_observations)),
            ),
        ).fetchall()

    def side_result(side: str, current_wall: Any) -> Dict[str, Any]:
        price_field = f"{side}_wall_price"
        current = _finite(getattr(current_wall, "price", None))
        matches = []
        if current is not None:
            for row in rows:
                historical = _finite(row[price_field])
                if historical is None:
                    continue
                distance_bps = abs(historical / current - 1.0) * 10_000.0
                if distance_bps <= float(tolerance_bps):
                    matches.append(
                        {
                            "observed_at_ms": int(row["observed_at_ms"]),
                            "price": historical,
                            "distance_bps": round(distance_bps, 4),
                        }
                    )
        return {
            "confirmed": len(matches) >= max(1, int(min_observations)),
            "matching_observations": len(matches),
            "required_observations": max(1, int(min_observations)),
            "current_wall_price": current,
            "matches": matches,
        }

    return {
        "source": "visible_depth_wall",
        "observed_at_ms": observed_ms,
        "window_snapshots": len(rows),
        "max_age_seconds": int(max_age_seconds),
        "tolerance_bps": float(tolerance_bps),
        "bid": side_result("bid", bid_wall),
        "ask": side_result("ask", ask_wall),
    }


def list_funding_series(store: Any, exchange: Optional[str] = None) -> List[Dict[str, Any]]:
    where, params = ("WHERE exchange=?", [exchange]) if exchange else ("", [])
    with store._connect() as conn:
        rows = conn.execute(
            f"""SELECT exchange, symbol, COUNT(*) AS funding_rows,
                       MIN(funding_time_ms) AS first_ms,
                       MAX(funding_time_ms) AS last_ms
                FROM funding_rates {where}
                GROUP BY exchange, symbol ORDER BY symbol""",
            params,
        ).fetchall()
    return [dict(row) for row in rows]


def load_bars(
    store: Any,
    exchange: str,
    symbol: str,
    timeframe: str,
    *,
    start_ms: Optional[int] = None,
    end_ms: Optional[int] = None,
) -> pd.DataFrame:
    clauses = ["exchange=?", "symbol=?", "timeframe=?"]
    params: List[Any] = [exchange, symbol, timeframe]
    if start_ms is not None:
        clauses.append("event_time_ms>=?")
        params.append(int(start_ms))
    if end_ms is not None:
        clauses.append("event_time_ms<=?")
        params.append(int(end_ms))
    query = (
        "SELECT event_time_ms, open, high, low, close, volume FROM bars WHERE "
        + " AND ".join(clauses)
        + " ORDER BY event_time_ms"
    )
    with store._connect() as conn:
        rows = conn.execute(query, params).fetchall()
    if not rows:
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
    frame = pd.DataFrame.from_records([dict(row) for row in rows])
    frame.index = pd.to_datetime(frame.pop("event_time_ms"), unit="ms", utc=True)
    return frame


def load_bar_ranges(
    store: Any,
    ranges: Dict[tuple, tuple],
) -> Dict[tuple, List[Dict[str, Any]]]:
    """Đọc nhiều series/range qua một SQLite connection."""
    output: Dict[tuple, List[Dict[str, Any]]] = {}
    if not ranges:
        return output
    with store._connect() as conn:
        for key, bounds in ranges.items():
            exchange, symbol, timeframe = key
            start_ms, end_ms = bounds
            rows = conn.execute(
                """
                SELECT event_time_ms, open, high, low, close, volume
                FROM bars
                WHERE exchange=? AND symbol=? AND timeframe=?
                  AND event_time_ms>=? AND event_time_ms<=?
                ORDER BY event_time_ms
                """,
                (
                    str(exchange),
                    str(symbol),
                    str(timeframe),
                    int(start_ms),
                    int(end_ms),
                ),
            ).fetchall()
            output[key] = [dict(row) for row in rows]
    return output


def list_series(store: Any, exchange: Optional[str] = None) -> List[Dict[str, Any]]:
    where, params = ("WHERE exchange=?", [exchange]) if exchange else ("", [])
    with store._connect() as conn:
        rows = conn.execute(
            f"""SELECT exchange, symbol, timeframe, COUNT(*) AS bars,
                       MIN(event_time_ms) AS first_ms, MAX(event_time_ms) AS last_ms
                FROM bars {where}
                GROUP BY exchange, symbol, timeframe
                ORDER BY symbol, timeframe""",
            params,
        ).fetchall()
    return [dict(row) for row in rows]
