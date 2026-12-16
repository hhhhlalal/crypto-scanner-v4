"""P0.5 · capital-eligibility-v1: tín hiệu thiếu rule hoặc độ sâu chỉ để nghiên cứu (ca C6)."""

from types import SimpleNamespace as Obj

import pytest

from learning.portfolio.reporting import snapshot
from learning.portfolio.capital_eligibility import (
    ELIGIBILITY_VERSION,
    RESEARCH_ONLY_STATUS,
    capital_eligibility,
)
from tests.contract_rules import for_contract
from tests.test_p05_partial_quantity import NOW, RULES, _quote, _register, _trade, _tracker

ON = Obj(require_rules_and_depth_for_capital=True)
OFF = Obj(require_rules_and_depth_for_capital=False)


def _row(side="LONG", rules=None, ask=None, bid=None):
    import json
    # v3: the gate checks the rule for this symbol at the signal's decision time.
    # v4: the rule names the contract it was captured for, as a stored trade does.
    return {"side": side, "symbol": "AAA/USDT:USDT", "exchange": "binance", "signal_decided_at_ms": NOW,
            "exchange_rules_json": json.dumps(for_contract(rules, "AAA/USDT:USDT") if rules else {}),
            "ask_depth_notional_at_signal": ask, "bid_depth_notional_at_signal": bid}


@pytest.mark.parametrize("row,reasons", [
    (_row(rules=RULES, ask=500.), []),
    (_row(rules=RULES), ["missing_fill_side_depth"]),
    (_row(ask=500.), ["missing_exchange_rules"]),
    (_row(), ["missing_exchange_rules", "missing_fill_side_depth"]),
    # Độ sâu phải ở phía khớp: LONG mua ở ask, SHORT bán ở bid.
    (_row(rules=RULES, bid=500.), ["missing_fill_side_depth"]),
    (_row(side="SHORT", rules=RULES, bid=500.), []),
    (_row(side="SHORT", rules=RULES, ask=500.), ["missing_fill_side_depth"]),
    (_row(rules={**RULES, "quantity_step": 0}, ask=500.), ["missing_exchange_rules"]),
    (_row(rules=RULES, ask=0.), ["missing_fill_side_depth"]),
])
def test_reasons_are_listed_and_block_capital(row, reasons):
    result = capital_eligibility(ON, row)
    assert result["version"] == ELIGIBILITY_VERSION
    assert result["reasons"] == reasons
    assert result["eligible"] is (not reasons)
    assert result["status"] == ("ELIGIBLE" if not reasons else RESEARCH_ONLY_STATUS)


def test_rollback_keeps_old_behaviour_but_still_reports_reasons():
    result = capital_eligibility(OFF, _row())
    assert result["eligible"] is True and result["enforced"] is False
    assert result["reasons"] == ["missing_exchange_rules", "missing_fill_side_depth"]


def _register_bare(tracker, side):
    """Ca C6: không có universe (không rule) và báo giá không có khối lượng."""
    d = 1 if side == "LONG" else -1
    lo, hi = (99.9375, 100.025) if d == 1 else (99.975, 100.0625)
    plan = Obj(side=side, entry=100., entry_low=lo, entry_high=hi, stop_loss=100 - .2 * d,
               take_profit=100 + .24 * d, take_profit_2=100 + .384 * d, risk_reward=1.2,
               basis="synthetic")
    symbol = "AAA/USDT:USDT"
    sig = Obj(symbol=symbol, ripple_confirmed=True, confluence_factors=[], trade_plan=plan)
    tracker.register_scalp_setups(exchange="binance", scalp_signals=[sig], universe=None,
                                  ta_by_symbol={symbol: Obj(as_of_ms=NOW)}, now_ms=NOW)
    return symbol, d, plan


