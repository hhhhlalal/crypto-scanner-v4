"""Giai đoạn A.1 · P0-1 và P0-2: the collector's rule funds the replay of its own contract.

The rule comes from the real ``DataCollector._market_execution_rules``; the
replay's signal names the contract the scanner's way (``binance``,
``BTC/USDT``). Both replay branches fund it, and stop funding it once the
exchange metadata is older than ``EXECUTION_RULE_MAX_AGE_MS`` until markets are
reloaded.
"""
import asyncio
from unittest.mock import patch

import pytest

import data_collector
from tests import test_p9_portfolio_replay as p
from tests.test_a1_contract_identity_pipeline import _collector


@pytest.mark.parametrize("venue", ["binance", "binanceusdm"])
@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_collector_rule_funds_both_replay_branches(tmp_path, venue, side):
    collector = _collector(venue, p.STAMP - 60_000)
    setup = p.setup()                                       # binance BTC/USDT, scanner style
    setup["metadata"]["execution_rules"] = collector._market_execution_rules("BTC/USDT")
    if side == "SHORT":
        setup["plan"].update(side=side, stop_loss=101, take_profit=98)
    events = [setup, p.quote(100, 1000), p.quote(setup["plan"]["take_profit"], 2000)]
    report = p.replay(tmp_path, events)
    for name, branch in report["branches"].items():
        assert branch["metrics"]["funded_fills"] == 1, name
        assert branch["money_reconciliation"]["ok"], name


def test_stale_metadata_stops_funding_until_markets_are_reloaded(tmp_path):
    old = p.STAMP - data_collector.EXECUTION_RULE_MAX_AGE_MS - 1
    collector = _collector("binanceusdm", old)
    setup = p.setup()
    setup["metadata"]["execution_rules"] = collector._market_execution_rules("BTC/USDT")
    events = [setup, p.quote(100, 1000), p.quote(102, 2000)]
    report = p.replay(tmp_path, events, name="stale")
    assert all(b["metrics"]["funded_fills"] == 0 for b in report["branches"].values())

    calls = []

    async def load_markets(reload=False):
        calls.append(reload)
        collector.exchange.markets = dict(collector.exchange.markets)   # a new load

    async def call(method, *args, **kwargs):
        return await method(*args, **kwargs)

    collector.exchange.load_markets = load_markets
    collector._exchange_call = call
    with patch.object(data_collector.time, "time", lambda: (p.STAMP - 60_000) / 1000):
        assert asyncio.run(collector.refresh_stale_markets()) is True
        setup["metadata"]["execution_rules"] = collector._market_execution_rules("BTC/USDT")
        assert asyncio.run(collector.refresh_stale_markets()) is False     # fresh now
    assert calls == [True]
    report = p.replay(tmp_path, events, name="fresh")
    assert all(b["metrics"]["funded_fills"] == 1 for b in report["branches"].values())
