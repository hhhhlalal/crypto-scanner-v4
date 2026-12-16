"""Giai đoạn A · phần 1: cổng cấp vốn paper dùng rule_at tại mốc quyết định (đồng bộ với R9)."""
from dataclasses import replace
import json

import pytest

from config import PAPER_PORTFOLIO
from learning.portfolio.capital_eligibility import RESEARCH_ONLY_STATUS, capital_eligibility
from learning.paper_trade_tracker import PaperTradeTracker
from learning.store import LearningStore
from tests.test_p05_partial_quantity import NOW, LEARNING, TRADE_LIFECYCLE, _quote, _register, _trade

ON = type("Cfg", (), {"require_rules_and_depth_for_capital": True})()
SEEN = NOW - 60_000
# v4: the rule names its contract the way the collector stamps it (binanceusdm,
# the ccxt symbol); the trade row is binance AAA/USDT:USDT, the same contract.
FULL = dict(contract_size=1, quantity_step=.1, min_quantity=.1, price_tick=.001, min_notional=5.,
            source="exchange_metadata", event_ms=SEEN, received_ms=SEEN, effective_at_ms=SEEN,
            exchange="binanceusdm", symbol="AAA/USDT:USDT")
STEP_ONLY = {"quantity_step": .01}


def _row(rules, side="LONG", decided=NOW):
    return {"symbol": "AAA/USDT:USDT", "exchange": "binance", "side": side,
            "exchange_rules_json": json.dumps(rules),
            "ask_depth_notional_at_signal": 1e4, "bid_depth_notional_at_signal": 1e4,
            "signal_decided_at_ms": decided, "created_at_ms": decided}


def _tracker(path, capital):
    return PaperTradeTracker(
        LearningStore(str(path / "paper.db")),
        policy=replace(TRADE_LIFECYCLE, partial_tp_fraction=.5),
        learning_config=replace(LEARNING, fee_bps_per_side=5., slippage_bps_per_side=2.,
                                funding_bps_per_8h=1.),
        portfolio_config=replace(PAPER_PORTFOLIO, initial_balance_usdt=float(capital)))


def _allocate(tmp_path, side, rules, capital=100):
    tracker = _tracker(tmp_path, capital)
    symbol, d, _ = _register(tracker, side, rules=rules)
    _quote(tracker, symbol, 100., 1, d)
    return _trade(tracker)


@pytest.mark.parametrize("rules, reason", [
    (STEP_ONLY, "incomplete_exchange_rules"),
    ({k: v for k, v in FULL.items() if k != "source"}, "incomplete_exchange_rules"),
    ({k: v for k, v in FULL.items() if k != "effective_at_ms"}, "incomplete_exchange_rules"),
    ({k: v for k, v in FULL.items() if k != "received_ms"}, "incomplete_exchange_rules"),
    ({k: v for k, v in FULL.items() if k != "min_notional"}, "incomplete_exchange_rules"),
    (dict(FULL, received_ms=NOW + 1), "exchange_rules_not_known_at_decision"),
    (dict(FULL, effective_at_ms=NOW + 1), "exchange_rules_not_known_at_decision"),
    (dict(FULL, valid_until_ms=NOW), "expired_exchange_rules"),
    (dict(FULL, observations=[FULL, dict(FULL, min_notional=6., source="other")]),
     "conflicting_exchange_rules"),
    (dict(FULL, observations=[dict(FULL, min_notional=6.)]), "conflicting_exchange_rules"),
])
@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_gate_refuses_rules_rule_at_would_not_confirm(rules, reason, side):
    result = capital_eligibility(ON, _row(rules, side))
    assert result["eligible"] is False and result["status"] == RESEARCH_ONLY_STATUS
    assert result["reasons"] == [reason]


def test_gate_names_every_missing_field_and_needs_a_decision_time():
    result = capital_eligibility(ON, _row(STEP_ONLY))
    assert {"source", "received_ms", "effective_at_ms", "event_ms", "min_notional",
            "min_quantity", "price_tick", "contract_size"} <= set(result["rule_fields"])
    undated = _row(FULL, decided=None)
    undated.pop("created_at_ms")
    assert capital_eligibility(ON, undated)["reasons"] == ["missing_decision_time"]


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_complete_rule_known_before_the_decision_is_eligible(side):
    result = capital_eligibility(ON, _row(FULL, side))
    assert result["eligible"] is True and result["reasons"] == []
    assert result["rules_source"] == "exchange_metadata"
    assert result["rules_received_ms"] == SEEN and result["rules_as_of_ms"] == NOW
    agreeing = dict(FULL, observations=[FULL, dict(FULL, source="mirror")])
    assert capital_eligibility(ON, _row(agreeing, side))["eligible"] is True


