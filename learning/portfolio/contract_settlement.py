"""Settlement events for delisted contracts (delisting-settlement-v1).

When an exchange delists a perpetual, open positions are closed at a settlement
price at the delisting time. Without that price the exit of a held contract is
unknown, and research and paper results that hold it cannot be certified
(P0.3). This module keeps sourced settlement events and hands them to the
backtest (``rule_portfolio.simulate``) and the forward paper trial
(``rule_paper``).

A settlement is used only when it is sourced: every row names its ``source``
(where the time and price come from) and ``method``. Two sources that disagree
on the price (more than ``PRICE_TOLERANCE``) or the time (more than
``TIME_TOLERANCE_MS``) make the settlement ``conflicting``; a conflicting
settlement is not used and the exit stays unknown.

Binance closes delisted USD-M perpetuals at the average index price of the 30
minutes before delisting. ``derive_index_settlement`` rebuilds that price from
the 1m index-price archive on data.binance.vision (method ``index_twap_30m``);
it needs every one of the 30 minutes. The delisting time comes from the
exchange's announcement and is given by the operator.

Research and paper only: nothing here places or closes an order.

Command line (the store path defaults to the scanner's learning database):

    python -m learning.portfolio.contract_settlement record --symbol FTT/USDT --settled-at 2022-11-14T08:00 \
        --price 1.2345 --source "binance announcement 2022-11-13"
    python -m learning.portfolio.contract_settlement derive-index --symbol FTT/USDT --settled-at 2022-11-14T08:00
    python -m learning.portfolio.contract_settlement list
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

DELISTING_SETTLEMENT_VERSION = "delisting-settlement-v1"
PRICE_TOLERANCE = 0.0005  # relative
TIME_TOLERANCE_MS = 60_000
INDEX_WINDOW_MS = 30 * 60_000
_MINUTE_MS = 60_000

SCHEMA = """
CREATE TABLE IF NOT EXISTS contract_settlements (
    exchange TEXT NOT NULL,
    symbol TEXT NOT NULL,
    settled_at_ms INTEGER NOT NULL,
    settlement_price REAL NOT NULL,
    source TEXT NOT NULL,
    method TEXT NOT NULL,
    detail_json TEXT NOT NULL DEFAULT '{}',
    recorded_at_ms INTEGER NOT NULL,
    PRIMARY KEY (exchange, symbol, source)
);
"""


def canonical(symbol: str) -> str:
    """BTC/USDT and BTC/USDT:USDT name one USD-M contract here, as for funding."""
    from learning.storage.helpers import _canonical_contract_symbol

    return _canonical_contract_symbol(str(symbol))


def ensure_schema(conn: Any) -> None:
    conn.executescript(SCHEMA)


def _has_table(conn: Any) -> bool:
    return bool(conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='contract_settlements'"
                             ).fetchall())


def record_settlement(conn: Any, exchange: str, symbol: str, *, settled_at_ms: int, price: float,
                      source: str, method: str = "reported", detail: Optional[Mapping[str, Any]] = None,
                      now_ms: Optional[int] = None) -> Dict[str, Any]:
    """Store one source's settlement for a contract; a source restating it replaces its own row."""
    price = float(price)
    if not price > 0.0 or price != price:
        raise ValueError("settlement price must be a positive number")
    if not str(source or "").strip():
        raise ValueError("a settlement needs a source (where the time and price come from)")
    ensure_schema(conn)
    row = (str(exchange), canonical(symbol), int(settled_at_ms), price, str(source).strip(), str(method),
           json.dumps({**dict(detail or {}), "version": DELISTING_SETTLEMENT_VERSION}, sort_keys=True),
           int(time.time() * 1000) if now_ms is None else int(now_ms))
    conn.execute("INSERT OR REPLACE INTO contract_settlements VALUES (?, ?, ?, ?, ?, ?, ?, ?)", row)
    # The settlement is also the end of the contract's listed life for funding
    # (funding-schedule-v1): no funding is owed after it.
    from learning.sources import funding_schedule

    funding_schedule.record_lifecycle(conn, str(exchange), symbol, listed_at_ms=None,
                                      delisted_at_ms=int(settled_at_ms), contract_status="SETTLED",
                                      source=f"settlement:{row[4]}", now_ms=row[7])
    return {"exchange": row[0], "symbol": row[1], "settled_at_ms": row[2], "price": row[3],
            "source": row[4], "method": row[5]}


