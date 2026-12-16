"""Giai đoạn A · nhiệm vụ 2: báo cáo hiệu quả sử dụng vốn theo mức vốn (capital-efficiency-v1)."""

import copy

import pytest

from learning.research.capital_efficiency import DEFAULT_LEVELS_USDT, branch_efficiency, capital_efficiency_report
from tests import test_p9_portfolio_replay as p
from tests.contract_rules import for_contract

# Rule hợp đồng đầy đủ, đã biết từ trước tín hiệu: đầu vào fixture tường minh.
RULE = dict(source="fixture", event_ms=0, received_ms=0, effective_at_ms=0, quantity_step=.001,
            min_quantity=.001, price_tick=.001, contract_size=1, min_notional=5)
HOUR = 3_600_000


def _setup(symbol="BTC/USDT", offset=0, side="LONG"):
    event = p.setup(symbol, offset)
    event["metadata"]["execution_rules"] = for_contract(RULE, symbol)
    if side == "LONG":
        event["plan"].update(take_profit=101, take_profit_2=103)
    else:
        event["plan"].update(side="SHORT", stop_loss=101, take_profit=99, take_profit_2=97)
    return event


def _events():
    """Một LONG và một SHORT, mỗi lệnh chốt một phần sau 1 giờ và đóng sau 2 giờ."""
    return [_setup(), _setup("ETH/USDT", 1, "SHORT"), p.quote(100, 2), p.quote(100, 3, "ETH/USDT"),
            p.quote(101.5, HOUR), p.quote(98.5, HOUR + 1, "ETH/USDT"),
            p.quote(103, 2 * HOUR), p.quote(97, 2 * HOUR + 1, "ETH/USDT")]


@pytest.fixture(scope="module")
def report(tmp_path_factory):
    events = _events()
    return capital_efficiency_report(events, p.contract(events),
                                     output_directory=tmp_path_factory.mktemp("eff") / "run")


def test_every_level_reports_both_branches_and_reconciles(report):
    assert [row["capital_usdt"] for row in report["levels"]] == list(DEFAULT_LEVELS_USDT)
    assert report["reconciled"] is True and report["leverage_changed"] is False
    for row in report["levels"]:
        assert set(row["branches"]) == {"baseline", "candidate"}
        for branch in row["branches"].values():
            check = branch["reconciliation"]
            assert check["money_ok"] and check["restart"]["checked"] and check["restart"]["ok"]
            assert check["ledger_balance_usdt"] == pytest.approx(check["account_balance_usdt"])


def test_small_capital_keeps_both_sides_as_opportunities_with_their_refusal(report):
    small = report["levels"][0]["branches"]["candidate"]
    assert small["allocation"]["funded"] == 0 and small["allocation"]["opportunities"] == 2
    assert small["allocation"]["opportunity_states"] == {"filled_not_funded": 2}
    for side in ("LONG", "SHORT"):
        assert small["sides"][side]["opportunities"] == 1
        assert small["sides"][side]["refusals"] == {"REJECTED_EXCHANGE_RULES:below_min_notional": 1}


@pytest.mark.parametrize("level", [10.0, 50.0, 100.0])
def test_available_capital_splits_margin_and_exit_reserve(report, level):
    row = next(item for item in report["levels"] if item["capital_usdt"] == level)
    for branch in row["branches"].values():
        available = branch["available"]
        settled = sum(branch["sides"][side]["settled_net_pnl_usdt"] for side in ("LONG", "SHORT"))
        assert available["final_realized_balance_usdt"] == pytest.approx(level + settled, abs=1e-6)
        assert 0 < available["peak_reserved_margin_usdt"] <= level + 1e-9
        assert available["peak_exit_cost_reserve_usdt"] > 0
        assert available["min_available_usdt"] >= 0
        assert (available["min_available_usdt"] <= available["time_weighted_available_usdt"]
                <= available["final_available_usdt"] + 1e-9)