@pytest.mark.parametrize("capital", [2, 10, 50, 100])
@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_step_only_rule_is_never_funded_but_stays_as_research(tmp_path, side, capital):
    trade, pos = _allocate(tmp_path, side, STEP_ONLY, capital)
    assert trade["status"] == "OPEN"                      # tín hiệu vẫn được theo dõi
    assert pos["allocation_status"] == RESEARCH_ONLY_STATUS
    assert "incomplete_exchange_rules" in pos["execution_reason"]
    assert pos["notional_usdt"] is None and pos["filled_contracts"] is None


@pytest.mark.parametrize("rules, reason", [
    (dict(FULL, received_ms=NOW + 1), "exchange_rules_not_known_at_decision"),
    (dict(FULL, valid_until_ms=NOW), "expired_exchange_rules"),
    (dict(FULL, observations=[FULL, dict(FULL, min_notional=6., source="other")]),
     "conflicting_exchange_rules"),
])
@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_late_expired_or_conflicting_rules_are_research_only(tmp_path, side, rules, reason):
    _, pos = _allocate(tmp_path, side, rules)
    assert pos["allocation_status"] == RESEARCH_ONLY_STATUS
    assert pos["execution_reason"] == reason


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_complete_rule_is_still_funded(tmp_path, side):
    _, pos = _allocate(tmp_path, side, FULL)
    assert pos["allocation_status"] == "OPEN"
    assert pos["filled_contracts"] > 0


# --- Ca biên mốc thời gian (sát mốc quyết định) -------------------------------------------

@pytest.mark.parametrize("change, eligible", [
    ({"received_ms": NOW}, True), ({"received_ms": NOW + 1}, False),
    ({"effective_at_ms": NOW}, True), ({"effective_at_ms": NOW + 1}, False),
    ({"valid_until_ms": NOW + 1}, True), ({"valid_until_ms": NOW}, False),
    ({"event_ms": SEEN + 1}, False),                      # sự kiện sau lúc nhận
])
def test_timestamps_right_at_the_decision(change, eligible):
    assert capital_eligibility(ON, _row(dict(FULL, **change)))["eligible"] is eligible


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_rule_for_another_symbol_is_refused(side):
    result = capital_eligibility(ON, _row(dict(FULL, symbol="BBB/USDT:USDT"), side))
    # v4: a rule of another contract has its own reason (contract-identity-v1).
    assert result["reasons"] == ["exchange_rules_wrong_symbol"] and result["rule_fields"] == ["symbol"]


# --- Không đạt mức tối thiểu của sàn: bị từ chối, không cấp vốn ----------------------------

@pytest.mark.parametrize("capital", [2, 10])
@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_order_below_min_notional_is_rejected_not_funded(tmp_path, side, capital):
    _, pos = _allocate(tmp_path, side, dict(FULL, min_notional=1_000.), capital)
    assert pos["allocation_status"] == "REJECTED_EXCHANGE_RULES"
    assert not pos["filled_contracts"]


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_order_below_min_quantity_is_rejected_not_funded(tmp_path, side):
    _, pos = _allocate(tmp_path, side, dict(FULL, min_quantity=1e6), 10)
    assert pos["allocation_status"] == "REJECTED_EXCHANGE_RULES"
    assert not pos["filled_contracts"]


# --- Độ sâu: quan sát lúc tín hiệu không có độ sâu thì báo giá lúc khớp không bù --------

@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_signal_book_without_fill_side_depth_blocks_capital(tmp_path, side):
    tracker = _tracker(tmp_path, 100)
    symbol, d, _ = _register(tracker, side, rules=FULL)
    key = "ask_depth_notional_at_signal" if side == "LONG" else "bid_depth_notional_at_signal"
    with tracker.store._connect() as conn:
        conn.execute(f"UPDATE paper_trades SET order_book_observed_at_ms=?, {key}=NULL", (NOW,))
    _quote(tracker, symbol, 100., 1, d)
    trade, pos = _trade(tracker)
    assert trade["status"] == "OPEN"
    assert pos["allocation_status"] == RESEARCH_ONLY_STATUS
    assert pos["execution_reason"] == "missing_fill_side_depth"


# --- Phát lại: hai nhánh, giữ cơ hội nghiên cứu, mâu thuẫn quy tắc -----------------------

def _replay(tmp_path, side, rules, capital, name):
    from tests import test_p9_portfolio_replay as p
    setup = p.setup()
    if side == "SHORT":
        setup["plan"].update(side=side, stop_loss=101, take_profit=98)
    setup["metadata"]["execution_rules"] = rules
    events = [setup, p.quote(100, 1000), p.quote(setup["plan"]["take_profit"], 2000)]
    locked = p.contract(events)
    locked["configs"]["portfolio"]["initial_balance_usdt"] = capital
    return p.replay(tmp_path, events, name=name, locked=locked)


def _replay_rule(**change):
    from tests import test_p9_portfolio_replay as p
    return dict(FULL, quantity_step=.001, min_quantity=.001, symbol="BTC/USDT", exchange="binance",
                event_ms=p.STAMP - 1, received_ms=p.STAMP, effective_at_ms=p.STAMP - 1, **change)


