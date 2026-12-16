"""Mục 10: tách giới hạn khớp PAPER và minh hoạ ngưỡng vốn, không đổi sizing."""

import json

import pytest

from learning.research.capital_efficiency import _liquidity
from learning.research.capital_levels import leg_minimum_notional
from learning.risk_engine import RiskEngine


def _size(balance, *, depth=100_000, **limits):
    return RiskEngine.calculate_trade_risk(
        symbol="TEST/USDT", side="SHORT", entry_price=100, stop_loss=101,
        account_snapshot={"realized_balance_usdt": balance, "risk_equity_usdt": balance},
        risk_per_trade_pct=1, max_margin_per_trade_pct=2.2, max_leverage_allowed=20,
        fee_bps_per_side=4, slippage_bps_per_side=2, funding_bps_per_8h=1, holding_hours=8,
        maintenance_margin_rate_pct=1, liquidation_buffer_bps=10,
        visible_depth_notional=depth, max_depth_participation_pct=1,
        exchange_rules=dict(contract_size=1, price_tick=.01, **limits),
    )


@pytest.mark.parametrize("cap", [{"max_notional": 30}, {"max_quantity": .3}])
def test_maximum_contract_limits_are_not_rounding(cap):
    result = _size(100, min_notional=5, min_quantity=.01, quantity_step=.01, **cap)
    assert result.execution_status == "PARTIAL"
    assert result.execution_reason == "depth_or_exchange_cap"
    assert result.notional_usdt == pytest.approx(30)
    stats = _liquidity([_row(result)])
    assert stats["depth_limited"] == 0
    assert stats["below_request_by_rounding_only"] == 0
    assert stats["exchange_limited"] == 1


def _row(result):
    return dict(execution_json=json.dumps(result.execution),
                requested_notional_usdt=result.execution["requested_notional_usdt"],
                requested_quantity=result.execution["requested_quantity"],
                execution_fill_fraction=result.execution["fill_fraction"])


def test_same_partial_reason_can_mean_rounding_depth_both_or_missing_evidence():
    rules = dict(min_notional=5, min_quantity=.03, quantity_step=.03)
    rounding = _size(100, **rules)
    depth = _size(100, depth=3000, **rules)
    both = _size(100, depth=3000, max_quantity=.24, **rules)
    assert all(x.execution_status == "PARTIAL" for x in (rounding, depth, both))
    rows = [_row(x) for x in (rounding, depth, both)]
    rows.append(dict(_row(depth), execution_json="{}"))
    stats = _liquidity(rows)
    assert stats["depth_limited"] == 2
    assert stats["below_request_by_rounding_only"] == 1
    assert stats["exchange_limited"] == 1
    assert stats["both_caps_below_request"] == 1
    assert stats["unattributed_shortfall"] == 1


def test_minimum_size_after_step_and_depth_is_not_a_universal_balance():
    rules = dict(min_notional=50, min_quantity=.03, quantity_step=.03)
    target = leg_minimum_notional(100, dict(rules, contract_size=1))
    assert target == pytest.approx(51)  # 0.51 contracts, not 0.50
    assert target / (.022 * 20) == pytest.approx(115.9090909)
    for capital in (100, 115.90):
        assert _size(capital, **rules).execution_reason == "below_min_notional"
    accepted = _size(115.91, depth=5100, **rules)
    assert accepted.status == "APPROVED"
    assert accepted.notional_usdt == pytest.approx(target)
    assert accepted.total_risk_at_stop_usdt < 115.91 * .01
    assert _size(1000, depth=5099, **rules).execution_reason == "below_min_notional"


def test_replay_reports_exchange_cap_on_both_funded_ledgers(tmp_path):
    from learning.research.capital_efficiency import capital_efficiency_report
    from tests.test_a1_capital_efficiency import _setup
    from tests.test_p9_portfolio_replay import contract, quote

    signal = _setup(side="SHORT")
    signal["metadata"]["execution_rules"]["max_quantity"] = .30
    events = [signal, quote(100, 1), quote(96, 2)]
    locked = contract(events)
    locked["configs"]["portfolio"]["max_margin_per_trade_pct"] = 2.2
    report = capital_efficiency_report(events, locked, [100], output_directory=tmp_path / "caps")
    assert report["reconciled"]
    for branch in report["levels"][0]["branches"].values():
        liquidity = branch["liquidity"]
        assert liquidity["funded"] == liquidity["exchange_limited"] == 1
        assert liquidity["depth_limited"] == liquidity["below_request_by_rounding_only"] == 0
        assert liquidity["mean_fill_fraction"] == pytest.approx(30 / 44)
