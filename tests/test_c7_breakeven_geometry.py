"""Case C7: entry price, costs and the exit path set the scalp breakeven.

The plan's repro, now with valid exchange rules (step 0.1, min notional 5) and
enough quote size, so the data gates stay as strict as they are. LONG plans in
at 100, SL 99.80, TP1 100.24, TP2 100.384; half closes at TP1, the rest goes back
to the fill (B) or on to TP2 (W). Fee 5 bps and slippage 2 bps per side, plus
6 or 12 bps for the round trip. Results are % of position notional.

These figures are the economics of the fixed geometry, not a defect: they are
locked so a later change to fills, costs or partial exits shows up here.
"""

from tests.contract_rules import for_contract, known_rule
from dataclasses import replace
from types import SimpleNamespace as Obj

import pytest

from config import LEARNING, TRADE_LIFECYCLE
from learning.paper_trade_tracker import PaperTradeTracker
from learning.store import LearningStore

RULES = known_rule(contract_size=1, quantity_step=.1, min_quantity=.1, price_tick=.001, min_notional=5.)
NOW = 1_900_000_000_000 // 900000 * 900000


def _net_pct(tmp_path, side, fill, extra, path):
    db = LearningStore(str(tmp_path / f"{side}-{fill}-{extra}-{path}.db"))
    tracker = PaperTradeTracker(
        db, policy=replace(TRADE_LIFECYCLE, partial_tp_fraction=.5),
        learning_config=replace(LEARNING, fee_bps_per_side=5., slippage_bps_per_side=2. + extra / 2,
                                funding_bps_per_8h=1.))
    d = 1 if side == "LONG" else -1
    lo, hi = (99.9375, 100.025) if d == 1 else (99.975, 100.0625)
    stop, tp1, tp2 = 100 - .2 * d, 100 + .24 * d, 100 + .384 * d
    plan = Obj(side=side, entry=100., entry_low=lo, entry_high=hi, stop_loss=stop,
               take_profit=tp1, take_profit_2=tp2, risk_reward=1.2, basis="synthetic")
    symbol = "AAA/USDT:USDT"
    tracker.register_scalp_setups(
        exchange="binance", now_ms=NOW,
        scalp_signals=[Obj(symbol=symbol, ripple_confirmed=True, confluence_factors=[], trade_plan=plan)],
        universe={symbol: Obj(execution_rules=for_contract(RULES, symbol), max_leverage=20, ohlcv={})},
        ta_by_symbol={symbol: Obj(as_of_ms=NOW)})
    prices = [fill, stop] if path == "sl" else [fill, tp1, fill if path == "be" else tp2]
    for step, price in enumerate(prices, 1):
        bid = price - .01 if (step == 1) == (d == 1) else price
        stamp = NOW + step * 1000
        tracker.update_with_live_prices({symbol: dict(
            event_ms=stamp, received_ms=stamp, update_id=step, bid=round(bid, 6),
            ask=round(bid + .01, 6), ask_qty=1000., bid_qty=1000.)}, now_ms=stamp)
    with db._connect() as conn:
        status, notional, pnl = conn.execute(
            "SELECT allocation_status, notional_usdt, net_pnl_usdt FROM paper_portfolio_positions").fetchone()
    assert status == "CLOSED"
    return 100 * pnl / notional


def breakeven_tp1_rate(loss, back_to_fill, win, q=.5):
    """p at which E = (1-p) L + p [(1-q) B + q W] is zero."""
    return -loss / ((1 - q) * back_to_fill + q * win - loss)


# side, fill, extra round-trip bps -> L, B, W (% of notional), from the plan's table
TABLE = [
    ("LONG", 99.94, 0, -0.2800, 0.0100, 0.2320),
    ("LONG", 100.00, 0, -0.3399, -0.0201, 0.1718),
    ("LONG", 100.02, 0, -0.3598, -0.0301, 0.1517),
    ("LONG", 100.00, 6, -0.3998, -0.0801, 0.1117),
    ("LONG", 100.00, 12, -0.4597, -0.1402, 0.0516),
    ("SHORT", 100.06, 0, -0.2800, 0.0100, 0.2320),
    ("SHORT", 100.00, 0, -0.3401, -0.0199, 0.1722),
    ("SHORT", 99.98, 0, -0.3602, -0.0299, 0.1523),
    ("SHORT", 100.00, 6, -0.4002, -0.0799, 0.1123),
    ("SHORT", 100.00, 12, -0.4603, -0.1398, 0.0524),
]


@pytest.mark.parametrize("side,fill,extra,loss,back,win", TABLE)
def test_c7_paths_match_the_plan_table(tmp_path, side, fill, extra, loss, back, win):
    got = [_net_pct(tmp_path, side, fill, extra, path) for path in ("sl", "be", "tp2")]
    assert got == pytest.approx([loss, back, win], abs=2e-4)


def test_c7_breakeven_rates_and_conclusions():
    rates = {(side, fill, extra): breakeven_tp1_rate(loss, back, win)
             for side, fill, extra, loss, back, win in TABLE}
    assert rates[("LONG", 99.94, 0)] == pytest.approx(0.6983, abs=2e-4)
    assert rates[("LONG", 100.00, 0)] == pytest.approx(0.8175, abs=2e-4)
    assert rates[("LONG", 100.00, 6)] == pytest.approx(0.9620, abs=2e-4)
    # With 12 bps more per round trip no TP1 rate below 100% breaks even.
    assert rates[("LONG", 100.00, 12)] > 1 and rates[("SHORT", 100.00, 12)] > 1
    # At a fill of 100, taking half at TP1 and returning to the fill still loses.
    long_100 = next(row for row in TABLE if row[:3] == ("LONG", 100.00, 0))
    assert long_100[4] < 0
    # 75% to TP1 and half of those to TP2 is still negative: -0.0281% of notional.
    _, _, _, loss, back, win = long_100
    expected = .25 * loss + .75 * (.5 * back + .5 * win)
    assert expected == pytest.approx(-0.0281, abs=2e-4)
