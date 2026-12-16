"""Offline safety regressions: disconnect, replay, capital and retention."""
from dataclasses import replace
from unittest.mock import patch

import pytest

from config.execution import ExecutionConfig
from learning.execution.quotes import executable_quote
from learning.portfolio.equity import equity_state, observe_equity
from learning.portfolio.risk_gates import circuit_breaker_gate
from learning.portfolio.execution import allocate
from learning.tracking.live_matching import update_with_live_prices, universe_mark_map
from learning.paper_trade_tracker import PaperTradeTracker
from learning.scalp_replay import replay_events
import test_single_entry_execution as fixtures


@pytest.fixture
def fx():
    case = fixtures.SingleEntryExecutionTests(); case.setUp()
    case.tracker.portfolio.config = replace(case.account, correlation_limit_enabled=False)
    try:
        yield case
    finally:
        case.doCleanups()


def register(fx, symbol='ETH/USDT', stamp=None):
    fx.tracker.register_scalp_setups(exchange='binance', scalp_signals=[replace(fx.signal, symbol=symbol)],
                                     now_ms=stamp or fx.stamp)


def quote(fx, price=100, offset=10, **extra):
    return dict(bid=price, ask=price+.01, event_ms=fx.stamp+offset, update_id=offset, **extra)


def test_disconnect_blocks_new_entry_then_fresh_quotes_resume(fx):
    first = fx.tick(100)
    assert first['filled'] == 1 and first['portfolio']['opened'] == 1
    register(fx)
    result = update_with_live_prices(fx.tracker, {'ETH/USDT': quote(fx, offset=5000)}, now_ms=fx.stamp+5000)
    assert result['filled'] == 0 and result['blocked_entries'] == 1
    with fx.store._connect() as conn:
        assert conn.execute("SELECT status FROM paper_trades WHERE symbol='ETH/USDT'").fetchone()[0] == 'WAIT_ENTRY'
        assert conn.execute("SELECT COUNT(*) FROM paper_portfolio_positions WHERE allocation_status='OPEN'").fetchone()[0] == 1
    result = update_with_live_prices(fx.tracker, {'ETH/USDT': quote(fx, offset=6000),
                                                 'BTC/USDT': quote(fx, offset=6000)}, now_ms=fx.stamp+6000)
    assert result['filled'] == 1 and result['blocked_entries'] == 0


def test_missing_quotes_do_not_fabricate_exit(fx):
    fx.tick(100)
    assert update_with_live_prices(fx.tracker, {}, now_ms=fx.stamp+100000)['exited'] == 0
    assert fx.tick(98, offset=2, now_offset=100000)['exited'] == 0
    assert fx.row()['status'] == 'OPEN'
    assert fx.tick(98, offset=100001)['exited'] == 1


def test_exit_has_independent_ttl_and_never_uses_expired_quote(fx):
    cfg = ExecutionConfig(quote_max_age_ms=500, exit_quote_max_age_ms=2000)
    old = quote(fx, offset=1)
    assert update_with_live_prices(fx.tracker, {'BTC/USDT': old}, now_ms=fx.stamp+1000,
                                   execution_config=cfg)['filled'] == 0
    fx.tick(100, offset=1100)
    stop = quote(fx, price=98, offset=1200)
    assert update_with_live_prices(fx.tracker, {'BTC/USDT': stop}, now_ms=fx.stamp+3300,
                                   execution_config=cfg)['exited'] == 0
    fresh_stop = quote(fx, price=98, offset=4000)
    assert update_with_live_prices(fx.tracker, {'BTC/USDT': fresh_stop}, now_ms=fx.stamp+5000,
                                   execution_config=cfg)['exited'] == 1


