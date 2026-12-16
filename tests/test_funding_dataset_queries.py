"""Indexed funding retrieval preserves settlement and coverage semantics."""

import random
import sqlite3
from contextlib import contextmanager

import pytest

from learning.storage.datasets import attach_realized_funding
from learning.storage.helpers import _canonical_contract_symbol, _finite

HOUR = 3_600_000


class FundingStore:
    def __init__(self):
        self.connection = sqlite3.connect(":memory:")
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("""CREATE TABLE funding_rates (
            exchange TEXT, symbol TEXT, funding_time_ms INTEGER, funding_rate REAL,
            PRIMARY KEY(exchange, symbol, funding_time_ms))""")
        self.queries = []
        self.fetched_rates = 0

    @contextmanager
    def _connect(self):
        yield self

    def execute(self, sql, parameters=()):
        self.queries.append((sql, parameters))
        cursor = self.connection.execute(sql, parameters)
        store = self

        class Result:
            def fetchall(self):
                rows = cursor.fetchall()
                if "funding_rate" in sql and "DISTINCT" not in sql:
                    store.fetched_rates += len(rows)
                return rows

        return Result()

    def seed(self, rows):
        self.connection.executemany("INSERT INTO funding_rates VALUES (?,?,?,?)", rows)


@pytest.fixture
def store():
    value = FundingStore()
    try:
        yield value
    finally:
        value.connection.close()


def record(start=0, end=HOUR, interval=8, *, exchange="binance", symbol="BTC/USDT"):
    return {"exchange": exchange, "symbol": symbol, "start": start, "end": end,
            "funding_interval_hours": interval}


def reference(rows, item):  # rule before P0.4, kept for reference
    start, end = item["start"], item["end"]
    if start is None or end is None:
        return None
    history = sorted(
        (stamp, rate) for exchange, symbol, stamp, rate in rows
        if exchange == item["exchange"]
        and _canonical_contract_symbol(symbol) == _canonical_contract_symbol(item["symbol"])
        and stamp > int(start)
    )
    gap = max(2.0, (_finite(item["funding_interval_hours"], 8.0) or 8.0) * 1.5) * HOUR
    if not history or history[0][0] - int(start) > gap:
        return None
    inside = [stamp for stamp, _ in history if stamp <= int(end)]
    if int(end) - int(start) > gap and (not inside or int(end) - inside[-1] > gap):
        return None
    return sum(rate for stamp, rate in history if stamp <= int(end))


@pytest.mark.parametrize(("settlements", "interval", "expected"), [
    ([(0, 0.4), (HOUR, 0.1), (2 * HOUR, 0.2)], 8, 0.1),
    ([(2 * HOUR, 0.1)], 8, 0.0),
    ([], 8, None),
    ([(13 * HOUR, 0.1)], 8, None),
    # P0.4: on a 1h schedule a settlement at 2h means one was due at 1h, inside the window.
    ([(2 * HOUR, 0.1)], 1, None),
    ([(2 * HOUR + 1, 0.1)], 1, None),
    ([(12 * HOUR, 0.1)], None, 0.0),
    ([(12 * HOUR + 1, 0.1)], 0, None),
])
def test_entry_exit_boundaries_and_post_exit_coverage(store, settlements, interval, expected):
    store.seed([("binance", "BTC/USDT", stamp, rate) for stamp, rate in settlements])
    item = record(interval=interval)
    attach_realized_funding(store, [item], "start", "end")
    actual = item["realized_funding_rate_sum_long"]
    assert actual is None if expected is None else actual == pytest.approx(expected)


def test_aliases_are_chronological_without_deduplication_or_exchange_merging(store):
    rows = [
        ("binance", "BTC/USDT", 3 * HOUR, 0.03),
        ("binance", "BTC/USDT:USDT", HOUR, 0.01),
        ("binance", "btc/usdt:usdt", 2 * HOUR, 0.02),
        ("binance", "btc/usdt:usdt", 3 * HOUR, 0.04),
        ("binanceusdm", "BTC/USDT", HOUR, 0.5),
        ("Binance", "BTC/USDT", HOUR, 0.6),
        ("binance", "ETH/USDT", HOUR, 0.7),
    ]
    store.seed(rows)
    items = [record(end=2 * HOUR, symbol="btc/usdt:usdt"),
             record(end=3 * HOUR), record(exchange="binanceusdm")]
    attach_realized_funding(store, items, "start", "end")
    assert [item["realized_funding_rate_sum_long"] for item in items] == pytest.approx([0.03, 0.1, 0.5])


def test_missing_boundaries_need_no_funding_query(store):
    items = [record(start=None), record(end=None)]
    attach_realized_funding(store, items, "start", "end")
    assert all(item["realized_funding_rate_sum_long"] is None for item in items)
    assert store.queries == []


def test_indexed_query_fetches_only_the_requested_envelope(store):
    rows = [(exchange, f"COIN{coin}/USDT", hour * HOUR, 0.001)
            for exchange in ("binance", "other") for coin in range(100) for hour in range(100)]
    store.seed(rows)
    item = record(40 * HOUR, 42 * HOUR, 1, symbol="COIN7/USDT")
    attach_realized_funding(store, [item], "start", "end")
    assert item["realized_funding_rate_sum_long"] == pytest.approx(0.002)
    # P0.4: the envelope reaches 1.5 intervals past both edges to see missing settlements.
    assert store.fetched_rates == 7
    sql, parameters = next((sql, parameters) for sql, parameters in store.queries
                           if "funding_rate" in sql and "DISTINCT" not in sql)
    plan = store.connection.execute("EXPLAIN QUERY PLAN " + sql, parameters).fetchall()
    assert any("SEARCH" in row["detail"] and "funding_time_ms>?" in row["detail"] for row in plan)


def test_random_records_match_settlement_reference(store):
    rng = random.Random(37)
    rows = [(exchange, symbol, hour * HOUR, rng.uniform(-0.001, 0.001))
            for exchange in ("binance", "other")
            for symbol in ("BTC/USDT", "BTC/USDT:USDT", "btc/usdt", "ETH/USDT")
            for hour in range(0, 80, rng.choice([3, 4, 8]))]
    store.seed(rows)
    items = []
    for _ in range(100):
        start = rng.randrange(75) * HOUR
        items.append(record(start, start + rng.randrange(30) * HOUR, rng.choice([1, 4, 8, None, 0]),
                            exchange=rng.choice(["binance", "other", "missing"]),
                            symbol=rng.choice(["BTC/USDT", "btc/usdt:usdt", "ETH/USDT", "MISSING/USDT"])))
    attach_realized_funding(store, items, "start", "end")
    returned = 0
    for item in items:
        actual = item["realized_funding_rate_sum_long"]
        if actual is None:
            continue
        returned += 1
        # P0.4: a returned number is the plain sum over (start, end] of a gap-free history...
        history = sorted((stamp, rate) for exchange, symbol, stamp, rate in rows
                         if exchange == item["exchange"]
                         and _canonical_contract_symbol(symbol) == _canonical_contract_symbol(item["symbol"]))
        inside = [(stamp, rate) for stamp, rate in history if item["start"] < stamp <= item["end"]]
        assert actual == pytest.approx(sum(rate for _, rate in inside), abs=1e-12)
        interval = (_finite(item["funding_interval_hours"], 8.0) or 8.0) * HOUR
        stamps = [stamp for stamp, _ in history]
        assert all(b - a <= max(2 * HOUR, 1.5 * interval) for a, b in zip(stamps, stamps[1:])
                   if b > item["start"] - interval and a < item["end"] + interval)
    assert returned > 10