def _agree(rows: Sequence[Mapping[str, Any]]) -> bool:
    times = [int(r["settled_at_ms"]) for r in rows]
    prices = [float(r["settlement_price"]) for r in rows]
    return (max(times) - min(times) <= TIME_TOLERANCE_MS
            and (max(prices) - min(prices)) <= PRICE_TOLERANCE * min(prices))


def settlements_for(conn: Any, exchange: str, symbols: Iterable[str]) -> Dict[str, Dict[str, Any]]:
    """Settlement per requested symbol (keys as given): ``known`` or ``conflicting``.

    A known settlement carries the earliest reported time and the median price
    of the agreeing sources, with every source listed. Symbols without any
    settlement are left out.
    """
    if not _has_table(conn):
        return {}
    result: Dict[str, Dict[str, Any]] = {}
    for symbol in symbols:
        rows = [dict(r) for r in conn.execute(
            "SELECT settled_at_ms, settlement_price, source, method FROM contract_settlements "
            "WHERE exchange=? AND symbol=? ORDER BY source", (str(exchange), canonical(symbol))).fetchall()]
        if not rows:
            continue
        sources = [{"source": r["source"], "method": r["method"], "settled_at_ms": int(r["settled_at_ms"]),
                    "price": float(r["settlement_price"])} for r in rows]
        if not _agree(rows):
            result[symbol] = {"status": "conflicting", "sources": sources,
                              "version": DELISTING_SETTLEMENT_VERSION}
            continue
        prices = sorted(float(r["settlement_price"]) for r in rows)
        middle = len(prices) // 2
        price = prices[middle] if len(prices) % 2 else (prices[middle - 1] + prices[middle]) / 2.0
        result[symbol] = {"status": "known", "settled_at_ms": min(int(r["settled_at_ms"]) for r in rows),
                          "price": price, "sources": sources, "version": DELISTING_SETTLEMENT_VERSION}
    return result


# -- Binance index-price rebuild ------------------------------------------------------

def index_twap(rows: Iterable[Tuple[int, float]], settled_at_ms: int,
               window_ms: int = INDEX_WINDOW_MS) -> Optional[Dict[str, Any]]:
    """Mean 1m index close over [settled_at - window, settled_at); None unless every minute is there.

    ``rows`` are (minute open time ms, index close). A minute counts when it
    opens inside the window, so the last one closes exactly at settlement.
    """
    start = int(settled_at_ms) - int(window_ms)
    closes: Dict[int, float] = {}
    for open_ms, value in rows:
        open_ms = int(open_ms)
        if start <= open_ms < int(settled_at_ms) and value is not None and float(value) > 0.0:
            closes[open_ms] = float(value)
    expected = list(range(start, int(settled_at_ms), _MINUTE_MS))
    missing = [m for m in expected if m not in closes]
    if not expected or missing:
        return None
    return {"price": sum(closes[m] for m in expected) / len(expected), "minutes": len(expected),
            "first_minute_ms": expected[0], "last_minute_ms": expected[-1]}


def _index_url(base_url: str, market: str, day: str) -> str:
    return f"{base_url.rstrip('/')}/daily/indexPriceKlines/{market}/1m/{market}-1m-{day}.zip"


