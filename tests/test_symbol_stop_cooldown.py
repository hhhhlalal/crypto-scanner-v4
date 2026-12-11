"""A coin that just hit its stop is not funded again for a while."""
from dataclasses import replace

import pytest

from config import PAPER_PORTFOLIO
from learning._portfolio_risk_gates import symbol_stop_cooldown_gate
import test_single_entry_execution as fixtures

HOUR = 3600_000


@pytest.fixture
def fx():
    case = fixtures.SingleEntryExecutionTests(); case.setUp()
    case.tracker.portfolio.config = replace(
        case.account, correlation_limit_enabled=False, symbol_stop_cooldown_hours=2.0)
    try:
        yield case
    finally:
        case.doCleanups()


def _quote(fx, symbol, price, offset):
    return {symbol: {'bid': price, 'ask': price, 'event_ms': fx.stamp + offset,
                     'update_id': offset, 'source': 'book_ws'}}


def _stop_out_btc(fx):
    assert fx.tick(100)['portfolio']['opened'] == 1
    assert fx.tick(98, offset=2)['exited'] == 1
    with fx.store._connect() as conn:
        return dict(conn.execute(
            "SELECT tracker_exit_status, closed_at_ms FROM paper_portfolio_positions").fetchone())


def _register(fx, symbol, stamp):
    fx.tracker.register_scalp_setups(
        exchange='binance', scalp_signals=[replace(fx.signal, symbol=symbol)], now_ms=stamp)


def _statuses(fx, symbol):
    with fx.store._connect() as conn:
        return [r[0] for r in conn.execute(
            "SELECT allocation_status FROM paper_portfolio_positions WHERE symbol=? "
            "ORDER BY created_at_ms, rowid", (symbol,))]


def test_default_is_two_hours():
    assert PAPER_PORTFOLIO.symbol_stop_cooldown_hours == 2.0


def test_same_coin_blocked_inside_window_other_coin_funded(fx):
    closed = _stop_out_btc(fx)
    assert closed['tracker_exit_status'] in ('SL', 'SL_CONSERVATIVE')
    t = fx.stamp + 10_000
    _register(fx, 'BTC/USDT', t)
    _register(fx, 'ETH/USDT', t)
    fx.tracker.update_with_live_prices(
        {**_quote(fx, 'BTC/USDT', 100, 10_001), **_quote(fx, 'ETH/USDT', 100, 10_001)},
        now_ms=t + 1)
    assert _statuses(fx, 'BTC/USDT')[-1] == 'BLOCKED_SYMBOL_COOLDOWN'
    assert _statuses(fx, 'ETH/USDT') == ['OPEN']
    with fx.store._connect() as conn:
        event = conn.execute(
            "SELECT event_type FROM paper_trade_events "
            "WHERE event_type='POSITION_BLOCKED_SYMBOL_COOLDOWN'").fetchone()
    assert event is not None


def test_gate_reads_only_the_past_and_expires(fx):
    closed = _stop_out_btc(fx)
    stop_ms = int(closed['closed_at_ms'])
    portfolio = fx.tracker.portfolio
    with fx.store._connect() as conn:
        before = symbol_stop_cooldown_gate(portfolio, conn, 'BTC/USDT:USDT', stop_ms - 1)
        inside = symbol_stop_cooldown_gate(portfolio, conn, 'BTC/USDT:USDT', stop_ms + HOUR)
        after = symbol_stop_cooldown_gate(portfolio, conn, 'BTC/USDT', stop_ms + 2 * HOUR + 1)
    assert before['allowed'] and not inside['allowed'] and after['allowed']
    assert inside['cooldown_until_ms'] == stop_ms + 2 * HOUR


def test_zero_hours_turns_it_off(fx):
    closed = _stop_out_btc(fx)
    portfolio = fx.tracker.portfolio
    portfolio.config = replace(portfolio.config, symbol_stop_cooldown_hours=0.0)
    with fx.store._connect() as conn:
        gate = symbol_stop_cooldown_gate(portfolio, conn, 'BTC/USDT', int(closed['closed_at_ms']) + 1)
    assert gate == {**gate, 'allowed': True, 'status': 'DISABLED'}
