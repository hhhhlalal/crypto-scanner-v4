"""Offline stream fault injection: timeout/backoff and executable data freshness."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, Mock, patch

from market.live_prices import LivePriceService, get_latest_live_prices, price_snapshot
from scanner.scalp_execution import ScalpExecutionService
from tests.test_p05_partial_quantity import NOW, _tracker, _register, _trade


def test_heartbeat_can_complete_and_retries_are_bounded(tmp_path):
    tracker = _tracker(tmp_path, .5)
    service = LivePriceService(tracker.store, Obj(), event_bus=False)
    service.watched = {"AAAUSDT"}
    stop, delays = asyncio.Event(), []
    ws = Obj(send_json=AsyncMock(), receive=AsyncMock(side_effect=asyncio.TimeoutError))

    @asynccontextmanager
    async def connect(*args, **kwargs):
        yield ws

    async def sleep(stop, delay):
        delays.append(delay)
        if len(delays) == 7:
            stop.set()

    session = Obj(ws_connect=Mock(side_effect=connect))
    with patch.object(service, "_wait", side_effect=sleep):
        asyncio.run(service._stream(stop, session))
    assert 1.5*session.ws_connect.call_args.kwargs["heartbeat"] < ws.receive.await_args.kwargs["timeout"]
    assert delays == [1, 2, 4, 8, 16, 30, 30]
    assert service.mode == "reconnecting" and service.reconnects == 7
    assert service.last_disconnect_ms and service.last_disconnect_phase == "receive"


def test_idle_unsubscribe_is_not_a_reconnect(tmp_path):
    service = LivePriceService(_tracker(tmp_path, .5).store, Obj(), event_bus=False)
    service.watched = {"AAAUSDT"}
    stop = asyncio.Event()
    ws = Obj(receive=AsyncMock(side_effect=asyncio.TimeoutError))

    async def subscribed(message):
        service.watched.clear()
    ws.send_json = subscribed

    @asynccontextmanager
    async def connect(*args, **kwargs):
        yield ws

    async def finish(stop, delay):
        stop.set()

    with patch.object(service, "_wait", side_effect=finish):
        asyncio.run(service._stream(stop, Obj(ws_connect=connect)))
    assert service.reconnects == 0
    ws.receive.assert_not_awaited()


def test_disconnect_invalidates_cached_ws_price_but_not_fresh_rest(tmp_path):
    tracker = _tracker(tmp_path, .5)
    service = LivePriceService(tracker.store, Obj(), event_bus=False)
    health = {"mode": "reconnecting", "last_disconnect_ms": NOW+100}
    q = dict(contract="AAAUSDT", event_ms=NOW, received_ms=NOW+5, price=100., source="mark_ws")
    service.prices.write("binance", [q], health)
    assert not get_latest_live_prices(tracker.store, as_of_ms=NOW+110)
    assert not price_snapshot(tracker.store)[0]
    service.prices.write("binance", [dict(q, event_ms=NOW+105, received_ms=NOW+106,
                                         source="mark_rest")], health)
    assert get_latest_live_prices(tracker.store, as_of_ms=NOW+110)["AAAUSDT"]["source"] == "mark_rest"


def test_pre_disconnect_book_cannot_fill_even_after_reconnect(tmp_path):
    tracker = _tracker(tmp_path, .5)
    _register(tracker, "LONG")
    service = ScalpExecutionService(tracker.store, Obj(), tracker=tracker, event_bus=False)
    service.watched = {"AAAUSDT"}
    book = dict(e="bookTicker", s="AAAUSDT", E=NOW+1000, u=1,
                b="99.99", a="100", B="1000", A="1000")
    with patch("scanner.scalp_execution.now_ms", return_value=NOW+1000), \
         patch("learning.tracking.live_matching._now_ms", return_value=NOW+1010):
        asyncio.run(service.accept(book))
        old = service.queue.get_nowait()
        service.reconnects += 1  # new socket, same symbol
        service._match_batch([old])
        assert _trade(tracker)[0]["fill_time_ms"] is None
        asyncio.run(service.accept(dict(book, u=2, E=NOW+1001)))
        service._match_batch([service.queue.get_nowait()])
        assert _trade(tracker)[0]["fill_time_ms"] == NOW+1001
