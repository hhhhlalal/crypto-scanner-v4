"""Standalone paper trial script (deploy/paper/paper_momentum.py), offline with a fake archive."""
import csv
import datetime as dt
import hashlib
import importlib.util
import io
import json
import re
import zipfile
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "paper_momentum", Path(__file__).resolve().parents[1] / "deploy" / "paper" / "paper_momentum.py")
pm = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pm)

DAY, HOUR = pm.DAY_MS, pm.HOUR_MS
NOW = pm.day_ms(dt.date(2026, 3, 10)) + 3 * HOUR  # 2026-03-10 03:00 UTC


def price(symbol, ms):
    hours = (ms - pm.day_ms(dt.date(2025, 12, 1))) / HOUR
    return 100.0 * (1 + 0.0005 * hours) if symbol == "AAAUSDT" else 100.0 * (1 - 0.0002 * hours)


def _zip(text):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        # A fixed timestamp keeps the bytes stable, as a published file is; writestr with a bare name
        # stamps the current time, so a file and its checksum built a second apart would not match.
        archive.writestr(zipfile.ZipInfo("x.csv", date_time=(2026, 1, 1, 0, 0, 0)), text)
    return buffer.getvalue()


class FakeArchive:
    """Serves files only once 'published': a day's file 12h after the day ends."""

    def __init__(self, now_ms):
        self.now_ms = now_ms
        self.requests = []

    def __call__(self, url):
        self.requests.append(url)
        if url.endswith(".CHECKSUM"):
            body = self(url[: -len(".CHECKSUM")])
            return None if body is None else f"{hashlib.sha256(body).hexdigest()}  x.zip".encode()
        m = re.search(r"/(daily|monthly)/(klines|fundingRate)/(\w+)/(?:(1d|1h)/)?\w+-(?:1d|1h|fundingRate)-([\d-]+)\.zip$", url)
        granularity, kind, symbol, tf, period = m.groups()
        if granularity == "daily":
            start = pm.day_ms(dt.date.fromisoformat(period)); end = start + DAY
        else:
            first = dt.date.fromisoformat(period + "-01"); start = pm.day_ms(first); end = pm.day_ms(pm._next_month(first))
        if end + 12 * HOUR > self.now_ms:
            return None
        if kind == "fundingRate":
            rows = ["calc_time,funding_interval_hours,last_funding_rate"]
            rows += [f"{t + 5},8,0.0001" for t in range(start + 8 * HOUR, end + 1, 8 * HOUR)]
            return _zip("\n".join(rows))
        step = DAY if tf == "1d" else HOUR
        rows = ["open_time,open,high,low,close,volume"]
        for t in range(start, end, step):
            rows.append(f"{t},{price(symbol, t)},0,0,{price(symbol, t + step)},1")
        return _zip("\n".join(rows))


def _config(root):
    root.mkdir(parents=True, exist_ok=True)
    (root / "config.json").write_text(json.dumps({**pm.DEFAULT_CONFIG, "symbols": ["AAAUSDT", "BBBUSDT"],
                                                  "min_symbols_for_signal": 2, "lookback_days": 5,
                                                  "reference_start": "2026-02-01"}))


def test_first_run_records_a_decision_and_repeats_are_harmless(tmp_path):
    _config(tmp_path)
    summary = pm.run(tmp_path, NOW, fetch=FakeArchive(NOW))
    # Day 03-09 is published at 03-10 12:00, so at 03:00 the newest signal day is 03-08.
    assert summary["action"] == "recorded" and summary["signal_day"] == "2026-03-08"
    weights = summary["current_target"]["weights"]
    assert weights == {"AAAUSDT": 0.5, "BBBUSDT": -0.5}
    before = (tmp_path / "decisions.csv").read_text()
    again = pm.run(tmp_path, NOW + HOUR, fetch=FakeArchive(NOW + HOUR))
    assert again["action"] == "already_recorded" and (tmp_path / "decisions.csv").read_text() == before
    assert summary["backtest_reference"]["periods"] > 20


def test_periods_wait_for_fill_prices_then_settle(tmp_path):
    _config(tmp_path)
    pm.run(tmp_path, NOW, fetch=FakeArchive(NOW))
    second = NOW + DAY
    s2 = pm.run(tmp_path, second, fetch=FakeArchive(second))
    assert s2["action"] == "recorded" and s2["periods_price_pending"] == 1  # 03-11 fill not published yet
    later = NOW + 3 * DAY + 13 * HOUR  # 1h files for both fill days published; funding month not yet
    s3 = pm.run(tmp_path, later, fetch=FakeArchive(later))
    rows = list(csv.DictReader((tmp_path / "ledger.csv").open()))
    first = rows[0]
    assert first["status"] == "funding_pending"
    a = price("AAAUSDT", second // HOUR * HOUR) / price("AAAUSDT", NOW) - 1
    b = price("BBBUSDT", second // HOUR * HOUR) / price("BBBUSDT", NOW) - 1
    assert float(first["gross_pct"]) == pytest.approx((0.5 * a - 0.5 * b) * 100, rel=1e-6)
    assert float(first["cost_pct"]) == pytest.approx(1.0 * 7 / 10_000 * 100)  # opening trade
    # Long pays and short receives the same rate: funding nets to ~0 here.
    assert abs(float(first["funding_pct"])) < 1e-9
    assert s3["paper_only"] is True


def test_signal_uses_only_published_history(tmp_path):
    _config(tmp_path)
    pm.run(tmp_path, NOW, fetch=FakeArchive(NOW))
    cache = pm.Cache(tmp_path)
    newest = max(max(cache.load(s, "1d")) for s in ("AAAUSDT", "BBBUSDT"))
    assert pm.utc_day(newest).isoformat() == "2026-03-08"
