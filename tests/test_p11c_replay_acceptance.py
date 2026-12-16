"""P1.1, điều kiện đạt: dữ liệu tương lai không đổi quyết định cũ, và chi phí
cao hơn trên cùng các lần khớp không làm PnL tốt hơn."""

import copy
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as Obj

import pytest

from config import LEARNING, TRADE_LIFECYCLE
from learning.evaluation.cost_attribution import attribute
from learning.execution.replay import POLICY_DEFAULTS, ExecutionScenario, replay_execution
from learning.execution.execution_tape import POSITION_FIELDS, TRADE_FIELDS
from learning.paper_trade_tracker import PaperTradeTracker
from learning.store import LearningStore
from tests.contract_rules import for_contract
from tests.test_execution_replay import INTERVAL, START, bars_fixture, plan_fixture
from tests.test_p05_partial_quantity import NOW, RULES

# --- đường khớp trực tiếp: ba lệnh, lỗ, thắng và hòa sau chốt một phần -------

SIDES = {"AAA/USDT:USDT": "LONG", "BBB/USDT:USDT": "SHORT", "CCC/USDT:USDT": "LONG"}
STEPS = [
    {"AAA/USDT:USDT": 99.99, "BBB/USDT:USDT": 100.00, "CCC/USDT:USDT": 99.99},   # ba lệnh vào
    {"AAA/USDT:USDT": 100.05, "BBB/USDT:USDT": 99.95, "CCC/USDT:USDT": 100.25},  # C chốt một phần
    {"AAA/USDT:USDT": 99.70, "BBB/USDT:USDT": 99.60, "CCC/USDT:USDT": 100.10},   # A gap qua SL, B TP2
    {"CCC/USDT:USDT": 99.99},                                                   # C về hòa vốn
]


def _tracker(path, fee=5., slip=2.):
    return PaperTradeTracker(
        LearningStore(str(Path(path) / "paper.db")),
        policy=replace(TRADE_LIFECYCLE, partial_tp_fraction=0.5),
        learning_config=replace(LEARNING, fee_bps_per_side=fee, slippage_bps_per_side=slip,
                                funding_bps_per_8h=1.))


def _register(tracker):
    signals, universe = [], {}
    for symbol, side in SIDES.items():
        d = 1 if side == "LONG" else -1
        lo, hi = (99.9375, 100.025) if d == 1 else (99.975, 100.0625)
        plan = Obj(side=side, entry=100., entry_low=lo, entry_high=hi, stop_loss=100 - .2 * d,
                   take_profit=100 + .24 * d, take_profit_2=100 + .384 * d, risk_reward=1.2,
                   basis="synthetic")
        signals.append(Obj(symbol=symbol, ripple_confirmed=True, confluence_factors=[],
                           trade_plan=plan))
        universe[symbol] = Obj(execution_rules=for_contract(RULES, symbol), max_leverage=20, ohlcv={})
    tracker.register_scalp_setups(exchange="binance", scalp_signals=signals, universe=universe,
                                  ta_by_symbol={s: Obj(as_of_ms=NOW) for s in SIDES}, now_ms=NOW)


def _step(tracker, index):
    stamp = NOW + (index + 1) * 1000
    quotes = {symbol: dict(event_ms=stamp, received_ms=stamp, update_id=index + 1,
                           bid=bid, ask=round(bid + .01, 6), bid_qty=1000., ask_qty=1000.)
              for symbol, bid in STEPS[index].items()}
    tracker.update_with_live_prices(quotes, now_ms=stamp)


def _run(path, steps=len(STEPS), **costs):
    tracker = _tracker(path, **costs)
    _register(tracker)
    for index in range(steps):
        _step(tracker, index)
    tracker.portfolio.sync()
    return tracker


