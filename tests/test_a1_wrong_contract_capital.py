"""Giai đoạn A.1 · P0-2 và P0-3: no paper capital on the rule of another contract.

Agent 2 reproduced a Binance BTC/USDT signal funded in both replay branches with
a rule stamped ``exchange = okx``: the gate took the venue from the rule
itself. The trade now names the contract and the rule must be that contract.
Every refusal keeps the opportunity for research, names its reason, and leaves
no money, margin or position behind. The matrix runs LONG and SHORT, both
branches and 2, 10, 50 and 100 USDT.
"""
import copy
import json
import sqlite3
from pathlib import Path

import pytest

from learning.research.capital_efficiency import capital_efficiency_report
from learning.portfolio.capital_eligibility import RESEARCH_ONLY_STATUS, capital_eligibility
from learning.research.capital_levels import basket_leg_check, basket_leg_check_at, compare_capital_levels
from tests import test_p9_portfolio_replay as p
from tests.test_r9_capital_rules import FULL

H = 3_600_000
RULE = dict(FULL, exchange="binanceusdm", symbol="BTC/USDT:USDT", market_type="swap",
            linear=True, settle="USDT", event_ms=p.STAMP - 2, received_ms=p.STAMP - 1,
            effective_at_ms=p.STAMP - 2)


def _without(*keys):
    return {k: v for k, v in RULE.items() if k not in keys}


# case -> (rule, eligibility reason). None reason: the control, funded at 100 USDT.
CASES = {
    "control_binanceusdm": (RULE, None),
    "control_binance": (dict(RULE, exchange="binance", symbol="BTC/USDT"), None),
    "binance_signal_okx_rule": (dict(RULE, exchange="okx"), "exchange_rules_wrong_exchange"),
    # Agent 2's reproduction: the OKX rule spelled exactly like the signal.
    "okx_rule_same_name": (dict(RULE, exchange="okx", symbol="BTC/USDT"), "exchange_rules_wrong_exchange"),
    "wrong_symbol": (dict(RULE, symbol="ETH/USDT:USDT"), "exchange_rules_wrong_symbol"),
    "missing_exchange": (_without("exchange"), "exchange_rules_missing_identity"),
    "missing_symbol": (_without("symbol"), "exchange_rules_missing_identity"),
    "spot_rule": (dict(_without("linear", "settle"), exchange="binance", symbol="BTC/USDT",
                       market_type="spot"),
                  "exchange_rules_wrong_contract_type"),
    "coin_m_rule": (dict(RULE, exchange="binance", symbol="BTC/USD:BTC", settle="BTC",
                         linear=False, inverse=True), "exchange_rules_wrong_contract_type"),
    "delivery_rule": (dict(RULE, symbol="BTC/USDT:USDT-261225", market_type="future"),
                      "exchange_rules_wrong_contract_type"),
    "contradicting_rule": (dict(RULE, settle="BTC"), "exchange_rules_unidentified_contract"),
    "expired_rule": (dict(RULE, valid_until_ms=p.STAMP), "expired_exchange_rules"),
    "late_rule": (dict(RULE, received_ms=p.STAMP + 1), "exchange_rules_not_known_at_decision"),
    "conflicting_rule": (dict(RULE, observations=[RULE, dict(RULE, min_notional=6., source="mirror")]),
                         "conflicting_exchange_rules"),
    "conflicting_venue_observation": (dict(RULE, observations=[dict(RULE, exchange="okx")]),
                                      "exchange_rules_not_known_at_decision"),
    "no_depth": (RULE, "missing_fill_side_depth"),
}


def _events(case, side, symbol="BTC/USDT"):
    rule, _ = CASES[case]
    setup = p.setup(symbol)
    setup["metadata"]["execution_rules"] = copy.deepcopy(rule)
    if case == "no_depth":
        setup["metadata"].update(ask_depth_notional=None, bid_depth_notional=None)
    if side == "SHORT":
        setup["plan"].update(side=side, stop_loss=101, take_profit=98)
    return [setup, p.quote(100, 1000, symbol), p.quote(setup["plan"]["take_profit"], 2000, symbol)]


