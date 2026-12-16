"""Offline tests for the data.binance.vision backfill (no network)."""
import hashlib
import io
import zipfile
from datetime import date

import pytest

from learning.sources.binance_vision import (
    BinanceVisionCollector,
    archive_periods,
    contract_symbol,
    market_id,
    parse_funding,
)
from learning.store import LearningStore

DAY_MS = 86_400_000
JAN1 = 1735689600000  # 2025-01-01T00:00Z


def _zip(name, text):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(name, text)
    return buffer.getvalue()


def _klines(start_ms, count, step_ms, header=True):
    lines = ["open_time,open,high,low,close,volume,close_time"] if header else []
    for i in range(count):
        t = start_ms + i * step_ms
        lines.append(f"{t},100,101,99,100.5,10,{t + step_ms - 1}")
    return "\n".join(lines)


class FakeArchive:
    def __init__(self, files, corrupt=()):
        self.files, self.corrupt, self.requests = files, set(corrupt), []

    def __call__(self, url):
        self.requests.append(url)
        if url.endswith(".CHECKSUM"):
            payload = self.files.get(url[: -len(".CHECKSUM")])
            if payload is None:
                return None
            digest = "0" * 64 if url[: -len(".CHECKSUM")] in self.corrupt else hashlib.sha256(payload).hexdigest()
            return f"{digest}  file.zip\n".encode()
        return self.files.get(url)


BASE = "https://data.binance.vision/data/futures/um"


def test_symbol_helpers():
    assert market_id("BTC/USDT:USDT") == "BTCUSDT" and market_id("eth/usdt") == "ETHUSDT"
    assert contract_symbol("BTC/USDT") == "BTC/USDT:USDT"
    assert contract_symbol("BTC/USDT:USDT") == "BTC/USDT:USDT"


def test_periods_use_monthly_files_then_daily_up_to_yesterday():
    periods = archive_periods(date(2025, 11, 15), date(2026, 1, 10), date(2026, 1, 4))
    assert periods == [("monthly", "2025-11"), ("monthly", "2025-12"),
                       ("daily", "2026-01-01"), ("daily", "2026-01-02"), ("daily", "2026-01-03")]


def test_funding_time_snaps_to_settlement_minute():
    rows = parse_funding([["1735689600015", "8", "0.0001"], ["1735718399990", "8", "-0.0002"]])
    assert [row["funding_time_ms"] for row in rows] == [JAN1, JAN1 + 8 * 3_600_000]
    assert rows[1]["funding_rate"] == -0.0002


def test_collects_bars_and_funding_into_the_store(tmp_path):
    files = {
        f"{BASE}/monthly/klines/BTCUSDT/1d/BTCUSDT-1d-2025-01.zip":
            _zip("a.csv", _klines(JAN1, 31, DAY_MS)),
        f"{BASE}/daily/klines/BTCUSDT/1d/BTCUSDT-1d-2025-02-01.zip":
            _zip("b.csv", _klines(JAN1 + 31 * DAY_MS, 1, DAY_MS, header=False)),
        f"{BASE}/monthly/fundingRate/BTCUSDT/BTCUSDT-fundingRate-2025-01.zip":
            _zip("f.csv", "calc_time,funding_interval_hours,last_funding_rate\n1735689600015,8,0.0001\n"),
    }
    fetch = FakeArchive(files)
    store = LearningStore(str(tmp_path / "v.db"))
    result = BinanceVisionCollector(store, fetch=fetch).collect(
        ["BTC/USDT"], ["1d"], date(2025, 1, 1), today=date(2025, 2, 2))
    assert result.bars_inserted == {"BTC/USDT:USDT|1d": 32}
    assert result.funding_inserted == {"BTC/USDT:USDT": 1}
    bars = store.load_bars("binance", "BTC/USDT:USDT", "1d")
    assert len(bars) == 32 and bars["close"].iloc[0] == 100.5
    with store._connect() as conn:
        assert conn.execute("SELECT symbol, funding_time_ms FROM funding_rates").fetchall()[0][:] == ("BTC/USDT", JAN1)
    # Re-running inserts nothing new.
    again = BinanceVisionCollector(store, fetch=FakeArchive(files)).collect(
        ["BTC/USDT"], ["1d"], date(2025, 1, 1), today=date(2025, 2, 2))
    assert again.bars_inserted == {"BTC/USDT:USDT|1d": 0}


def test_missing_months_are_skipped_and_bad_checksums_rejected(tmp_path):
    url = f"{BASE}/monthly/klines/ETHUSDT/1d/ETHUSDT-1d-2025-01.zip"
    store = LearningStore(str(tmp_path / "v.db"))
    empty = BinanceVisionCollector(store, fetch=FakeArchive({})).collect(
        ["ETH/USDT"], ["1d"], date(2025, 1, 1), date(2025, 1, 31), funding=False, today=date(2025, 3, 1))
    assert empty.files_missing == 1 and empty.bars_inserted == {"ETH/USDT:USDT|1d": 0}
    bad = FakeArchive({url: _zip("a.csv", _klines(JAN1, 31, DAY_MS))}, corrupt={url})
    with pytest.raises(ValueError, match="checksum"):
        BinanceVisionCollector(store, fetch=bad).collect(
            ["ETH/USDT"], ["1d"], date(2025, 1, 1), date(2025, 1, 31), funding=False, today=date(2025, 3, 1))
