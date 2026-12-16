"""P1.3c: cùng sổ paper ở các mức vốn khác nhau, và rổ 20 mã chia đều ở 100 USDT."""

from tests.contract_rules import for_contract, known_rule
import pytest

from learning.research.capital_levels import basket_leg_check, compare_capital_levels, leg_minimum_notional
from tests.test_p9_portfolio_replay import contract, quote, setup

# R9: a rule only counts with every contract field, its source and its times (rule_at).
RULES = {"quantity_step": 0.001, "min_quantity": 0.001, "min_notional": 5.0, "price_tick": 0.01,
         "contract_size": 1, "source": "fixture", "event_ms": 0, "received_ms": 0,
         "effective_at_ms": 0, "as_of_ms": 1}


def _basket(n=20, price=100.0, rules=RULES):
    prices = {f"S{i:02d}/USDT:USDT": price for i in range(n)}
    return prices, {symbol: dict(rules) for symbol in prices}


def test_twenty_legs_at_100_usdt_sit_right_at_the_5_usdt_minimum():
    prices, rules = _basket()
    report = basket_leg_check(100, prices, rules)
    assert report["target_leg_notional_usdt"] == pytest.approx(5.0)
    assert report["tradeable_legs"] == 20
    assert report["minimum_capital_for_all_legs_usdt"] == pytest.approx(100.0)
    assert report["leverage_changed"] is False


def test_coarse_steps_round_legs_below_the_minimum_at_small_capital():
    # Bước lượng 1 hợp đồng ở giá 3 USDT: 5 USDT mục tiêu thành 1 hợp đồng = 3 USDT < 5.
    prices, rules = _basket(price=3.0, rules={**RULES, "quantity_step": 1, "min_quantity": 1})
    report = basket_leg_check(100, prices, rules)
    assert report["tradeable_legs"] == 0
    assert set(report["untradeable"].values()) == {"below_min_notional"}
    assert report["held_gross"] == 0.0
    assert report["minimum_capital_for_all_legs_usdt"] == pytest.approx(6 * 20)
    assert basket_leg_check(120, prices, rules)["tradeable_legs"] == 20


def test_expensive_contracts_fail_on_min_quantity_and_drift_is_reported():
    prices, rules = _basket(n=2, price=60_000.0)
    report = basket_leg_check(100, prices, rules)   # 50 USDT mỗi chân < 0.001 × 60000
    assert set(report["untradeable"].values()) == {"below_min_quantity"}
    assert leg_minimum_notional(60_000.0, RULES) == pytest.approx(60.0)
    bigger = basket_leg_check(150, prices, rules)
    assert bigger["tradeable_legs"] == 2
    assert all(leg["rounding_drift_pct"] <= 0 for leg in bigger["legs"])
    assert bigger["held_gross"] < 1


def test_missing_rules_are_never_assumed_tradeable():
    prices, rules = _basket(n=3)
    del rules["S01/USDT:USDT"]
    report = basket_leg_check(100, prices, rules)
    assert report["untradeable"] == {"S01/USDT:USDT": "missing_rules"}
    assert report["minimum_capital_for_all_legs_usdt"] is None


def test_capital_levels_change_only_the_starting_balance(tmp_path):
    events = [setup(), quote(100, 1), quote(102, 2)]
    locked = contract(events)
    before = {k: dict(v) for k, v in locked["configs"].items()}
    report = compare_capital_levels(events, locked, [50, 1000], output_directory=tmp_path)
    assert locked["configs"] == before
    levels = {row["capital_usdt"]: row for row in report["levels"]}
    assert set(levels) == {50.0, 100.0, 1000.0} and levels[100.0]["is_default"]
    for row in levels.values():
        assert row["funded_fills"] == 1 and row["money_reconciled"] is not False
    # Rủi ro theo phần trăm vốn: lãi USDT tỷ lệ với vốn, lợi suất phần trăm gần như nhau.
    assert levels[1000.0]["net_pnl_usdt"] > levels[100.0]["net_pnl_usdt"] > levels[50.0]["net_pnl_usdt"] > 0
    assert levels[1000.0]["return_pct"] == pytest.approx(levels[100.0]["return_pct"], rel=0.05)


def test_small_capital_reports_what_it_could_not_fund(tmp_path):
    events = [setup(), quote(100, 1), quote(102, 2)]
    locked = contract(events)
    for event in events:
        if event["kind"] == "setup":
            event["metadata"]["execution_rules"] = for_contract(known_rule(
                quantity_step=.001, min_quantity=.001, price_tick=.01, contract_size=1, min_notional=20),
                event["symbol"])
    report = compare_capital_levels(events, locked, [5], output_directory=tmp_path)
    small = next(row for row in report["levels"] if row["capital_usdt"] == 5.0)
    default = next(row for row in report["levels"] if row["is_default"])
    assert default["funded_fills"] == 1
    assert small["funded_fills"] == 0 and sum(small["refusals"].values()) >= 1