def derive_index_settlement(symbol: str, settled_at_ms: int, *, fetch: Optional[Callable[[str], Any]] = None,
                            base_url: Optional[str] = None) -> Dict[str, Any]:
    """Rebuild Binance's settlement price from the archived 1m index price.

    Returns ``{"status": "derived", "price": ..., "urls": [...]}`` or
    ``{"status": "missing_index_minutes", ...}`` when the archive lacks a minute.
    """
    from learning.sources.binance_vision import BASE_URL, _epoch_ms, _verified_csv, http_fetch, market_id

    fetch = fetch or http_fetch
    base_url = base_url or BASE_URL
    market = market_id(symbol)
    start = int(settled_at_ms) - INDEX_WINDOW_MS
    first = datetime.fromtimestamp(start / 1000, tz=timezone.utc).date()
    last = datetime.fromtimestamp((int(settled_at_ms) - 1) / 1000, tz=timezone.utc).date()
    urls: List[str] = []
    rows: List[Tuple[int, float]] = []
    day = first
    while day <= last:
        url = _index_url(base_url, market, day.isoformat())
        urls.append(url)
        for row in _verified_csv(fetch, url) or []:
            if len(row) >= 5:
                rows.append((_epoch_ms(row[0]), float(row[4])))
        day += timedelta(days=1)
    twap = index_twap(rows, settled_at_ms)
    if twap is None:
        return {"status": "missing_index_minutes", "symbol": symbol, "settled_at_ms": int(settled_at_ms),
                "urls": urls}
    return {"status": "derived", "symbol": symbol, "settled_at_ms": int(settled_at_ms), "urls": urls,
            "method": "index_twap_30m", **twap}


# -- command line ----------------------------------------------------------------------

def _parse_time(text: str) -> int:
    value = datetime.fromisoformat(text)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)  # exchange announcements give UTC
    return int(value.timestamp() * 1000)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m learning.portfolio.contract_settlement",
                                     description="Sourced settlement events for delisted contracts")
    parser.add_argument("--db", help="learning database path (default: the scanner's)")
    parser.add_argument("--exchange", default="binance")
    sub = parser.add_subparsers(dest="command", required=True)
    rec = sub.add_parser("record", help="store a settlement time and price with its source")
    rec.add_argument("--symbol", required=True)
    rec.add_argument("--settled-at", required=True, help="ISO time, UTC unless an offset is given")
    rec.add_argument("--price", required=True, type=float)
    rec.add_argument("--source", required=True, help="where the time and price come from")
    rec.add_argument("--method", default="reported")
    der = sub.add_parser("derive-index", help="rebuild Binance's 30-minute index average and store it")
    der.add_argument("--symbol", required=True)
    der.add_argument("--settled-at", required=True, help="delisting time from the announcement, UTC")
    sub.add_parser("list", help="print every stored settlement")
    args = parser.parse_args(argv)

    from learning.store import LearningStore

    if args.db:
        store = LearningStore(args.db)
    else:
        from config import LEARNING

        store = LearningStore(LEARNING.database_path)
    with store._connect() as conn:
        ensure_schema(conn)
        if args.command == "record":
            out: Any = record_settlement(conn, args.exchange, args.symbol, settled_at_ms=_parse_time(args.settled_at),
                                         price=args.price, source=args.source, method=args.method)
        elif args.command == "derive-index":
            settled = _parse_time(args.settled_at)
            out = derive_index_settlement(args.symbol, settled)
            if out["status"] == "derived":
                out["recorded"] = record_settlement(
                    conn, args.exchange, args.symbol, settled_at_ms=settled, price=out["price"],
                    source="binance_vision_index_1m", method="index_twap_30m",
                    detail={"minutes": out["minutes"], "urls": out["urls"]})
        else:
            out = [dict(r) for r in conn.execute(
                "SELECT exchange, symbol, settled_at_ms, settlement_price, source, method FROM contract_settlements "
                "ORDER BY exchange, symbol, source").fetchall()]
    print(json.dumps(out, indent=2, default=str))
    return 0 if not (isinstance(out, dict) and out.get("status") == "missing_index_minutes") else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
