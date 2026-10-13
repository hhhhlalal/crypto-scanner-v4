"""Isolated checks for the P9 portfolio replay checkpoint."""
import copy
import json
import sqlite3

import pytest

from learning.economic_portfolio import replay_portfolios

STAMP = 1_900_000_000_000


def setup(symbol='BTC/USDT', offset=0, method='baseline'):
    return {'kind': 'setup', 'received_ms': STAMP + offset, 'event_ms': STAMP + offset,
            'symbol': symbol, 'exchange': 'binance', 'confirmed': True,
            'method': method, 'regime': 'RANGE',
            'plan': {'side': 'LONG', 'entry': 100, 'stop_loss': 99,
                     'take_profit': 102, 'risk_reward': 2,
                     'entry_low': 99.9, 'entry_high': 100.1},
            'metadata': {'observed_at_ms': STAMP + offset, 'source': 'fixture',
                         'max_leverage': 20, 'execution_rules': {'quantity_step': .001},
                         'spread_bps': 1, 'bid_depth_notional': 1_000_000,
                         'ask_depth_notional': 1_000_000, 'funding_rate': 0,
                         'funding_interval_hours': 8}}


def quote(price, offset, symbol='BTC/USDT'):
    return {'kind': 'quote', 'received_ms': STAMP + offset, 'event_ms': STAMP + offset,
            'symbol': symbol, 'exchange': 'binance', 'source': 'book_ws',
            'bid': price, 'ask': price, 'bid_qty': 100_000, 'ask_qty': 100_000,
            'update_id': offset}


def contract(events):
    return {'as_of_ms': events[-1]['received_ms'], 'source': 'synthetic_fixture',
            'scope': 'isolated-regression',
            'configs': {'portfolio': {'initial_balance_usdt': 100,
                                      'max_margin_per_trade_pct': 100,
                                      'correlation_limit_enabled': False,
                                      'circuit_breakers_enabled': False},
                        'learning': {'funding_bps_per_8h': 0}},
            'stress': {'latency_ms': 0, 'depth_multiplier': 1}}


def replay(tmp_path, events, *, candidate=None, name='run', locked=None):
    return replay_portfolios(events, output_directory=tmp_path / name,
                             baseline={}, candidate=candidate or {},
                             contract=locked or contract(events))


def test_independent_funded_ledgers_deterministic_cost_stress_and_metadata(tmp_path):
    events = [setup(), quote(100, 1), quote(102, 2)]
    untouched = copy.deepcopy(events)
    report = replay(tmp_path, events)
    again = replay(tmp_path, events, name='repeat')
    assert events == untouched
    assert report == again
    base = report['branches']['baseline']
    assert base == report['branches']['candidate']
    assert base['metrics']['funded_fills'] == base['metrics']['closed_positions'] == 1
    assert base['metrics']['net_pnl_usdt'] == pytest.approx(base['ledger'][0]['net_pnl_usdt'])
    assert base['metrics']['profit_factor'] is None
    assert base['metrics']['cvar_95_pct'] is None
    assert 'synthetic_source' in report['coverage']['blocking_reasons']
    assert report['auto_promote'] is False
    assert report['paired_blocks'][0]['baseline_settlements'] == 1
    stressed = [item['branches']['baseline']['metrics']['net_pnl_usdt'] for item in report['stress']]
    assert base['metrics']['net_pnl_usdt'] > stressed[0] > stressed[1]
    with sqlite3.connect(tmp_path / 'run' / 'base' / 'baseline' / 'ledger.db') as conn:
        row = conn.execute('''SELECT max_leverage_at_signal, funding_rate, funding_interval_hours,
            exchange_rules_json, bid_depth_notional_at_signal FROM paper_trades''').fetchone()
    assert row[:3] == (20, 0, 8)
    assert json.loads(row[3]) == {'quantity_step': .001}
    assert row[4] == 10_000_000  # executable quote depth replaces the captured signal depth