def _money_rows(directory: Path):
    """Ledger rows that move money, and positions holding margin, in every branch DB."""
    found = []
    for db in directory.rglob("ledger.db"):
        with sqlite3.connect(db) as conn:
            found += [("ledger", db.parent.name, *row) for row in conn.execute(
                "SELECT kind, amount_usdt FROM paper_account_ledger WHERE kind <> 'REJECT' OR amount_usdt <> 0")]
            found += [("position", db.parent.name, *row) for row in conn.execute(
                "SELECT allocation_status, margin_usdt, notional_usdt FROM paper_portfolio_positions "
                "WHERE allocation_status IN ('OPEN', 'CLOSED') OR COALESCE(margin_usdt, 0) <> 0 "
                "OR COALESCE(notional_usdt, 0) <> 0")]
    return found


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
@pytest.mark.parametrize("case", sorted(CASES))
def test_replay_matrix_funds_only_the_trades_own_contract(tmp_path, case, side):
    rule, reason = CASES[case]
    for capital in (2, 10, 50, 100):
        events = _events(case, side)
        locked = p.contract(events)
        locked["configs"]["portfolio"]["initial_balance_usdt"] = capital
        name = f"{capital}"
        report = p.replay(tmp_path, events, name=name, locked=locked)
        assert set(report["branches"]) == {"baseline", "candidate"}
        for branch_name, branch in report["branches"].items():
            label = (case, side, capital, branch_name)
            assert branch["money_reconciliation"]["ok"], label
            fills = branch["metrics"]["funded_fills"]
            if reason is None:
                if capital == 100:
                    assert fills == 1, label
                continue
            assert fills == 0, label
            row, = branch["ledger"]                         # the opportunity is kept
            assert row["allocation_status"] == RESEARCH_ONLY_STATUS, label
            assert reason in (row.get("execution_reason") or ""), (label, row.get("execution_reason"))
        if reason is not None:
            assert _money_rows(tmp_path / name) == [], (case, side, capital)


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
@pytest.mark.parametrize("case", ["binance_signal_okx_rule", "wrong_symbol", "spot_rule",
                                  "coin_m_rule", "missing_exchange"])
def test_wrong_contract_is_never_funded_by_partial_exit_late_funding_or_replay(tmp_path, case, side):
    events = _events(case, side)
    setup = events[0]
    sign = 1 if side == "LONG" else -1
    setup["plan"].update(take_profit=100 + 2 * sign, take_profit_2=100 + 4 * sign)
    events = [setup, p.quote(100, 1000), p.quote(100 + 2 * sign, 2000), p.quote(100 + 4 * sign, 4 * H)]
    for hour in (2, 10):                                     # funding, one of it after the exit
        events.append(dict(kind="funding", received_ms=p.STAMP + 10 * H,
                           funding_time_ms=p.STAMP + hour * H, exchange="binance",
                           symbol="BTC/USDT", funding_rate=.001, mark_price=101.))
    locked = p.contract(events)
    locked["as_of_ms"] = p.STAMP + 12 * H
    first = p.replay(tmp_path, copy.deepcopy(events), name="first", locked=locked)
    again = p.replay(tmp_path, copy.deepcopy(events), name="again", locked=locked)
    for report in (first, again):
        for branch in report["branches"].values():
            assert branch["metrics"]["funded_fills"] == 0
            assert branch["money_reconciliation"]["ok"]
    assert _money_rows(tmp_path / "first") == _money_rows(tmp_path / "again") == []
    strip = lambda r: json.dumps({k: v["metrics"] for k, v in r["branches"].items()}, sort_keys=True)
    assert strip(first) == strip(again)                      # same data, same result


def test_control_with_partial_exit_and_late_funding_is_unchanged_by_the_identity_check(tmp_path):
    # The control's numbers do not depend on how its rule names the contract.
    results = []
    for name, rule in (("usdm", RULE), ("binance", CASES["control_binance"][0])):
        setup = p.setup()
        setup["metadata"]["execution_rules"] = copy.deepcopy(rule)
        setup["plan"].update(take_profit=102, take_profit_2=104)
        events = [setup, p.quote(100, 1000), p.quote(102, 2000), p.quote(104, 4 * H),
                  dict(kind="funding", received_ms=p.STAMP + 10 * H, funding_time_ms=p.STAMP + 2 * H,
                       exchange="binance", symbol="BTC/USDT", funding_rate=.001, mark_price=101.)]
        locked = p.contract(events)
        locked["as_of_ms"] = p.STAMP + 12 * H
        report = p.replay(tmp_path, events, name=name, locked=locked)
        for branch in report["branches"].values():
            assert branch["metrics"]["funded_fills"] == 1 and branch["money_reconciliation"]["ok"]
        results.append({k: v["metrics"]["net_pnl_usdt"] for k, v in report["branches"].items()})
    assert results[0] == results[1]


