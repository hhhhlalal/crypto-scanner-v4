"""Giai đoạn A.1 · P0-1: contract-identity-v1 names one contract one way.

Two names are one contract only when they are the Binance USD-M contract of the
same base and settle asset. Spot, inverse (COIN-M), delivery and other venues
stay apart, and nothing missing is filled in.
"""
import pytest

from learning.sources.contract_identity import (contract_identity, contract_key, identity_mismatch,
                                        same_contract)
from learning.capture.replay_inputs import rule_at

SWAP = {"type": "swap", "spot": False, "linear": True, "inverse": False, "settle": "USDT",
        "contract": True}


@pytest.mark.parametrize("exchange, symbol", [
    ("binance", "BTC/USDT"), ("binance", "BTC/USDT:USDT"), ("binanceusdm", "BTC/USDT"),
    ("binanceusdm", "BTC/USDT:USDT"), ("BinanceUSDM", " btc/usdt:usdt "),
])
def test_names_of_the_usdm_perpetual_are_one_contract(exchange, symbol):
    assert contract_key(exchange, symbol) == ("binance", "BTC/USDT:USDT")
    assert contract_key(exchange, symbol, SWAP) == ("binance", "BTC/USDT:USDT")
    found = contract_identity(exchange, symbol)
    assert found["kind"] == "linear_perpetual" and found["settle"] == "USDT"
    assert (found["exchange"], found["symbol"]) == (exchange.strip(), symbol.strip())   # raw kept


@pytest.mark.parametrize("exchange, symbol, market, reason", [
    ("okx", "BTC/USDT:USDT", None, "wrong_exchange"),
    ("bybit", "BTC/USDT", None, "wrong_exchange"),
    ("binance", "ETH/USDT:USDT", None, "wrong_symbol"),
    ("binance", "BTC/USDT", {"type": "spot", "spot": True}, "wrong_contract_type"),
    ("binance", "BTC/USD:BTC", None, "wrong_contract_type"),                # COIN-M inverse
    ("binancecoinm", "BTC/USD:BTC", None, "wrong_contract_type"),
    ("binance", "BTC/USDT:USDT-261225", None, "wrong_contract_type"),       # delivery
    ("binance", "BTC/USDC:USDC", None, "wrong_symbol"),                     # other settle asset
    ("binance", "BTC/USDT", {"type": "swap", "inverse": True}, "missing_identity"),
    ("binance", "BTC/USDT:USDT", {"settle": "BTC"}, "missing_identity"),
    ("binanceusdm", "BTC/USD:BTC", None, "missing_identity"),               # not a USD-M contract
    ("binance", "BTC/USDT", {"type": "swap", "spot": True}, "missing_identity"),
    ("", "BTC/USDT", None, "missing_identity"),
    ("binance", "", None, "missing_identity"),
    (None, None, None, "missing_identity"),
    ("binance", "BTCUSDT", None, "missing_identity"),                       # exchange id, not a symbol
])
def test_other_contracts_and_unreadable_names_never_match(exchange, symbol, market, reason):
    usdm = contract_identity("binance", "BTC/USDT")
    assert identity_mismatch(usdm, contract_identity(exchange, symbol, market)) == reason
    assert not same_contract("binance", "BTC/USDT", exchange, symbol, market)


def test_other_venues_keep_their_own_names():
    assert contract_key("okx", "BTC/USDT:USDT") == ("okx", "BTC/USDT:USDT")
    assert not same_contract("okx", "BTC/USDT", "okx", "BTC/USDT:USDT")    # no alias assumed
    assert same_contract("fixture", "S01/USDT:USDT", "FIXTURE", "S01/USDT:USDT")


ROW = dict(kind="rule", quantity_step=.001, price_tick=.01, min_quantity=.001, min_notional=5.,
           contract_size=1, source="exchange_metadata", event_ms=10, received_ms=10,
           effective_at_ms=10)


@pytest.mark.parametrize("exchange, symbol", [
    ("binanceusdm", "BTC/USDT:USDT"), ("binance", "BTC/USDT:USDT"), ("binanceusdm", "BTC/USDT"),
])
def test_rule_at_resolves_the_collector_name_for_the_scanner_name(exchange, symbol):
    found = rule_at([dict(ROW, exchange=exchange, symbol=symbol, market_type="swap", settle="USDT")],
                    exchange="binance", symbol="BTC/USDT", as_of_ms=20)
    assert found["reason"] is None
    assert (found["rule"]["exchange"], found["rule"]["symbol"]) == (exchange, symbol)   # raw kept


@pytest.mark.parametrize("change", [
    dict(exchange="okx"), dict(symbol="ETH/USDT:USDT"), dict(market_type="spot"),
    dict(symbol="BTC/USD:BTC"), dict(settle="BTC"), dict(symbol=None), dict(exchange=None),
])
def test_rule_at_never_resolves_another_contract(change):
    row = {**ROW, "exchange": "binanceusdm", "symbol": "BTC/USDT:USDT", **change}
    found = rule_at([row], exchange="binance", symbol="BTC/USDT", as_of_ms=20)
    assert found["rule"] is None and found["reason"] == "no_visible_rule"


def test_rule_at_sees_a_conflict_across_names_of_one_contract():
    rows = [dict(ROW, exchange="binanceusdm", symbol="BTC/USDT:USDT"),
            dict(ROW, exchange="binance", symbol="BTC/USDT", min_notional=6., source="mirror")]
    found = rule_at(rows, exchange="binance", symbol="BTC/USDT", as_of_ms=20)
    assert found["reason"] == "conflicting_rules" and found["fields"] == ["min_notional"]