def test_occupied_capital_matches_r6_and_splits_by_side(report):
    branch = report["levels"][-1]["branches"]["baseline"]
    occupied = branch["occupied"]
    sides = branch["sides"]
    assert occupied["capital_occupied_usdt_hours"] == pytest.approx(
        sides["LONG"]["capital_occupied_usdt_hours"] + sides["SHORT"]["capital_occupied_usdt_hours"])
    assert 0 < occupied["utilization"] <= 1
    assert occupied["position_hours_max"] == pytest.approx(2, abs=1e-3)
    gap = branch["long_minus_short"]
    assert gap["capital_occupied_usdt_hours"] == pytest.approx(
        sides["LONG"]["capital_occupied_usdt_hours"] - sides["SHORT"]["capital_occupied_usdt_hours"])
    assert gap["funded"] == 0


def test_partial_exit_releases_all_margin_by_the_close(report):
    branch = report["levels"][-1]["branches"]["baseline"]
    partial = branch["reconciliation"]["partial_exit"]
    assert partial == {"positions_with_partial": 2, "ok": True, "problems": []}


def test_report_is_deterministic(tmp_path, report):
    events = _events()
    again = capital_efficiency_report(events, p.contract(events), output_directory=tmp_path / "again")
    assert again == report


def test_thin_book_is_reported_as_depth_limited(tmp_path):
    thin = p.quote(100, 2)
    thin.update(ask_qty=5, bid_qty=5)
    events = [_setup(), thin, p.quote(103, 2 * HOUR)]
    result = capital_efficiency_report(events, p.contract(events), [100], output_directory=tmp_path / "thin")
    liquidity = result["levels"][0]["branches"]["baseline"]["liquidity"]
    assert liquidity["funded"] == 1 and liquidity["depth_limited"] == 1
    assert liquidity["min_fill_fraction"] < .5


# --- Phát hiện sai lệch: báo cáo phải bắt được, không chỉ in số -------------------------

def _branch(tmp_path):
    events = _events()
    report = p.replay(tmp_path, events, locked=p.contract(events))
    return report["branches"]["baseline"], tmp_path / "run" / "base" / "baseline" / "ledger.db", events


def test_margin_not_fully_released_after_partial_is_caught(tmp_path):
    branch, database, events = _branch(tmp_path)
    broken = copy.deepcopy(branch)
    broken["ledger"][0]["margin_tranches"]["releases"][-1][1] -= 0.5
    result = branch_efficiency(broken, capital_usdt=100, as_of_ms=events[-1]["received_ms"])
    assert result["reconciliation"]["partial_exit"]["ok"] is False
    assert result["reconciliation"]["partial_exit"]["problems"][0]["reason"] == "margin_not_fully_released"
    assert result["reconciliation"]["ok"] is False


def test_result_that_differs_after_restart_is_caught(tmp_path):
    branch, database, events = _branch(tmp_path)
    good = branch_efficiency(branch, capital_usdt=100, as_of_ms=events[-1]["received_ms"],
                             database_path=database)
    assert good["reconciliation"]["restart"]["ok"] is True
    broken = copy.deepcopy(branch)
    broken["ledger"][0]["settled_net_pnl_usdt"] += 0.01
    result = branch_efficiency(broken, capital_usdt=100, as_of_ms=events[-1]["received_ms"],
                               database_path=database)
    assert result["reconciliation"]["restart"]["problems"][0]["reason"] == "settled_result_differs_after_restart"
    assert result["reconciliation"]["ok"] is False


def test_missing_branch_database_is_not_reported_as_reconciled(tmp_path):
    branch, _, events = _branch(tmp_path)
    result = branch_efficiency(branch, capital_usdt=100, as_of_ms=events[-1]["received_ms"],
                               database_path=tmp_path / "missing.db")
    assert result["reconciliation"]["restart"] == {"checked": False, "reason": "missing_branch_database"}


def test_curve_carries_free_balance_reserve_and_side_risk(tmp_path):
    branch, _, _ = _branch(tmp_path)
    open_point = branch["equity_curve"][3]
    for key in ("free_balance_usdt", "exit_cost_reserve_usdt", "long_open_risk_usdt", "short_open_risk_usdt"):
        assert key in open_point
    assert open_point["long_open_risk_usdt"] > 0 and open_point["short_open_risk_usdt"] > 0


def test_capital_levels_must_be_positive(tmp_path):
    events = _events()
    with pytest.raises(ValueError):
        capital_efficiency_report(events, p.contract(events), [0], output_directory=tmp_path / "z")