def test_partial_repair_pending_still_obeys_fresh_stop(fx):
    fx.tick(100)
    fx.tick(101.6, offset=2)
    with fx.store._connect() as conn:
        conn.execute("UPDATE paper_trades SET status='DATA_REPAIR_PENDING'")
    assert fx.tick(99.9, offset=3, now_offset=5000)['exited'] == 0
    assert fx.tick(99.9, offset=5001)['exited'] == 1
    assert fx.row()['status'] == 'BREAKEVEN_AFTER_PARTIAL'
    assert fx.row()['gross_r'] > 0


def test_missing_sequence_cannot_reset_cursor_or_update_mark(fx):
    fx.tick(100, offset=100, sequence=10)
    assert fx.tick(98, offset=101, sequence=0)['exited'] == 0
    assert fx.row()['live_execution_sequence'] == 10
    assert fx.row()['live_mark_price'] == 100
    assert fx.tick(98, offset=102, sequence=9)['exited'] == 0
    assert fx.tick(98, offset=103, sequence=11)['exited'] == 1


@pytest.mark.parametrize('field,value', [('event_ms', True), ('event_ms', 123.5),
    ('event_ms', float('inf')), ('update_id', -1), ('update_id', 1.5), ('update_id', True),
    ('bid', True), ('ask', False), ('bid', float('nan'))])
def test_invalid_quote_fields_are_rejected(field, value):
    q = dict(bid=100, ask=101, event_ms=1000, update_id=1); q[field] = value
    assert executable_quote(q, 1000) is None


def test_no_manufactured_time_for_unstamped_universe_price():
    from types import SimpleNamespace
    assert universe_mark_map({'BTC/USDT': SimpleNamespace(mark_price=100)}) == {}


def test_missing_marks_block_allocation_even_with_breaker_disabled(fx):
    fx.tick(100)
    register(fx)
    fx.tracker.portfolio.config = replace(fx.tracker.portfolio.config, circuit_breakers_enabled=False)
    later = fx.stamp + 86400000
    with fx.store._connect() as conn:
        conn.execute("UPDATE paper_trades SET fill_time_ms=?,actual_entry_price=100,status='OPEN' WHERE symbol='ETH/USDT'", (later,))
        trade = conn.execute("SELECT * FROM paper_trades WHERE symbol='ETH/USDT'").fetchone()
        result = allocate(fx.tracker.portfolio, conn, trade, later)
        assert result['status'] == 'blocked_missing_marks'
        position = conn.execute("SELECT * FROM paper_portfolio_positions WHERE paper_trade_id=?", (trade['paper_trade_id'],)).fetchone()
        assert position['allocation_status'] == 'BLOCKED_MISSING_MARKS'
        assert position['quantity'] is None


def test_peak_is_causal_and_historical_inspection_cannot_rewind_breaker(fx):
    fx.tick(100)
    with fx.store._connect() as conn:
        conn.execute("UPDATE paper_trades SET live_mark_price=120,live_mark_time_ms=?", (fx.stamp+100,))
        # An account event at +100 records the peak (R4a: reads alone never do).
        future = observe_equity(fx.tracker.portfolio, conn, fx.stamp+100, prefer_live=True)
        assert future['equity_high_water_mark_usdt'] > 100
        old = equity_state(fx.tracker.portfolio, conn, fx.stamp+1)
        assert old['equity_high_water_mark_usdt'] == 100
        conn.execute("UPDATE paper_accounts SET circuit_breaker_state='BLOCKED',circuit_breaker_updated_at_ms=?", (fx.stamp+100,))
        circuit_breaker_gate(fx.tracker.portfolio, conn, fx.stamp+1, old)
        assert conn.execute('SELECT circuit_breaker_state FROM paper_accounts').fetchone()[0] == 'BLOCKED'
        assert conn.execute('SELECT equity_high_water_mark_usdt FROM paper_accounts').fetchone()[0] == future['equity_high_water_mark_usdt']


