"""Mục 9: SHORT gần nhau, return đồng bộ và phân bổ tiền PAPER thực sự."""

from types import SimpleNamespace

import pandas as pd
import pytest

from tests.contract_rules import for_contract
from tests.test_p05_partial_quantity import NOW, RULES, _tracker


HOUR = 3_600_000


def _open_short(tracker, number, *, history=0, gap=False, inverse=False):
    symbol = f"COIN{number}/USDT:USDT"
    if history:
        # One extra not-yet-closed candle must never fix a shortage.
        offsets = [i for i in range(-history, 1) if not gap or i != -12]
        index = pd.to_datetime(
            [NOW // HOUR * HOUR + i * HOUR for i in offsets], unit="ms", utc=True
        )
        prices = [100 + (-1 if inverse else 1) * (i % 3) for i in offsets]
        frame = pd.DataFrame(dict(open=prices, high=prices, low=prices, close=prices, volume=100), index=index)
        tracker.store.append_bars("binance", symbol, "1h", frame)
    plan = SimpleNamespace(
        side="SHORT", entry=100., entry_low=99.975, entry_high=100.0625,
        stop_loss=100.2, take_profit=99.76, take_profit_2=99.616,
        risk_reward=1.2, basis="synthetic",
    )
    signal = SimpleNamespace(symbol=symbol, ripple_confirmed=True, confluence_factors=[], trade_plan=plan)
    bundle = SimpleNamespace(execution_rules=for_contract(RULES, symbol), max_leverage=20, ohlcv={})
    stamp = NOW + 100 * number
    tracker.register_scalp_setups(
        exchange="binance", scalp_signals=[signal], universe={symbol: bundle},
        ta_by_symbol={symbol: SimpleNamespace(as_of_ms=NOW)}, now_ms=stamp,
    )
    stamp += 1
    quote = dict(event_ms=stamp, received_ms=stamp, update_id=number,
                 bid=100., ask=100.01, bid_qty=1000., ask_qty=1000.)
    tracker.update_with_live_prices({symbol: quote}, now_ms=stamp)
    with tracker.store._connect() as conn:
        return dict(conn.execute(
            "SELECT t.status, p.* FROM paper_trades t JOIN paper_portfolio_positions p "
            "USING (paper_trade_id) WHERE t.symbol=?", (symbol,),
        ).fetchone())


def test_six_short_entries_without_history_only_fund_first_three(tmp_path):
    tracker = _tracker(tmp_path, .5)
    rows = [_open_short(tracker, i) for i in range(1, 7)]
    assert all(row["status"] == "OPEN" for row in rows)
    assert [row["risk_gate_status"] for row in rows] == (
        ["PASSED_EMPTY", "FALLBACK_SAME_SIDE", "FALLBACK_SAME_SIDE"] + ["BLOCKED_CORRELATION"] * 3
    )
    assert [row["allocation_status"] for row in rows] == ["OPEN"] * 3 + ["BLOCKED_CORRELATION"] * 3
    assert all(not row["notional_usdt"] for row in rows[3:])


@pytest.mark.parametrize("history,gap,expected", [
    (24, False, "BLOCKED_CORRELATION"),  # 23 one-hour returns
    (26, True, "BLOCKED_CORRELATION"),   # 23 one-hour returns + one invalid 2h jump
    (25, False, "PASSED_CORRELATION"),   # 24 one-hour returns, inverse candidate
    (27, True, "PASSED_CORRELATION"),    # 24 valid returns even after removing the gap
])
def test_only_synchronized_hourly_returns_count_towards_the_minimum(tmp_path, history, gap, expected):
    tracker = _tracker(tmp_path, .5)
    for i in range(1, 4):
        assert _open_short(tracker, i, history=27)["allocation_status"] == "OPEN"
    fourth = _open_short(tracker, 4, history=history, gap=gap, inverse=True)
    assert fourth["status"] == "OPEN"
    assert fourth["risk_gate_status"] == expected
    assert fourth["allocation_status"] == ("OPEN" if expected == "PASSED_CORRELATION" else expected)