def _state(tracker):
    """Mọi quyết định đã ghi: lệnh, vị thế, sự kiện và sổ tiền."""
    with tracker.store._connect() as conn:
        rows = lambda sql: [tuple(r) for r in conn.execute(sql)]
        return {
            "trades": rows(f"SELECT {','.join(TRADE_FIELDS)} FROM paper_trades ORDER BY paper_trade_id"),
            "positions": rows(f"SELECT {','.join(POSITION_FIELDS)} FROM paper_portfolio_positions "
                              "ORDER BY paper_trade_id"),
            "events": rows("SELECT paper_trade_id, event_type, event_time_ms, price, r_multiple "
                           "FROM paper_trade_events ORDER BY event_id"),
            "ledger": rows("SELECT kind, paper_trade_id, amount_usdt, quantity, occurred_at_ms "
                           "FROM paper_account_ledger ORDER BY rowid"),
        }


def test_the_fixture_covers_a_loss_a_win_and_a_breakeven_after_partial(tmp_path):
    with _run(tmp_path).store._connect() as conn:
        statuses = dict(conn.execute("SELECT symbol, status FROM paper_trades"))
        funded = conn.execute("SELECT COUNT(*) FROM paper_portfolio_positions "
                              "WHERE allocation_status='CLOSED'").fetchone()[0]
    assert statuses == {"AAA/USDT:USDT": "SL", "BBB/USDT:USDT": "TP1",
                        "CCC/USDT:USDT": "BREAKEVEN_AFTER_PARTIAL"}
    assert funded == 3


@pytest.mark.parametrize("k", range(1, len(STEPS)))
def test_later_quotes_never_change_earlier_decisions(tmp_path, k):
    """Chạy k bước rồi dừng, so với lần chạy đủ nhưng chụp trạng thái sau bước k."""
    full = _tracker(tmp_path / "full")
    _register(full)
    for index in range(k):
        _step(full, index)
    full.portfolio.sync()   # một partial chỉ được ghi vào sổ tiền ở lần sync kế tiếp
    at_k = _state(full)
    for index in range(k, len(STEPS)):
        _step(full, index)
    prefix = _run(tmp_path / "prefix", steps=k)
    assert _state(prefix) == at_k
    # Sự kiện và sổ tiền chỉ được nối thêm: phần đã ghi trước bước k giữ nguyên.
    later = _state(full)
    for table in ("events", "ledger"):
        assert later[table][:len(at_k[table])] == at_k[table]


def test_same_quotes_and_config_give_the_same_book(tmp_path):
    assert _state(_run(tmp_path / "a")) == _state(_run(tmp_path / "b"))


def test_higher_costs_on_the_same_fills_never_raise_pnl(tmp_path):
    base = _run(tmp_path / "base", fee=5., slip=2.)
    costly = _run(tmp_path / "costly", fee=10., slip=6.)
    with base.store._connect() as b, costly.store._connect() as c:
        fills_b = dict(b.execute("SELECT paper_trade_id, actual_entry_price FROM paper_trades"))
        fills_c = dict(c.execute("SELECT paper_trade_id, actual_entry_price FROM paper_trades"))
        net_b = dict(b.execute("SELECT paper_trade_id, net_r FROM paper_trades"))
        net_c = dict(c.execute("SELECT paper_trade_id, net_r FROM paper_trades"))
        report = attribute(b, c)
    assert fills_b == fills_c                      # cùng các lần khớp
    for trade_id in net_b:
        assert net_c[trade_id] < net_b[trade_id]   # theo R, từng lệnh
    parts = report["parts_usdt"]
    assert parts["fill_price"] == pytest.approx(0.0, abs=1e-9)
    assert parts["cost_at_fixed_quantity"] < 0
    assert report["unexplained_usdt"] == pytest.approx(0.0, abs=1e-9)
    assert report["positions"] == {"common": 3, "only_in_base": 0, "only_in_variant": 0}