def insert_market(conn, symbol, stamp):
    conn.execute("INSERT INTO bars VALUES ('binance',?,'5m',?,100,101,99,100,10,?)", (symbol, stamp, stamp))
    conn.execute("INSERT INTO funding_rates VALUES ('binance',?,?,.0001,100,?)", (symbol, stamp, stamp))
    conn.execute("""INSERT INTO liquidity_snapshots(exchange,symbol,observed_at_ms,mid_price,best_bid,best_ask,
        spread_bps,bid_notional,ask_notional,imbalance,ingested_at_ms) VALUES ('binance',?,?,100,99.9,100.1,20,100,100,0,?)""", (symbol,stamp,stamp))


@pytest.mark.parametrize('status', ['WAIT_ENTRY', 'OPEN', 'PARTIAL_OPEN', 'DATA_REPAIR_PENDING', 'UNKNOWN_STATE'])
def test_retention_protects_active_and_repair_contract_history(fx, status):
    with fx.store._connect() as conn:
        conn.execute('UPDATE paper_trades SET status=?', (status,))
        insert_market(conn, 'BTC/USDT:USDT', fx.stamp-86400000)
        insert_market(conn, 'ETH/USDT', fx.stamp-86400000)
    with patch('learning.storage.schema._now_ms', return_value=fx.stamp+60*86400000):
        result = fx.store.vacuum_old_data(30)
    assert result == dict(paper_trades=0, signal_samples=0, bars=1, funding_rates=1, liquidity_snapshots=1)
    with fx.store._connect() as conn:
        assert conn.execute('SELECT COUNT(*) FROM paper_trades').fetchone()[0] == 1
        for table in ('bars','funding_rates','liquidity_snapshots'):
            assert conn.execute('SELECT symbol FROM '+table).fetchone()[0] == 'BTC/USDT:USDT'


def test_retention_does_not_delete_settled_ledger_or_outcomes(fx):
    fx.tick(100); fx.tick(98, offset=2)
    before = fx.row('paper_portfolio_positions')
    with patch('learning.storage.schema._now_ms', return_value=fx.stamp+60*86400000):
        assert fx.store.vacuum_old_data(30)['paper_trades'] == 0
    assert fx.row('paper_portfolio_positions') == before
    assert fx.row()['status'] == 'SL'


@pytest.mark.parametrize('days', [0,-1,True,1.5])
def test_retention_rejects_unsafe_windows(fx, days):
    with pytest.raises(ValueError): fx.store.vacuum_old_data(days)


def test_initial_capital_reset_is_only_allowed_for_pristine_accounts(tmp_path):
    from learning.store import LearningStore
    tracker = PaperTradeTracker(LearningStore(str(tmp_path/'new.db')))
    account_id = tracker.portfolio.account_id
    with tracker.store._connect() as conn:
        conn.execute('INSERT INTO paper_equity_peaks VALUES (?,1,150)', (account_id,))
        conn.execute("UPDATE paper_accounts SET circuit_breaker_state='BLOCKED',equity_high_water_mark_usdt=150")
    tracker.portfolio.configure_initial_capital(200)
    with tracker.store._connect() as conn:
        assert conn.execute('SELECT COUNT(*) FROM paper_equity_peaks').fetchone()[0] == 0
        assert conn.execute('SELECT equity_high_water_mark_usdt,circuit_breaker_state FROM paper_accounts').fetchone()[:] == (200,'ACTIVE')


def test_capital_reset_refuses_open_history(fx):
    fx.tick(100)
    with pytest.raises(ValueError): fx.tracker.portfolio.configure_initial_capital(500)


@pytest.mark.parametrize('dirty', ['balance', 'peak', 'ledger'])
def test_raw_replay_refuses_account_contamination(tmp_path, dirty):
    from learning.store import LearningStore
    tracker = PaperTradeTracker(LearningStore(str(tmp_path/'replay.db')))
    account_id = tracker.portfolio.account_id
    with tracker.store._connect() as conn:
        if dirty == 'balance': conn.execute('UPDATE paper_accounts SET realized_balance_usdt=200')
        if dirty == 'peak': conn.execute('INSERT INTO paper_equity_peaks VALUES (?,1,150)', (account_id,))
        if dirty == 'ledger':
            # Simulate a legacy database whose trade rows were pruned by Alpha.24.
            conn.execute('PRAGMA foreign_keys=OFF')
            conn.execute("INSERT INTO paper_portfolio_events(account_id,paper_trade_id,event_type,event_time_ms,created_at_ms) VALUES (?,'old','CLOSE',1,1)", (account_id,))
    with pytest.raises(ValueError, match='pristine'):
        replay_events(tracker, [dict(kind='quote', symbol='BTC/USDT', received_ms=1000)])


