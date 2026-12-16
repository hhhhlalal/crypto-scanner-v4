"""Display-only focus symbols must not consume the ordered execution queue."""
import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import test_single_entry_execution as fixtures

from config import LIVE_PRICES, PAPER_TRACKER
from learning.paper_trade_tracker import PaperTradeTracker
from learning.store import LearningStore
from market.live_prices import PriceStore, now_ms
from scanner.scalp_execution import ScalpExecutionService


@pytest.fixture
def tracker_fixture():
    item = fixtures.SingleEntryExecutionTests()
    item.setUp()
    try:
        item.store.set_metadata('user_focus_symbols', json.dumps(['BTC/USDT', 'SOL/USDT', 'PAXG/USDT']))
        signal = replace(item.signal, symbol='ETH/USDT')
        item.tracker.register_scalp_setups(
            exchange='binance', scalp_signals=[signal], now_ms=item.stamp + 10,
        )
        assert item.tick(100, offset=20)['filled'] == 1
        yield item
    finally:
        item.doCleanups()


def test_execution_watchlist_preserves_active_plans_and_open_exposure_priority(tracker_fixture):
    prices = PriceStore(tracker_fixture.store)
    assert prices.watchlist('binance', extra_symbols=['XRP/USDT']) == {
        'BTCUSDT', 'ETHUSDT', 'SOLUSDT', 'PAXGUSDT', 'XRPUSDT',
    }
    assert prices.watchlist('binance', extra_symbols=['XRP/USDT'], for_execution=True) == {
        'BTCUSDT', 'ETHUSDT',
    }
    assert prices.watchlist('binance', limit=1, for_execution=True) == {'BTCUSDT'}


@pytest.mark.parametrize(('strategy', 'confirmation', 'model', 'status', 'eligible'), [
    ('WAVE', 1, None, 'WAIT_ENTRY', False),
    ('WAVE', 1, None, 'OPEN', False),
    ('WAVE', 2, None, 'WAIT_ENTRY', False),
    ('WAVE', 0, None, 'WAIT_ENTRY', True),
    ('WAVE', 0, None, 'OPEN', True),
    ('WAVE', 1, 'bid-ask-single-entry-v1', 'WAIT_ENTRY', True),
    ('WAVE', 1, 'bid-ask-single-entry-v1', 'OPEN', True),
    ('SCALP', 0, 'bid-ask-single-entry-v1', 'WAIT_ENTRY', True),
])
def test_execution_watchlist_matches_the_candle_confirmation_guard(
    tracker_fixture, strategy, confirmation, model, status, eligible,
):
    item = tracker_fixture
    with item.store._connect() as connection:
        connection.execute('''UPDATE paper_trades SET strategy_type=?,
            require_retest_confirmation=?, execution_model=?, status=?, fill_time_ms=?
            WHERE symbol='ETH/USDT' ''',
            (strategy, confirmation, model, status, item.stamp + 30 if status == 'OPEN' else None))
    prices = PriceStore(item.store)
    assert prices.watchlist('binance', extra_symbols=['XRP/USDT']) == {
        'BTCUSDT', 'ETHUSDT', 'SOLUSDT', 'PAXGUSDT', 'XRPUSDT',
    }
    expected = {'BTCUSDT', 'ETHUSDT'} if eligible else {'BTCUSDT'}
    assert prices.watchlist('binance', extra_symbols=['XRP/USDT'], for_execution=True) == expected
    first = 'ETHUSDT' if eligible and status == 'OPEN' else 'BTCUSDT'
    assert prices.watchlist('binance', limit=1, for_execution=True) == {first}


@pytest.mark.parametrize('with_active_plans', [True, False])
def test_execution_worker_excludes_display_focus_and_keeps_active_plans(
    tracker_fixture, tmp_path, with_active_plans,
):
    async def check():
        if with_active_plans:
            store, tracker = tracker_fixture.store, tracker_fixture.tracker
        else:
            store = LearningStore(str(tmp_path / 'empty.db'))
            tracker = PaperTradeTracker(store, PAPER_TRACKER)
        store.set_metadata('user_focus_symbols', json.dumps([
            'BTC/USDT', 'ETH/USDT', 'SOL/USDT', 'PAXG/USDT',
        ]))
        service = ScalpExecutionService(
            store, SimpleNamespace(), tracker=tracker,
            config=replace(LIVE_PRICES, enabled=True),
            exchange=SimpleNamespace(exchange_id='binance', testnet=False),
            focus_symbols=['XRP/USDT'],
        )
        assert service.prices.watchlist('binance', extra_symbols=service.focus_symbols) == {
            'BTCUSDT', 'ETHUSDT', 'SOLUSDT', 'PAXGUSDT', 'XRPUSDT',
        }
        stop = asyncio.Event()

        async def stream_wait(_stop, _session):
            await _stop.wait()

        async def finish(_stop, _seconds):
            _stop.set()

        with patch.object(service, '_stream', new=AsyncMock(side_effect=stream_wait)), \
                patch.object(service, '_wait', new=AsyncMock(side_effect=finish)), \
                patch.object(service, '_start_tape'):
            await service.run(stop)
        assert service.watched == ({'BTCUSDT', 'ETHUSDT'} if with_active_plans else set())
        await service.accept({
            'e': 'bookTicker', 's': 'SOLUSDT', 'E': now_ms(), 'u': 1,
            'b': '100', 'a': '100.01', 'B': '1', 'A': '1',
        })
        assert service.queue.empty()
        assert service.rejected == 0
        assert service.metrics()['backpressure'] == 0

    asyncio.run(check())