@pytest.mark.parametrize("capital", [2, 10, 50, 100])
@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_replay_conflicting_sources_fund_nothing_and_keep_the_opportunity(tmp_path, side, capital):
    rule = _replay_rule()
    rule["observations"] = [dict(rule), dict(rule, min_notional=6., source="other")]
    report = _replay(tmp_path, side, rule, capital, f"{side}{capital}")
    for branch in report["branches"].values():
        assert branch["metrics"]["funded_fills"] == 0
        assert branch["money_reconciliation"]["ok"]
        refused, = [row for row in branch["ledger"] if row.get("allocation_status")]
        assert refused["allocation_status"] == RESEARCH_ONLY_STATUS
        assert refused["execution_reason"] == "conflicting_exchange_rules"
        assert branch["opportunity_accounting"]["counts"] == {"filled_not_funded": 1}


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_replay_control_at_100_usdt_funds_exactly_one_order_in_both_branches(tmp_path, side):
    report = _replay(tmp_path, side, _replay_rule(), 100, side)
    for branch in report["branches"].values():
        assert branch["metrics"]["funded_fills"] == 1
        assert branch["money_reconciliation"]["ok"]


# --- Chốt một phần và khởi động lại -------------------------------------------------------

@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_partial_exit_on_a_complete_rule_reconciles(tmp_path, side):
    from learning.portfolio.reporting import snapshot
    tracker = _tracker(tmp_path, 100)
    symbol, d, plan = _register(tracker, side, rules=FULL)
    _quote(tracker, symbol, 100., 1, d)
    _quote(tracker, symbol, plan.take_profit, 2, d)
    trade, pos = _trade(tracker)
    assert trade["partial_time_ms"] is not None and pos["allocation_status"] == "OPEN"
    _quote(tracker, symbol, plan.take_profit_2, 3, d)
    trade, pos = _trade(tracker)
    assert pos["allocation_status"] == "CLOSED"
    snap = snapshot(tracker.portfolio, now_ms=NOW + 4000)
    assert snap["equity_usdt"] == pytest.approx(100. + pos["net_pnl_usdt"], abs=1e-6)  # snapshot rounds to 1e-6


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_research_only_survives_a_restart_and_is_not_funded_later(tmp_path, side):
    tracker = _tracker(tmp_path, 100)
    symbol, d, _ = _register(tracker, side, rules=STEP_ONLY)
    _quote(tracker, symbol, 100., 1, d)
    reopened = _tracker(tmp_path, 100)
    reopened.portfolio.sync()
    _quote(reopened, symbol, 100., 2, d)
    reopened.portfolio.sync()
    _, pos = _trade(reopened)
    assert pos["allocation_status"] == RESEARCH_ONLY_STATUS
    assert pos["execution_reason"] == "incomplete_exchange_rules"
    with reopened.store._connect() as conn:
        kinds = [r[0] for r in conn.execute("SELECT kind FROM paper_account_ledger")]
    assert kinds == ["REJECT"]


# --- Đường thu thật: rule từ metadata sàn mang nguồn và mốc biết --------------------------

def test_collector_stamps_rules_when_it_first_sees_the_markets(monkeypatch):
    import data_collector

    market = {"contractSize": 1, "info": {"filters": [
        {"filterType": "PRICE_FILTER", "tickSize": "0.1"},
        {"filterType": "MARKET_LOT_SIZE", "minQty": "0.001", "stepSize": "0.001"},
        {"filterType": "MIN_NOTIONAL", "notional": "5"}]}}
    exchange = type("Ex", (), {"id": "binanceusdm", "markets": {"BTC/USDT:USDT": market},
                               "market": lambda self, s: market})()
    collector = data_collector.DataCollector.__new__(data_collector.DataCollector)
    collector.exchange = exchange
    clock = iter([1_000, 2_000, 3_000])
    monkeypatch.setattr(data_collector.time, "time", lambda: next(clock) / 1000)
    first = collector._market_execution_rules("BTC/USDT:USDT")
    again = collector._market_execution_rules("BTC/USDT:USDT")   # cùng bộ markets: giữ mốc cũ
    assert first["received_ms"] == first["effective_at_ms"] == first["event_ms"] == 1_000
    assert again["received_ms"] == 1_000 and first["source"] == "exchange_metadata"
    exchange.markets = dict(exchange.markets)                     # tải lại: mốc mới
    assert collector._market_execution_rules("BTC/USDT:USDT")["received_ms"] == 2_000
    row = _row(first, decided=1_000)
    row["symbol"] = "BTC/USDT:USDT"
    assert capital_eligibility(ON, row)["eligible"] is True
    assert capital_eligibility(ON, dict(row, signal_decided_at_ms=999))["reasons"] == [
        "exchange_rules_not_known_at_decision"]