def _bare_quote(tracker, symbol, price, step, d):
    stamp = NOW + step * 1000
    bid = price - .01 if (step == 1) == (d == 1) else price
    tracker.update_with_live_prices({symbol: dict(
        event_ms=stamp, received_ms=stamp, update_id=step, bid=round(bid, 6),
        ask=round(bid + .01, 6))}, now_ms=stamp)
    return stamp


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_c6_missing_rules_and_depth_is_tracked_but_never_funded(tmp_path, side):
    tracker = _tracker(tmp_path, 0.5)
    symbol, d, plan = _register_bare(tracker, side)
    _bare_quote(tracker, symbol, 100., 1, d)
    trade, pos = _trade(tracker)
    assert trade["status"] == "OPEN"  # tracker vẫn theo dõi tín hiệu
    assert pos["allocation_status"] == RESEARCH_ONLY_STATUS
    assert pos["execution_reason"] == "missing_exchange_rules,missing_fill_side_depth"
    assert pos["notional_usdt"] is None and pos["filled_contracts"] is None
    _bare_quote(tracker, symbol, plan.take_profit, 2, d)
    stamp = _bare_quote(tracker, symbol, 100., 3, d)
    trade, pos = _trade(tracker)
    assert trade["status"] == "BREAKEVEN_AFTER_PARTIAL"  # tracker hoàn thành
    assert pos["allocation_status"] == RESEARCH_ONLY_STATUS  # tài khoản không có PnL
    assert pos["net_pnl_usdt"] is None
    snap = snapshot(tracker.portfolio, now_ms=stamp)
    assert snap["equity_usdt"] == pytest.approx(100.0)
    assert snap["research_only_positions"] == 1
    assert snap["exchange_rule_rejected_positions"] == 0
    with tracker.store._connect() as conn:
        kinds = [r[0] for r in conn.execute(
            "SELECT kind FROM paper_account_ledger WHERE paper_trade_id=?",
            (trade["paper_trade_id"],))]
        events = [r[0] for r in conn.execute(
            "SELECT event_type FROM paper_trade_events WHERE paper_trade_id=?",
            (trade["paper_trade_id"],))]
    assert kinds == ["REJECT"]
    assert "POSITION_RESEARCH_ONLY" in events


def test_rules_without_fill_side_depth_is_research_only(tmp_path):
    tracker = _tracker(tmp_path, 0.5)
    symbol, d, _ = _register(tracker, "LONG")
    _bare_quote(tracker, symbol, 100., 1, d)
    _, pos = _trade(tracker)
    assert pos["allocation_status"] == RESEARCH_ONLY_STATUS
    assert pos["execution_reason"] == "missing_fill_side_depth"


def test_rules_and_depth_present_still_funds(tmp_path):
    tracker = _tracker(tmp_path, 0.5)
    symbol, d, _ = _register(tracker, "LONG")
    _quote(tracker, symbol, 100., 1, d)
    _, pos = _trade(tracker)
    assert pos["allocation_status"] == "OPEN"
    assert pos["filled_contracts"] > 0


def test_research_only_and_exchange_rule_rejection_are_counted_apart(tmp_path):
    # min notional 50 với độ sâu 1% vẫn bị sàn từ chối, khác với thiếu dữ liệu.
    tracker = _tracker(tmp_path, 0.5)
    symbol, d, _ = _register(tracker, "LONG", rules={**RULES, "min_notional": 50.})
    stamp = _quote(tracker, symbol, 100., 1, d, depth=30.1) or NOW + 1000
    _, pos = _trade(tracker)
    assert pos["allocation_status"] == "REJECTED_EXCHANGE_RULES"
    snap = snapshot(tracker.portfolio, now_ms=stamp)
    assert snap["exchange_rule_rejected_positions"] == 1
    assert snap["research_only_positions"] == 0


def test_replay_does_not_duplicate_research_only_rows(tmp_path):
    tracker = _tracker(tmp_path, 0.5)
    symbol, d, _ = _register_bare(tracker, "LONG")
    _bare_quote(tracker, symbol, 100., 1, d)
    tracker.portfolio.sync()
    tracker.portfolio.sync()
    with tracker.store._connect() as conn:
        rows = conn.execute("SELECT COUNT(*) FROM paper_portfolio_positions").fetchone()[0]
        rejects = conn.execute(
            "SELECT COUNT(*) FROM paper_account_ledger WHERE kind='REJECT'").fetchone()[0]
    assert rows == 1 and rejects == 1
