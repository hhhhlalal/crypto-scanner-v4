"""Deterministic paper tests. No exchange or running service is needed."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event
from types import SimpleNamespace as Obj
from unittest.mock import patch

import pytest

from learning.tracking.trade_lifecycle import simulate_retest_plan
from market.live_prices import LivePriceService, price_snapshot
from scanner.scalp_execution import ScalpExecutionService
from tests.test_p05_partial_quantity import NOW, _quote, _register, _tracker, _trade


@pytest.mark.parametrize("side,sign", [("LONG", 1), ("SHORT", -1)])
@pytest.mark.parametrize(
    "opening,end,best,worst,status,r,mae,mfe",
    [
        (-2, 0, 8, -7, "SL_CONSERVATIVE", -2, 2, 0),
        (0.3, 0, 8, -7, "SL_CONSERVATIVE", -1, 1, 0.3),
        (4, 0, 8, -0.9, "TP1", 3, 0, 3),
    ],
)
def test_excursions_stop_at_exit_without_changing_stop_first_order(
    side, sign, opening, end, best, worst, status, r, mae, mfe
):
    def bar(t, o, c, h, low):
        prices = [100 + sign * i for i in (o, c, h, low)]
        return dict(event_time_ms=t, open=prices[0], close=prices[1], high=max(prices), low=min(prices))

    plan = dict(
        side=side,
        entry_low=99,
        entry_high=101,
        planned_entry=100,
        stop_loss=100 - sign,
        take_profit_1=100 + 3 * sign,
    )
    policy = Obj(
        require_retest_confirmation=True,
        entry_expiry_bars=1,
        confirmation_max_bars=1,
        partial_tp_r=0,
        partial_tp_fraction=0,
        break_even_trigger_r=0,
        time_stop_bars=8,
        time_stop_min_mfe_r=0,
    )
    path = [bar(0, -0.1, 0, 0.1, -0.2), bar(60_000, opening, end, best, worst)]
    result = simulate_retest_plan(plan, path, interval_ms=60_000, policy=policy)
    assert result["plan_status"] == status and result["plan_r_multiple"] == pytest.approx(r)
    assert result["mae_r"] == pytest.approx(mae)
    assert result["mfe_r"] == pytest.approx(mfe)


@pytest.mark.parametrize("opened", [False, True])
def test_reconnect_during_sqlite_lock_wait_cannot_fill_exit_or_mark(tmp_path, opened):
    tracker = _tracker(tmp_path, 0.5)
    symbol, sign, _ = _register(tracker, "LONG")
    if opened:
        _quote(tracker, symbol, 100.0, 1, sign)
    before = _trade(tracker)
    service = ScalpExecutionService(tracker.store, Obj(), tracker=tracker, event_bus=False)
    service.watched = {"AAAUSDT"}
    stamp = NOW + 1010
    book = dict(
        e="bookTicker",
        s="AAAUSDT",
        E=stamp,
        u=2,
        b="99.0" if opened else "99.99",
        a="99.01" if opened else "100",
        B="1000",
        A="1000",
    )
    with patch("scanner.scalp_execution.now_ms", return_value=stamp):
        asyncio.run(service.accept(book))
    lock_attempted = Event()
    connect = tracker.store._connect

    @contextmanager
    def observe():
        with connect() as conn:
            conn.set_trace_callback(
                lambda sql: lock_attempted.set() if sql == "BEGIN IMMEDIATE" else None
            )
            try:
                yield conn
            finally:
                conn.set_trace_callback(None)

    with (
        ThreadPoolExecutor(max_workers=1) as pool,
        patch("learning.tracking.live_matching._now_ms", return_value=stamp + 1),
        patch.object(tracker.store, "_connect", observe),
        patch.object(service.markouts, "observe", return_value=[]) as seen,
    ):
        with connect() as lock:
            lock.execute("BEGIN IMMEDIATE")
            future = pool.submit(service._match_batch, [service.queue.get_nowait()])
            assert lock_attempted.wait(5)
            service.reconnects += 1
        (sample,) = future.result(timeout=5)
        assert _trade(tracker) == before
        assert sample[4] == 1 and not sample[-1]
        seen.assert_not_called()


@pytest.mark.parametrize("mode", ["disabled", "starting", "idle", "unsupported_market"])
def test_prior_session_ws_mark_is_hidden_when_offline(tmp_path, mode):
    tracker = _tracker(tmp_path, 0.5)
    service = LivePriceService(tracker.store, Obj(), event_bus=False)
    service.prices.write(
        "binance",
        [dict(contract="AAAUSDT", event_ms=NOW, received_ms=NOW + 5, price=100.0, source="mark_ws")],
        {"mode": mode},
    )
    assert not price_snapshot(tracker.store)[0]


def test_new_session_requires_a_new_mark_for_each_contract(tmp_path):
    tracker = _tracker(tmp_path, 0.5)
    service = LivePriceService(tracker.store, Obj(), event_bus=False)

    def q(contract, t):
        return dict(
            contract=contract, event_ms=NOW + t, received_ms=NOW + t, price=100.0, source="mark_ws"
        )

    service.prices.write("binance", [q("AAAUSDT", 1)], {"mode": "streaming"})
    health = {"mode": "streaming", "session_start_ms": NOW + 2}
    service.prices.write("binance", [q("BBBUSDT", 2)], health)
    assert set(price_snapshot(tracker.store)[0]) == {("binance", "BBBUSDT")}
    service.prices.write("binance", [q("AAAUSDT", 3)], health)
    assert set(price_snapshot(tracker.store)[0]) == {("binance", "BBBUSDT"), ("binance", "AAAUSDT")}