def test_capital_levels_and_efficiency_report_refuse_the_wrong_venue(tmp_path):
    events = _events("binance_signal_okx_rule", "LONG")
    levels = compare_capital_levels(events, p.contract(events), [2, 10, 50], output_directory=tmp_path / "lv")
    for row in levels["levels"]:
        assert row["funded_fills"] == 0 and row["money_reconciled"] is True
        assert row["refusals"] == {RESEARCH_ONLY_STATUS: 1}
    report = capital_efficiency_report(events, p.contract(events), output_directory=tmp_path / "eff")
    text = json.dumps(report)
    assert '"funded_fills": 1' not in text and "exchange_rules_wrong_exchange" in text


@pytest.mark.parametrize("case", sorted(CASES))
def test_basket_on_a_named_venue_uses_the_same_standard(case):
    rule, reason = CASES[case]
    leg, = basket_leg_check(100, {"BTC/USDT": 100}, {"BTC/USDT": rule},
                            as_of_ms=p.STAMP, exchange="binance")["legs"]
    assert leg["tradeable"] is (reason in (None, "missing_fill_side_depth")), (case, leg["reason"])


def test_basket_from_raw_observations_keeps_only_the_venue_asked_for():
    rows = [dict(RULE, kind="rule"), dict(RULE, kind="rule", exchange="okx", min_notional=500.)]
    report = basket_leg_check_at(100, {"BTC/USDT": 100}, rows, exchange="binance", as_of_ms=p.STAMP)
    assert report["tradeable_legs"] == 1 and report["venue_checked"] is True
    okx = basket_leg_check_at(100, {"BTC/USDT": 100}, rows[1:], exchange="binance", as_of_ms=p.STAMP)
    assert okx["untradeable"] == {"BTC/USDT": "no_visible_rule"}


@pytest.mark.parametrize("strategy", ["SCALP", "SWING", "TREND"])
@pytest.mark.parametrize("case", sorted(CASES))
def test_scalp_and_trend_paper_use_the_same_gate(strategy, case):
    rule, reason = CASES[case]
    row = {"strategy_type": strategy, "side": "LONG", "symbol": "BTC/USDT", "exchange": "binance",
           "signal_decided_at_ms": p.STAMP, "fine_1m_close_ms": p.STAMP - 60_000,
           "fine_5m_close_ms": p.STAMP - 300_000, "fine_data_cutoff_ms": p.STAMP,
           "exchange_rules_json": json.dumps(rule),
           "ask_depth_notional_at_signal": None if case == "no_depth" else 1e5}
    config = type("Cfg", (), {"require_rules_and_depth_for_capital": True,
                              "require_closed_1m_for_capital": False})()
    result = capital_eligibility(config, row)
    assert result["eligible"] is (reason is None), (case, result["reasons"])
    if reason:
        assert reason in result["reasons"]


@pytest.mark.parametrize("case", ["binance_signal_okx_rule", "wrong_symbol", "spot_rule", "coin_m_rule"])
def test_rollback_switch_does_not_fund_another_contract(case):
    rule, reason = CASES[case]
    row = {"side": "LONG", "symbol": "BTC/USDT", "exchange": "binance", "signal_decided_at_ms": p.STAMP,
           "exchange_rules_json": json.dumps(rule), "ask_depth_notional_at_signal": 1e5}
    off = type("Cfg", (), {"require_rules_and_depth_for_capital": False})()
    assert capital_eligibility(off, row)["eligible"] is False
    assert capital_eligibility(off, dict(row, exchange_rules_json=json.dumps(RULE)))["eligible"] is True


def test_trade_without_a_venue_is_not_confirmed_by_the_rules_own_venue():
    row = {"side": "LONG", "symbol": "BTC/USDT", "signal_decided_at_ms": p.STAMP,
           "exchange_rules_json": json.dumps(RULE), "ask_depth_notional_at_signal": 1e5}
    on = type("Cfg", (), {"require_rules_and_depth_for_capital": True})()
    result = capital_eligibility(on, row)
    assert result["eligible"] is False and result["reasons"] == ["exchange_rules_missing_identity"]
    assert result["rule_fields"] == ["trade.exchange"]
