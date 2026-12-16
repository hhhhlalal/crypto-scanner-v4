"""Offline controls for historical contract rules and the six-event C fixtures."""
import json
from pathlib import Path

import pytest

from learning.capture.replay_inputs import inspect_file, rule_at

DATA = Path(__file__).resolve().parents[1] / "examples" / "replay_c"
RULE = json.loads((DATA / "complete.jsonl").read_text().splitlines()[0])
T = RULE["effective_at_ms"]


def select(rows, dt=10):
    return rule_at(rows, exchange="fixture", symbol=RULE["symbol"], as_of_ms=T + dt)


def test_time_of_receipt_and_effective_time_are_both_required():
    assert select([RULE], 4)["reason"] == "no_visible_rule"
    assert select([RULE], 5)["rule"]["min_notional"] == 5
    delayed = dict(RULE, effective_at_ms=T + 6, received_ms=T + 15, min_notional=8)
    announced = dict(RULE, effective_at_ms=T + 20, received_ms=T + 8, min_notional=12)
    rows = [delayed, RULE, announced]
    for dt, expected in [(10, 5), (15, 8), (20, 12)]:
        choice = select(rows, dt)
        assert choice == select(reversed(rows), dt)
        assert choice["rule"]["min_notional"] == expected
        assert choice["rule"]["as_of_ms"] == T + dt
        assert choice["rule"]["received_ms"] <= choice["rule"]["as_of_ms"]


@pytest.mark.parametrize("field", ["effective_at_ms", "received_ms", "source", "price_tick",
                                    "quantity_step", "min_quantity", "min_notional", "contract_size"])
def test_incomplete_update_must_not_revive_an_old_rule(field):
    update = dict(RULE, received_ms=T + 9, effective_at_ms=T + 8)
    del update[field]
    got = select([RULE, update])
    assert got["rule"] is None and field in got["fields"]


@pytest.mark.parametrize("value", [True, 0, -1, float("nan"), float("inf"), "0.01"])
def test_invalid_step(value):
    assert select([dict(RULE, quantity_step=value)])["reason"] == "invalid_rule"


def test_expiry_conflicting_sources_and_exact_contract_identity():
    assert select([dict(RULE, valid_until_ms=T + 10)])["reason"] == "expired_rule"
    assert select([dict(RULE, exchange="other"), dict(RULE, symbol="AAA/USDT")])["rule"] is None
    assert select([RULE, RULE]) == select([RULE])
    other = dict(RULE, source="other")
    assert select([RULE, other])["sources"] == ["other", RULE["source"]]
    conflict = dict(other, min_quantity=4)
    assert select([RULE, conflict])["reason"] == "conflicting_rules"
    assert select([RULE, dict(conflict, received_ms=T + 11)]) == select([RULE])


def test_examples_and_checksums():
    good = inspect_file(DATA / "complete.jsonl")
    assert good["ok"] and not good["market_evidence"]
    assert good["events"] == 6 and good["rules_at_fills"][0]["rule"]["min_notional"] == 5
    hashes = (DATA / "SHA256SUMS").read_text().splitlines()
    assert good["sha256"] == next(line.split()[0] for line in hashes if "complete.jsonl" in line)
    bad = inspect_file(DATA / "missing.jsonl")
    assert not bad["ok"]
    assert {b["reason"] for b in bad["blockers"]} == {
        "invalid_rule", "depth_gap", "missing_funding_mark", "missing_settlement_price"}
    assert bad["rules_at_fills"][0]["rule"] is None


@pytest.mark.parametrize("index,change,reason", [
    (2, {"update_id": 42}, "depth_gap"), (1, {"bids": []}, "invalid_depth"),
    (3, {"received_ms": T + 5}, "invalid_clock"), (4, {"sequence": 4}, "invalid_sequence"),
    (4, {"symbol": "BBB/USDT:USDT"}, "wrong_contract"), (4, {"rate": None}, "invalid_funding"),
    (5, {"source": ""}, "missing_source"), (3, {"quantity": 0}, "invalid_fill"),
])
def test_bad_event_blocks_the_sample(tmp_path, index, change, reason):
    events = [json.loads(line) for line in (DATA / "complete.jsonl").read_text().splitlines()]
    events[index].update(change)
    path = tmp_path / "sample.jsonl"
    path.write_text("".join(json.dumps(e) + "\n" for e in events))
    report = inspect_file(path)
    assert not report["ok"] and reason in {b["reason"] for b in report["blockers"]}


def test_incomplete_file_and_bad_json_are_not_valid_samples(tmp_path):
    path = tmp_path / "cut.jsonl"
    path.write_text('{"kind": "rule"}\n{')
    report = inspect_file(path)
    assert not report["ok"] and not report["market_evidence"]
    assert {"invalid_json", "missing_events"} <= {b["reason"] for b in report["blockers"]}


def test_basket_with_twenty_time_stamped_rules_and_one_late_observation():
    from learning.research.capital_levels import basket_leg_check

    prices = {f"S{i}/USDT:USDT": 100. for i in range(20)}
    observations = [dict(RULE, symbol=s) for s in prices]
    observations[-1]["received_ms"] = T + 11

    def basket(dt):
        rules = {}
        for symbol in prices:
            found = rule_at(observations, exchange="fixture", symbol=symbol, as_of_ms=T + dt)
            if found["rule"]:
                rules[symbol] = found["rule"]
        return basket_leg_check(100., prices, rules, as_of_ms=T + dt)

    early = basket(10)
    assert early["minimum_capital_for_all_legs_usdt"] is None
    assert early["missing_rules_or_price"] == [observations[-1]["symbol"]]
    assert basket(11)["minimum_capital_for_all_legs_usdt"] == pytest.approx(100.)


def test_rule_received_after_execution_is_not_backdated(tmp_path):
    rows = [json.loads(line) for line in (DATA / "complete.jsonl").read_text().splitlines()]
    rows[0]["received_ms"] = T + 21
    path = tmp_path / "late.jsonl"
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    result = inspect_file(path)
    assert not result["ok"]
    assert result["rules_at_fills"][0]["reason"] == "no_visible_rule"
