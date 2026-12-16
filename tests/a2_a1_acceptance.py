"""Offline A.1 acceptance probe. Run explicitly with python -m tests.a2_a1_acceptance.

Use installed CCXT symbol resolution on in-memory markets. No credentials, external
market data or persistent account. Exit 1 for a mismatch, even if the ledger balances.
"""
import asyncio
import json
import time
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import aiohttp
import ccxt
import pandas as pd

import data_collector
from learning.research.economic_portfolio import replay_portfolios
from learning.research.cohort import load_cohort
from ops import research_capture
from ops.capture_quality import audit_capture
from tests import test_p9_portfolio_replay as p
from tests.test_a1_contract_identity_pipeline import _market
from tests.test_a1_wrong_contract_capital import RULE, _events, _money_rows
from tests.test_p11_market_router import SIGNAL_MS, market
from tests.test_research_capture import SYMBOLS


def now():
    return int(time.time() * 1000)


def markets(venue):
    rows = {s + ":USDT": _market(s) for s in SYMBOLS}
    if venue == "binance":
        for s in SYMBOLS:
            rows[s] = dict(_market(s), symbol=s, type="spot", spot=True, swap=False,
                           contract=False, linear=None, inverse=None, settle=None)
    return rows


async def capture(path, venue, full):
    symbols = [s + ":USDT" if full else s for s in SYMBOLS]
    config = replace(data_collector.EXCHANGE, exchange_id=venue, testnet=False,
                     api_key="", api_secret="")
    ready = asyncio.Event()
    loop = asyncio.get_running_loop()
    selected = {}

    class Collector(data_collector.DataCollector):
        def __init__(self, *, public_only):
            assert public_only
            super().__init__(public_only=True)
            self.exchange.markets = markets(venue)
            self.exchange.markets_by_id = {}

        async def get_server_time_ms(self):
            return now()

        async def fetch_universe(self, requested, **kwargs):
            bundles = {}
            for symbol in requested:
                b, _ = market()
                frame = b.ohlcv["5m"]
                frame.index += pd.Timedelta(milliseconds=kwargs["as_of_ms"] - SIGNAL_MS)
                frame.iloc[-1, 3] = 100.01
                b.execution_rules = self._market_execution_rules(symbol)
                selected[symbol] = b.execution_rules.get("market_type")
                b.funding_rate = b.funding_rate_mean = 0.
                b.funding_interval_hours = 8
                b.next_funding_time_ms = None
                b.mark_price_source_ms = kwargs["as_of_ms"]
                bundles[symbol] = b
            return bundles

        async def fetch_fine_timeframes(self, *args, **kwargs):
            return {}

        async def fetch_order_books(self, requested):
            return {s: dict(bids=[[100, 1000]], asks=[[100.01, 1000]]) for s in requested}

        async def fetch_taker_volume_flows(self, requested):
            return {s: SimpleNamespace(window_end_ms=now()-1, taker_imbalance_ratio=.2) for s in requested}

    class Feed:
        def __init__(self, **kwargs):
            self.rows = iter(enumerate([(s, bid) for bid in (100, 99.10)
                                        for s in ("BTCUSDT", "ETHUSDT")], 1))

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        def ws_connect(self, *args, **kwargs):
            return self

        async def send_json(self, value):
            assert value["method"] == "SUBSCRIBE"

        async def receive(self, timeout):
            # Wait for both observations. A fixed wall-clock delay races the recorder.
            await asyncio.wait_for(ready.wait(), timeout)
            row = next(self.rows, None)
            if row is None:
                await asyncio.sleep(timeout)
                raise asyncio.TimeoutError
            index, (symbol, bid) = row
            data = dict(e="bookTicker", s=symbol, E=now(), u=index, b=bid, a=bid+.01, B=500, A=500)
            return SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=json.dumps(data))

    _, ta = market()
    ta.as_of_ms = now()-1
    ta.per_tf["1h"].event_time_ms = ta.as_of_ms-3_600_000
    with (patch.object(data_collector, "EXCHANGE", config),
          patch.object(research_capture, "EXCHANGE", config),
          patch.object(data_collector, "DataCollector", Collector),
          patch("market.technical.analyze_symbol", return_value=ta),
          patch("learning.capture.market_router.ShadowRecorder.capture",
                side_effect=lambda *a, **kw: loop.call_soon_threadsafe(ready.set)),
          patch.object(aiohttp, "ClientSession", Feed)):
        receipt = await research_capture.capture_public_market(path, symbols, duration_seconds=2)

    manifest, events = load_cohort(path / "cohort")
    quality = audit_capture(path)
    fills = []
    if quality["status"] == "replay_input_only":
        report = replay_portfolios(events, output_directory=path / "trial", baseline={}, candidate={},
                                   contract=manifest["contract"], manifest=manifest)
        fills = [b["metrics"]["funded_fills"] for b in report["branches"].values()]
        assert all(b["money_reconciliation"]["ok"] for b in report["branches"].values())
    return dict(venue=venue, selected=selected, status=receipt["status"], quotes=receipt["quotes"],
                symbols={k: sorted({e["symbol"] for e in events if e["kind"] == k})
                         for k in ("opportunity", "quote")},
                accepted=sum(e.get("status") == "accepted" for e in events),
                reasons=quality["blocking_reasons"], fills=fills, ok=fills == [2, 2])


