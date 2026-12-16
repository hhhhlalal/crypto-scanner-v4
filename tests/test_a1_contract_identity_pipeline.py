"""Giai đoạn A.1 · P0-1: one contract identity from exchange metadata to replay.

The rule comes from the real ``DataCollector._market_execution_rules`` reading a
ccxt-shaped market, travels through the public capture, ``freeze_cohort`` and
``capture_quality``, and funds the economic replay. The collector names the
contract the exchange's way (``binanceusdm`` or ``binance``, ``BTC/USDT:USDT``);
capture and replay rows use the scanner's way (``binance``, ``BTC/USDT``). Both
must be one contract, and nothing else may pass as it.
"""
import asyncio
import json
import shutil
from unittest.mock import patch

import pytest

import data_collector
from learning.capture.market_producers import observe_market
from learning.research.cohort import encode, freeze_cohort, load_cohort
from ops.capture_quality import audit_capture
from ops.research_capture import capture_public_market
from tests.test_research_capture import CaptureHarness, SYMBOLS


def _market(symbol, **change):
    base = symbol.split("/")[0]
    market = {"symbol": f"{base}/USDT:USDT", "type": "swap", "spot": False, "swap": True,
              "linear": True, "inverse": False, "settle": "USDT", "contract": True,
              "contractSize": 1, "info": {"filters": [
                  {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
                  {"filterType": "MARKET_LOT_SIZE", "minQty": "0.001", "stepSize": "0.001"},
                  {"filterType": "MIN_NOTIONAL", "notional": "5"}]}}
    market.update(change)
    return market


class Exchange:
    """ccxt with defaultType=future: ``BTC/USDT`` resolves to the USD-M swap."""

    def __init__(self, venue, **change):
        self.id = venue
        self.markets = {f"{s}:USDT": _market(s, **change) for s in SYMBOLS}

    def market(self, symbol):
        return self.markets.get(symbol) or self.markets[symbol + ":USDT"]


def _collector(venue, clock_ms, **change):
    collector = data_collector.DataCollector.__new__(data_collector.DataCollector)
    collector.exchange = Exchange(venue, **change)
    with patch.object(data_collector.time, "time", lambda: clock_ms / 1000):
        for symbol in SYMBOLS:
            collector._market_execution_rules(symbol)       # first sight of these markets
    return collector


def _capture(path, collector):
    harness = CaptureHarness()
    with harness.patches():
        real = data_collector.DataCollector                 # the harness's public collector

        class Collector(real):
            async def fetch_universe(self, symbols, **kwargs):
                bundles = await super().fetch_universe(symbols, **kwargs)
                for symbol, bundle in bundles.items():
                    bundle.execution_rules = collector._market_execution_rules(symbol)
                return bundles

        with patch.object(data_collector, "DataCollector", Collector), \
                patch("learning.capture.market_router.observe_market", observe_market):
            receipt = asyncio.run(capture_public_market(path, SYMBOLS, duration_seconds=1))
    assert receipt["status"] == "captured"
    return path


def _accept_first(batch):
    """Accept one observation with depth and a plan, keeping the collector's rule."""
    manifest, events = load_cohort(batch / "cohort")
    receipt = json.loads((batch / "receipt.json").read_text())
    item = next(e for e in events if e["kind"] == "opportunity")
    item.update(status="accepted", plan={"side": "LONG", "entry": 100, "stop_loss": 99,
                                         "take_profit": 102})
    item["metadata"].update(ask_depth_notional=500, bid_depth_notional=500)
    shutil.rmtree(batch / "cohort")
    updated = freeze_cohort(events, manifest["contract"], batch / "cohort")
    shutil.copyfile(batch / "cohort/events.jsonl", batch / "arrival.jsonl")
    receipt.update({key: updated[key] for key in ("dataset_hash", "cohort_hash")})
    (batch / "receipt.json").write_text(encode(receipt))
    return item


SEEN = 1_000   # epoch ms of the markets load; the capture runs on today's clock


@pytest.mark.parametrize("venue", ["binance", "binanceusdm"])
def test_collector_rule_names_the_contract_and_is_usable_in_capture(tmp_path, venue):
    import time
    collector = _collector(venue, int(time.time() * 1000) - 60_000)
    rule = collector._market_execution_rules("BTC/USDT")
    # Every field P0-1 asks for, taken from the exchange's own market.
    for key in ("exchange", "symbol", "source", "event_ms", "received_ms", "effective_at_ms",
                "quantity_step", "price_tick", "min_quantity", "min_notional", "contract_size"):
        assert rule.get(key) not in (None, ""), key
    assert (rule["exchange"], rule["symbol"], rule["requested_symbol"]) == (venue, "BTC/USDT:USDT", "BTC/USDT")
    assert (rule["market_type"], rule["linear"], rule["settle"]) == ("swap", True, "USDT")
    assert rule["valid_until_ms"] - rule["received_ms"] == data_collector.EXECUTION_RULE_MAX_AGE_MS

    batch = _capture(tmp_path / "batch", collector)
    report = audit_capture(batch)
    assert report["status"] == "replay_input_only"
    for symbol, details in report["observations"].items():
        assert details["observations"] > 0 and details["unusable_rules"] == 0, symbol
    item = _accept_first(batch)
    accepted = audit_capture(batch)
    assert accepted["status"] == "replay_input_only", accepted["blocking_reasons"]
    assert accepted["observations"][item["symbol"]]["accepted"] == 1
    # The raw identity stays on the row for tracing.
    assert item["metadata"]["execution_rules"]["exchange"] == venue


@pytest.mark.parametrize("change", [
    {"exchange": "okx"},                                    # another venue
    {"symbol": "ETH/USDT:USDT"},                            # another contract
    {"market_type": "spot", "linear": None, "settle": None},  # spot, not the perpetual
    {"symbol": "BTC/USD:BTC", "settle": "BTC", "linear": False, "inverse": True},  # COIN-M
    {"symbol": None},                                       # no name at all
])
def test_capture_still_refuses_a_rule_of_another_contract(tmp_path, change):
    import time
    collector = _collector("binanceusdm", int(time.time() * 1000) - 60_000)
    batch = _capture(tmp_path / "batch", collector)
    manifest, events = load_cohort(batch / "cohort")
    for event in events:
        if event["kind"] == "opportunity" and event["symbol"] == "BTC/USDT":
            rule = event["metadata"]["execution_rules"]
            rule.update(change)
            for key in [k for k, v in rule.items() if v is None]:
                rule.pop(key)
    shutil.rmtree(batch / "cohort")
    freeze_cohort(events, manifest["contract"], batch / "cohort")
    shutil.copyfile(batch / "cohort/events.jsonl", batch / "arrival.jsonl")
    receipt = json.loads((batch / "receipt.json").read_text())
    receipt.update({k: json.loads((batch / "cohort/manifest.json").read_text())[k]
                    for k in ("dataset_hash", "cohort_hash")})
    (batch / "receipt.json").write_text(encode(receipt))
    item = _accept_first(batch)
    assert item["symbol"] == "BTC/USDT"
    report = audit_capture(batch)
    assert report["observations"]["BTC/USDT"]["unusable_rules"] > 0
    assert report["status"] == "quarantine"
    assert "accepted_without_visible_rule:BTC/USDT" in report["blocking_reasons"]