def test_blocked_entry_and_recovery_are_replay_deterministic(tmp_path):
    import test_execution_tape as tape_fixtures
    from learning.execution.execution_tape import replay_tape
    tf = tape_fixtures.ExecutionTapeTests(); tf.setUp()
    try:
        tf.setup_trade(); tf.tick(100, 1)
        from scanner.scalp_engine import ScalpSignal, ScalpTradePlan, ScalpRSISnapshot
        signal = ScalpSignal(symbol='ETH/USDT', tide='BULLISH', rsi=ScalpRSISnapshot(), ripple_confirmed=True,
             trade_plan=ScalpTradePlan(side='LONG', entry=100, stop_loss=99, take_profit=102, risk_reward=2,
                                      basis='test', entry_low=99.9, entry_high=100.1))
        tf.tracker.register_scalp_setups(exchange='binance', scalp_signals=[signal], now_ms=tf.stamp)
        result = update_with_live_prices(tf.tracker, {'ETH/USDT': dict(bid=100,ask=100.01,event_ms=tf.stamp+5000,update_id=5000)}, now_ms=tf.stamp+5000)
        assert result['blocked_entries'] == 1
        tf.tick(98, 5001)
        tf.tape.close()
        assert replay_tape(tf.tape.path, tmp_path/'repeat.db')['verified']
    finally:
        tf.doCleanups()


def test_pending_label_pins_market_history(fx):
    with fx.store._connect() as conn:
        insert_market(conn, 'ETH/USDT', fx.stamp)
        conn.execute("""INSERT INTO signal_samples(exchange,symbol,timeframe,event_time_ms,strategy_version,
            feature_json,current_price,atr,created_at_ms) VALUES ('binance','ETH/USDT','5m',?,'p2','{}',100,1,?)""", (fx.stamp,fx.stamp))
    with patch('learning.storage.schema._now_ms', return_value=fx.stamp+60*86400000):
        result = fx.store.vacuum_old_data(30)
    assert result['bars'] == 0 and result['funding_rates'] == 0 and result['liquidity_snapshots'] == 0


def test_retention_rolls_back_atomically_on_failure(fx):
    with fx.store._connect() as conn:
        insert_market(conn, 'ETH/USDT', fx.stamp)
        conn.execute("CREATE TRIGGER deny_cleanup BEFORE DELETE ON funding_rates BEGIN SELECT RAISE(ABORT,'fixture'); END")
    import sqlite3
    with patch('learning.storage.schema._now_ms', return_value=fx.stamp+60*86400000):
        with pytest.raises(sqlite3.IntegrityError): fx.store.vacuum_old_data(30)
    with fx.store._connect() as conn:
        assert conn.execute('SELECT COUNT(*) FROM bars').fetchone()[0] == 1


def test_orphan_position_is_not_silently_ignored_by_equity(fx):
    fx.tick(100)
    with fx.store._connect() as conn:
        conn.execute('PRAGMA foreign_keys=OFF')
        conn.execute('DELETE FROM paper_trades')
        eq = equity_state(fx.tracker.portfolio, conn, fx.stamp+2)
    assert eq['missing_marks'] == 1 and eq['orphan_positions'] == 1
    assert eq['risk_equity_usdt'] == 0
    with patch('learning.portfolio.reporting._now_ms', return_value=fx.stamp+2):
        assert fx.tracker.portfolio.snapshot()['equity_data_quality'] == 'degraded'