def metadata_cases():
    # Isolate field extraction from CCXT lookup. All observations are fresh.
    rows = markets("binance")
    normal = rows["BTC/USDT:USDT"]
    only_flag = dict(rows["BTC/USDT"])
    only_flag.pop("type")
    no_size = dict(normal)
    no_size.pop("contractSize")
    for label, raw in (("metadata_control", normal), ("spot_flag", only_flag),
                       ("no_contract_size", no_size)):
        client = data_collector.DataCollector.__new__(data_collector.DataCollector)
        client.exchange = SimpleNamespace(id="binance", markets={raw["symbol"]: raw},
                                          market=lambda symbol: raw)
        with patch.object(data_collector.time, "time", return_value=(p.STAMP - 1000) / 1000):
            rule = client._market_execution_rules(raw["symbol"])
        yield label, rule, True


def capital(root):
    for name, rule, strict in (
        ("control", RULE, True),
        *metadata_cases(),
        ("okx", dict(RULE, exchange="okx"), True),
        ("conflicting_type", dict(RULE, type="spot"), True),
        ("rollback_wrong_venue", dict(RULE, exchange="okx"), False),
        ("rollback_wrong_venue_missing_source", dict(RULE, exchange="okx", source=""), False),
        ("rollback_wrong_settle", dict(RULE, settle="BTC"), False),
    ):
        events = _events("control_binance", "LONG")
        events[0]["metadata"]["execution_rules"] = rule
        contract = p.contract(events)
        contract["configs"]["portfolio"]["require_rules_and_depth_for_capital"] = strict
        report = p.replay(root, events, name=name, locked=contract)
        fills = [b["metrics"]["funded_fills"] for b in report["branches"].values()]
        assert all(b["money_reconciliation"]["ok"] for b in report["branches"].values())
        money = bool(_money_rows(root / name))
        expected = name in ("control", "metadata_control")
        ok = fills == [int(expected), int(expected)] and money == expected
        yield dict(case=name, strict=strict, fills=fills, moves_money=money, ok=ok)


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        rows = [asyncio.run(capture(root / (venue + str(full)), venue, full))
                for venue in ("binance", "binanceusdm") for full in (False, True)]
        rows.extend(capital(root))
    failed = sum(not row["ok"] for row in rows)
    print(json.dumps(dict(ccxt=ccxt.__version__, checks=len(rows), failed=failed, results=rows), indent=2))
    raise SystemExit(int(bool(failed)))
