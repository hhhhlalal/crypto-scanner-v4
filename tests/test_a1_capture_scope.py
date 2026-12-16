"""The CCXT input must identify a swap before any symbol is shortened for replay."""
import asyncio
import json
from unittest.mock import patch

import pytest

from learning.research.cohort import load_cohort
from ops.research_capture import capture_public_market
from tests.test_research_capture import CaptureHarness, SYMBOLS


@pytest.mark.parametrize("symbols", [
    ["BTC/USDT", "BTC/USDT:USDT"], ["BTC/USDT", "btc/usdt"],
    ["BTC/USDT", "BTC/USDT"], ["BTC/USD:BTC"], ["BTC/USDT:BTC"],
    ["BTC/USDT:USDT-261225"], ["BTC/USDC:USDC"], ["BTC/USDT:USDT:USDT"],
])
def test_ambiguous_scope_rejected_before_opening_capture(tmp_path, symbols):
    path = tmp_path / "capture"
    with pytest.raises(ValueError):
        asyncio.run(capture_public_market(path, symbols, duration_seconds=1))
    assert not path.exists()


@pytest.mark.parametrize("inputs", [SYMBOLS, ["btc/usdt:usdt", "ETH/USDT:USDT"]])
def test_all_market_queries_use_swap_but_cohort_keeps_one_name(tmp_path, inputs):
    import data_collector

    path = tmp_path / "capture"
    requested = {}
    with CaptureHarness().patches():
        class Collector(data_collector.DataCollector):
            async def fetch_universe(self, symbols, **kwargs):
                requested["universe"] = list(symbols)
                return await super().fetch_universe(symbols, **kwargs)

            async def fetch_fine_timeframes(self, symbol, *args, **kwargs):
                requested.setdefault("candles", []).append(symbol)
                return {}

            async def fetch_order_books(self, symbols):
                requested["books"] = list(symbols)
                return {}

            async def fetch_taker_volume_flows(self, symbols):
                requested["flow"] = list(symbols)
                return {}

        with patch.object(data_collector, "DataCollector", Collector):
            receipt = asyncio.run(capture_public_market(path, inputs, duration_seconds=1))
    swaps = [s + ":USDT" for s in SYMBOLS]
    assert requested == {key: swaps for key in ("universe", "candles", "books", "flow")}
    assert receipt["status"] == "captured"
    registration = json.loads((path / "capture-registration.json").read_text())
    assert registration["requested_symbols"] == inputs
    assert registration["ccxt_symbols"] == swaps
    manifest, events = load_cohort(path / "cohort")
    assert registration["symbols"] == manifest["contract"]["scope"]["symbols"] == SYMBOLS
    for kind in ("quote", "opportunity"):
        assert {e["symbol"] for e in events if e["kind"] == kind} == set(SYMBOLS)


def test_usdm_taker_flow_uses_public_binance_contract_id():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock
    from data_collector.derivatives import fetch_taker_volume_flow

    session = MagicMock()
    session.get.return_value.__aenter__.return_value.status = 404
    collector = SimpleNamespace(_get_session=AsyncMock(return_value=session),
                                get_server_time_ms=AsyncMock(return_value=4500000),
                                _limiter=asyncio.Semaphore(1))

    def attr(name, default):
        if name == "EXCHANGE":
            return SimpleNamespace(exchange_id="binanceusdm", testnet=False)
        return default

    with patch("data_collector.derivatives.get_collector_attr", side_effect=attr):
        assert asyncio.run(fetch_taker_volume_flow(collector, "BTC/USDT:USDT")) is None
    assert session.get.call_args.kwargs["params"]["symbol"] == "BTCUSDT"