def test_candidate_admission_releases_capital_for_different_opportunities(tmp_path):
    events = [setup(method='skip'), quote(100, 1),
              setup('ETH/USDT', 2, 'keep'), quote(100, 3), quote(100, 4, 'ETH/USDT'),
              quote(98, 5), quote(102, 6, 'ETH/USDT'),
              setup('SOL/USDT', 7, 'keep'), quote(100, 8, 'SOL/USDT'), quote(102, 9, 'SOL/USDT')]
    locked = contract(events)
    locked['configs']['portfolio'].update(max_total_open_risk_pct=1, max_same_side_open_risk_pct=1)
    report = replay(tmp_path, events, candidate={'allowed_method': ['keep']}, locked=locked)
    baseline, candidate = (report['branches'][name] for name in ('baseline', 'candidate'))
    base_eth = next(row for row in baseline['ledger'] if row['symbol'] == 'ETH/USDT')
    candidate_eth = next(row for row in candidate['ledger'] if row['symbol'] == 'ETH/USDT')
    assert base_eth['allocation_status'] != 'CLOSED'
    assert candidate_eth['allocation_status'] == 'CLOSED'
    assert candidate['metrics']['net_pnl_usdt'] > baseline['metrics']['net_pnl_usdt']
    assert candidate['rejections']['filtered_method'] == 1


def test_partial_tp_retains_margin_until_runtime_terminal_settlement(tmp_path):
    initial = setup()
    initial['plan'].update(take_profit=101, take_profit_2=103)
    events = [initial, quote(100, 1), quote(101.5, 2), quote(100, 3)]
    branch = replay(tmp_path, events)['branches']['baseline']
    curve = branch['equity_curve']
    assert curve[1]['reserved_margin_usdt'] > 0
    assert curve[2]['reserved_margin_usdt'] == curve[1]['reserved_margin_usdt']
    assert curve[3]['reserved_margin_usdt'] == 0
    assert branch['virtual_outcomes'][0]['partial_time_ms'] == STAMP + 2
    assert branch['ledger'][0]['allocation_status'] == 'CLOSED'


def test_stale_open_exposure_blocks_new_funding_and_missing_context_is_explicit(tmp_path):
    events = [setup(), quote(100, 1), setup('ETH/USDT', 5001), quote(100, 5002, 'ETH/USDT')]
    events[2]['metadata'].pop('execution_rules')
    report = replay(tmp_path, events)
    branch = report['branches']['baseline']
    assert branch['metrics']['funded_fills'] == 1
    assert branch['rejections']['missing_or_stale_portfolio_quotes'] == 1
    assert branch['coverage']['missing_metadata']['setup.execution_rules'] == 1
    assert 'unsettled_funded_positions' in branch['coverage']['blocking_reasons']


@pytest.mark.parametrize('change', ['arrival_order', 'future_metadata', 'future_bar', 'capital_override'])
def test_invalid_input_is_rejected_before_creating_any_ledger(tmp_path, change):
    events = [setup(), quote(100, 1)]
    candidate = {}
    if change == 'arrival_order':
        events[1]['received_ms'] = STAMP - 1
    elif change == 'future_metadata':
        events[0]['metadata']['observed_at_ms'] += 1
    elif change == 'future_bar':
        events[0]['history'] = [{'event_time_ms': STAMP, 'open': 100, 'high': 101,
                                'low': 99, 'close': 100, 'volume': 1}]
    else:
        candidate['initial_balance_usdt'] = 1000
    with pytest.raises(ValueError):
        replay(tmp_path, events, candidate=candidate)
    assert not (tmp_path / 'run').exists()


def test_existing_output_is_never_opened_or_changed(tmp_path):
    path = tmp_path / 'existing'
    path.mkdir()
    sentinel = path / 'ledger.db'
    sentinel.write_bytes(b'production-history-sentinel')
    with pytest.raises(FileExistsError):
        replay(tmp_path, [setup(), quote(100, 1)], name='existing')
    assert sentinel.read_bytes() == b'production-history-sentinel'
