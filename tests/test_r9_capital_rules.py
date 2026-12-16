"""R9: a capital level is never confirmed on a partial or not-yet-known contract rule."""
import pytest

from learning.research.capital_levels import basket_leg_check, basket_leg_check_at

T = 1_700_000_000_000
FULL = {"exchange": "fixture", "quantity_step": 0.001, "price_tick": 0.01, "min_quantity": 0.001,
        "min_notional": 5.0, "contract_size": 1, "source": "fixture-capture",
        "event_ms": T, "received_ms": T + 1, "effective_at_ms": T}


def _basket(n=20, price=100.0, **change):
    prices = {f"S{i:02d}/USDT:USDT": price for i in range(n)}
    return prices, {s: dict(FULL, symbol=s, **change) for s in prices}


def test_step_only_rule_does_not_confirm_two_usdt():
    # Agent 2 (review-pr148-r2a): main accepted this leg at 2 USDT.
    report = basket_leg_check(2.0, {"X/USDT:USDT": 100.0}, {"X/USDT:USDT": {"quantity_step": 0.01}},
                              as_of_ms=T + 10)
    leg = report["legs"][0]
    assert leg["tradeable"] is False and leg["reason"] == "invalid_rule"
    assert {"min_notional", "min_quantity", "price_tick", "contract_size", "source",
            "received_ms", "effective_at_ms", "event_ms"} <= set(leg["rule_fields"])
    assert report["tradeable_legs"] == 0
    assert report["minimum_capital_for_all_legs_usdt"] is None
    assert report["missing_rules_or_price"] == ["X/USDT:USDT"]


@pytest.mark.parametrize("field", ["source", "effective_at_ms", "received_ms", "event_ms",
                                   "quantity_step", "price_tick", "min_quantity", "min_notional",
                                   "contract_size"])
def test_each_missing_field_blocks_its_leg_and_keeps_the_basket(field):
    prices, rules = _basket()
    del rules["S07/USDT:USDT"][field]
    report = basket_leg_check(100.0, prices, rules, as_of_ms=T + 10)
    assert report["symbols"] == 20 and len(report["legs"]) == 20
    assert report["tradeable_legs"] == 19
    assert report["untradeable"] == {"S07/USDT:USDT": "invalid_rule"}
    blocked = next(leg for leg in report["legs"] if leg["symbol"] == "S07/USDT:USDT")
    assert field in blocked["rule_fields"]
    assert report["minimum_capital_for_all_legs_usdt"] is None


@pytest.mark.parametrize("value", [0, -1, None, "", float("nan"), float("inf")])
def test_zero_or_broken_minimum_is_not_read_as_no_minimum(value):
    prices, rules = _basket(n=2)
    rules["S00/USDT:USDT"]["min_notional"] = value
    report = basket_leg_check(100.0, prices, rules, as_of_ms=T + 10)
    assert report["untradeable"] == {"S00/USDT:USDT": "invalid_rule"}
    assert report["minimum_capital_for_all_legs_usdt"] is None


@pytest.mark.parametrize("change, reason", [
    ({"received_ms": T + 11}, "no_visible_rule"),        # known only after the decision
    ({"effective_at_ms": T + 11}, "no_visible_rule"),    # announced, not yet in force
    ({"valid_until_ms": T + 10}, "expired_rule"),        # expiry is exclusive
    ({"event_ms": T + 2}, "invalid_rule"),               # event after its own receipt
])
def test_rule_must_be_known_and_in_force_at_the_decision(change, reason):
    prices, rules = _basket(n=3)
    rules["S01/USDT:USDT"].update(change)
    report = basket_leg_check(100.0, prices, rules, as_of_ms=T + 10)
    assert report["untradeable"] == {"S01/USDT:USDT": reason}
    assert report["minimum_capital_for_all_legs_usdt"] is None


def test_rule_for_another_symbol_or_without_a_decision_time_is_refused():
    prices, rules = _basket(n=2)
    rules["S00/USDT:USDT"]["symbol"] = "S01/USDT:USDT"
    report = basket_leg_check(100.0, prices, rules, as_of_ms=T + 10)
    assert report["untradeable"] == {"S00/USDT:USDT": "invalid_rule"}
    undated = basket_leg_check(100.0, *_basket(n=2))
    assert undated["tradeable_legs"] == 0
    assert set(undated["untradeable"].values()) == {"missing_decision_time"}
    assert undated["minimum_capital_for_all_legs_usdt"] is None


def test_complete_rules_still_give_the_twenty_leg_minimum():
    prices, rules = _basket()
    report = basket_leg_check(100.0, prices, rules, as_of_ms=T + 10)
    assert report["tradeable_legs"] == 20
    assert report["minimum_capital_for_all_legs_usdt"] == pytest.approx(100.0)
    leg = report["legs"][0]
    assert leg["rules_source"] == "fixture-capture" and leg["rules_received_ms"] == T + 1
    assert leg["rules_effective_at_ms"] == T and leg["rules_as_of_ms"] == T + 10


def test_from_observations_uses_rule_at_and_keeps_every_symbol():
    prices, rules = _basket()
    rows = [dict(rule, kind="rule") for rule in rules.values()]
    rows.append(dict(rows[3], min_notional=6.0, source="other-capture"))   # disagreement
    report = basket_leg_check_at(100.0, prices, rows, exchange="fixture", as_of_ms=T + 10)
    assert len(report["legs"]) == 20 and report["tradeable_legs"] == 19
    assert report["untradeable"] == {"S03/USDT:USDT": "conflicting_rules"}
    assert report["minimum_capital_for_all_legs_usdt"] is None
    clean = basket_leg_check_at(100.0, prices, rows[:-1], exchange="fixture", as_of_ms=T + 10)
    assert clean["minimum_capital_for_all_legs_usdt"] == pytest.approx(100.0)
    early = basket_leg_check_at(100.0, prices, rows[:-1], exchange="fixture", as_of_ms=T)
    assert early["tradeable_legs"] == 0 and set(early["untradeable"].values()) == {"no_visible_rule"}