def test_attribution_reports_sizing_and_selection_apart(tmp_path):
    base = _run(tmp_path / "base")
    costly = _run(tmp_path / "costly", fee=10., slip=6.)
    with base.store._connect() as b, costly.store._connect() as c:
        # Lệnh A chỉ được cấp vốn ở lần gốc: phần của nó thành "selection".
        lost = c.execute("SELECT paper_trade_id FROM paper_trades WHERE symbol='AAA/USDT:USDT'").fetchone()[0]
        c.execute("UPDATE paper_portfolio_positions SET allocation_status='BLOCKED_PORTFOLIO_RISK' "
                  "WHERE paper_trade_id=?", (lost,))
        report = attribute(b, c)
        loss = b.execute("SELECT net_pnl_usdt FROM paper_portfolio_positions WHERE paper_trade_id=?",
                         (lost,)).fetchone()[0]
    assert loss < 0
    assert report["parts_usdt"]["selection_only_in_base"] == pytest.approx(-loss)
    assert report["positions"]["only_in_base"] == 1
    assert report["unexplained_usdt"] == pytest.approx(0.0, abs=1e-9)


# --- phát lại theo nến --------------------------------------------------------

POLICY = {**POLICY_DEFAULTS, "partial_tp_fraction": 0.0, "break_even_trigger_r": 0.0}


def _bar_paths():
    win = bars_fixture()
    gap = copy.deepcopy(win)
    gap[2].update(open=95, high=96, low=94, close=95)
    flat = copy.deepcopy(win)
    for bar in flat[2:]:
        bar.update(open=100.6, high=101, low=100.2, close=100.7)
    return {"win": win, "gap": gap, "expired": flat}


@pytest.mark.parametrize("path", ["win", "gap", "expired"])
@pytest.mark.parametrize("field,values", [
    ("fee_bps_per_side", (0., 4., 8., 20.)),
    ("slippage_bps", (0., 2., 5., 20., 100.)),
    ("spread_multiplier", (1., 2., 5.)),
    ("impact_bps_at_cap", (0., 2., 20.)),
    ("funding_bps_per_8h", (0., 1., 10.)),
])
def test_replay_money_never_improves_with_higher_costs(path, field, values):
    bars = _bar_paths()[path]
    outcomes = [replay_execution(plan_fixture(), bars, POLICY,
                                 replace(ExecutionScenario(), **{field: value}),
                                 now_ms=START + 4 * INTERVAL) for value in values]
    pnl = [row["net_pnl_usdt"] for row in outcomes]
    utility = [row["utility_r"] for row in outcomes]
    assert all(later <= earlier + 1e-12 for earlier, later in zip(pnl, pnl[1:]))
    assert all(later <= earlier + 1e-12 for earlier, later in zip(utility, utility[1:]))


def test_r_on_the_simulated_fill_is_not_a_cost_comparison_metric():
    """Ghi nhận: chia cho rủi ro của giá khớp làm R lỗ gap trông nhỏ hơn khi trượt giá lớn hơn.

    So sánh kịch bản chi phí phải dùng ``utility_r`` hoặc ``net_pnl_usdt``.
    """
    bars = _bar_paths()["gap"]
    low, high = (replay_execution(plan_fixture(), bars, POLICY,
                                  replace(ExecutionScenario(), slippage_bps=value),
                                  now_ms=START + 4 * INTERVAL) for value in (2., 100.))
    assert high["net_pnl_usdt"] < low["net_pnl_usdt"]
    assert high["net_r_after_fill"] > low["net_r_after_fill"]


@pytest.mark.parametrize("now_bars", [1, 2, 3])
def test_replay_ignores_bars_after_its_clock(now_bars):
    bars = _bar_paths()["win"]
    now = START + now_bars * INTERVAL
    seen = replay_execution(plan_fixture(), bars[:now_bars], POLICY, ExecutionScenario(), now_ms=now)
    extra = copy.deepcopy(bars) + [{**bars[-1], "event_time_ms": START + 9 * INTERVAL, "open": 50,
                                    "high": 200, "low": 1, "close": 50}]
    assert replay_execution(plan_fixture(), extra, POLICY, ExecutionScenario(), now_ms=now) == seen
