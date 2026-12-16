"""A1b: missing size is not one contract, and a mismatch survives rollback."""
from types import SimpleNamespace

import pytest

from data_collector.metadata import market_execution_rules
from learning.portfolio.capital_eligibility import RESEARCH_ONLY_STATUS, capital_eligibility
from learning.sources.contract_identity import contract_identity
from tests import test_p9_portfolio_replay as p
from tests.test_a1_contract_identity_pipeline import _market
from tests.test_a1_wrong_contract_capital import H, RULE, _events, _money_rows


def extract(raw):
    exchange = SimpleNamespace(market=lambda symbol: raw)
    return market_execution_rules(exchange, "BTC/USDT")


@pytest.mark.parametrize("size", [None, False, True, 0, -1, "nan", "inf", "bad"])
def test_missing_or_invalid_size_is_not_manufactured(size):
    raw = _market("BTC/USDT")
    if size is None:
        raw.pop("contractSize")
    else:
        raw["contractSize"] = size
    assert extract(raw)["contract_size"] is None
    assert extract(dict(raw, contractSize="0.001"))["contract_size"] == .001


def test_type_flags_survive_extraction_even_without_type():
    raw = dict(_market("BTC/USDT"), symbol="BTC/USDT", spot=True, contract=False,
               linear=None, swap=False, settle=None)
    raw.pop("type")
    rule = extract(raw)
    assert rule["spot"] is True and rule["contract"] is False
    assert contract_identity("binance", rule["symbol"], rule)["kind"] == "spot"


@pytest.mark.parametrize("fields", [
    dict(type="spot"), dict(type="future"), dict(spot=True), dict(contract=False),
    dict(linear=False), dict(inverse=True), dict(swap=False), dict(future=True),
    dict(spot="false"), dict(contract=1), dict(market_type="spot", type="swap"),
])
def test_disagreeing_fields_are_not_silently_overridden(fields):
    assert contract_identity("binance", "BTC/USDT", dict(RULE, **fields)) is None


@pytest.mark.parametrize("strict", [True, False])
@pytest.mark.parametrize("fields", [
    dict(exchange="okx", source=""), dict(exchange="okx", quantity_step=None),
    dict(exchange="okx", symbol=None), dict(symbol="ETH/USDT", exchange=None),
    dict(settle="BTC", source=""), dict(spot=True, price_tick=None),
])
def test_mismatch_outranks_missing_fields_even_without_decision_clock(strict, fields):
    cfg = SimpleNamespace(require_rules_and_depth_for_capital=strict)
    row = dict(exchange="binance", symbol="BTC/USDT", exchange_rules_json=dict(RULE, **fields),
               side="LONG", ask_depth_notional_at_signal=100000)
    result = capital_eligibility(cfg, row)
    assert not result["eligible"]
    assert result["reason"] in {"exchange_rules_wrong_exchange", "exchange_rules_wrong_symbol",
                                "exchange_rules_unidentified_contract"}


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
@pytest.mark.parametrize("strict,change", [
    (True, dict(type="spot")), (True, dict(contract_size=None)),
    (False, dict(exchange="okx", source="")), (False, dict(settle="BTC")),
])
def test_no_cash_or_position_even_after_partial_exit_and_late_funding(tmp_path, side, strict, change):
    setup, entry, first = _events("control_binance", side)
    setup["metadata"]["execution_rules"] = dict(RULE, **change)
    final = 104 if side == "LONG" else 96
    setup["plan"]["take_profit_2"] = final
    events = [setup, entry, first, p.quote(final, 4*H)]
    events.extend(dict(kind="funding", exchange="binance", symbol="BTC/USDT",
                       received_ms=p.STAMP+10*H, funding_time_ms=p.STAMP+h*H,
                       mark_price=101., funding_rate=.001) for h in (2, 10))
    contract = p.contract(events)
    contract["configs"]["portfolio"]["require_rules_and_depth_for_capital"] = strict
    report = p.replay(tmp_path, events, locked=contract)
    for branch in report["branches"].values():
        assert branch["money_reconciliation"]["ok"]
        assert branch["metrics"]["funded_fills"] == 0
        row, = branch["ledger"]
        assert row["allocation_status"] == RESEARCH_ONLY_STATUS
        assert row["execution_reason"]
    assert list(tmp_path.rglob("ledger.db"))
    assert _money_rows(tmp_path) == []
