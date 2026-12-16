"""Isolated checks for the P9 portfolio replay checkpoint."""
from tests.contract_rules import for_contract, known_rule
import copy
import json
import sqlite3

import pytest

from learning.research.economic_portfolio import replay_portfolios, verify_portfolio_report
from learning.research.cohort import freeze_cohort, load_cohort

STAMP = 1_900_000_000_000
RULES = known_rule(quantity_step=.001, min_quantity=.001, price_tick=.01, contract_size=1)


def test_financial_projection_uses_report_cost_hash_and_normalizes_only_database_path():
    from dataclasses import replace
    from learning.economics.evidence import canonical_hash, cost_fingerprint
    from learning.research.economic_portfolio import (
        COST_SEMANTICS, CONFIGS, current_financial_binding, effective_financial_configs,
    )
    effective = effective_financial_configs()
    before = copy.deepcopy(effective)
    modified = {**CONFIGS, 'learning': replace(CONFIGS['learning'], database_path='isolated-fixture.db')}
    assert effective_financial_configs(modified) == effective
    assert set(effective) == {'portfolio', 'learning', 'execution', 'tracker', 'policy', 'live_prices'}
    assert effective['learning']['database_path'] == 'isolated-ledger'
    binding = current_financial_binding()
    assert binding['config_hash'] == canonical_hash(effective)
    assert binding['cost_hash'] == cost_fingerprint({'effective_configs': effective, 'cost_semantics': COST_SEMANTICS})
    assert effective == before


def setup(symbol='BTC/USDT', offset=0, method='baseline'):
    return {'kind': 'setup', 'received_ms': STAMP + offset, 'event_ms': STAMP + offset,
            'symbol': symbol, 'exchange': 'binance', 'confirmed': True,
            'method': method, 'regime': 'RANGE',
            'plan': {'side': 'LONG', 'entry': 100, 'stop_loss': 99,
                     'take_profit': 102, 'risk_reward': 2,
                     'entry_low': 99.9, 'entry_high': 100.1},
            'metadata': {'observed_at_ms': STAMP + offset, 'source': 'fixture',
                         'max_leverage': 20, 'execution_rules': for_contract(RULES, symbol),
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
    assert base['metrics'] == report['branches']['candidate']['metrics']
    assert base['ledger'] == report['branches']['candidate']['ledger']
    assert base['ledger_provenance']['branch_id'] != report['branches']['candidate']['ledger_provenance']['branch_id']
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
    assert json.loads(row[3]) == for_contract(RULES, 'BTC/USDT')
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


def test_partial_tp_frees_its_margin_share_then_the_rest_at_terminal_settlement(tmp_path):
    # margin-release-v1: before it, the whole margin stayed reserved until the
    # final close. Rollback PAPER_ACCOUNT_RELEASE_MARGIN_ON_PARTIAL=false.
    initial = setup()
    initial['plan'].update(take_profit=101, take_profit_2=103)
    events = [initial, quote(100, 1), quote(101.5, 2), quote(100, 3)]
    branch = replay(tmp_path, events)['branches']['baseline']
    curve = branch['equity_curve']
    assert curve[1]['reserved_margin_usdt'] > 0
    # The configured half is closed at the partial (rounded to the contract step).
    held = curve[2]['reserved_margin_usdt'] / curve[1]['reserved_margin_usdt']
    assert held == pytest.approx(0.5, abs=0.01)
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


def test_locked_manifest_and_report_hash_reject_mutations(tmp_path):
    events = [setup(), quote(100, 1), quote(102, 2)]
    locked = contract(events)
    freeze_cohort(events, locked, tmp_path / 'cohort')
    manifest, stored = load_cohort(tmp_path / 'cohort')
    report = replay_portfolios(stored, output_directory=tmp_path / 'sealed',
                              baseline={}, candidate={}, contract=locked, manifest=manifest)
    assert report['contract_hash'] == manifest['contract_hash']
    assert report['cohort_hash'] == manifest['cohort_hash']
    assert report['dataset_hash'] == manifest['dataset_hash']
    assert report['sealed_cohort'] is True
    assert verify_portfolio_report(report)
    changed = copy.deepcopy(report)
    changed['branches']['baseline']['metrics']['net_pnl_usdt'] += 1
    with pytest.raises(ValueError, match='integrity'):
        verify_portfolio_report(changed)
    stored[-1]['bid'] = 999
    with pytest.raises(ValueError, match='cohort'):
        replay_portfolios(stored, output_directory=tmp_path / 'tampered',
                          baseline={}, candidate={}, contract=locked, manifest=manifest)
    assert not (tmp_path / 'tampered').exists()


def test_prospective_capture_is_accepted_but_unsealed_data_cannot_be_evidence(tmp_path):
    events = [setup(), quote(100, 1), quote(102, 2)]
    locked = contract(events)
    locked['source'] = 'prospective_capture'
    report = replay(tmp_path, events, locked=locked)
    assert report['source'] == 'prospective_capture'
    reasons = report['coverage']['blocking_reasons']
    assert 'unsealed_cohort' in reasons
    assert 'incomplete_locked_configuration' in reasons
    assert 'runtime_funding_is_context_estimate' in reasons
    assert 'synthetic_source' not in reasons
    assert report['coverage']['eligible_for_economic_evidence'] is False


def test_all_captured_opportunities_and_explicit_gaps_remain_visible(tmp_path):
    rejected = {**setup(), 'kind': 'opportunity', 'opportunity_id': 'same-window',
                'status': 'rejected', 'plan': None}
    missing = {**rejected, 'method': 'sweep_reclaim', 'status': 'missing_history'}
    accepted = {**setup(offset=1), 'kind': 'opportunity', 'opportunity_id': 'same-window',
                'status': 'accepted', 'regime': {'regime': 'RANGE'}}
    gap = {'kind': 'gap', 'received_ms': STAMP + 2, 'start_ms': STAMP,
           'end_ms': STAMP + 1, 'reason': 'reconnect'}
    events = [rejected, missing, accepted, gap, quote(100, 3), quote(102, 4)]
    report = replay(tmp_path, events)
    branch = report['branches']['baseline']
    assert branch['metrics']['registered_setups'] == 1
    assert branch['rejections']['captured_rejected'] == 1
    assert branch['rejections']['captured_missing_history'] == 1
    assert report['paired_blocks'][0]['opportunity_count'] == 1
    assert report['coverage']['missing_metadata']['feed.explicit_gap'] == 1
    assert report['coverage']['missing_metadata']['opportunity.missing_history'] == 1
    assert branch['ledger'][0]['regime'] == 'RANGE'


@pytest.mark.parametrize('side', ['LONG', 'SHORT'])
def test_historical_funding_audit_uses_settlement_boundaries_and_partial_exposure(tmp_path, side):
    initial = setup()
    if side == 'LONG':
        initial['plan'].update(take_profit=101, take_profit_2=103)
        partial, terminal = 101.5, 103
    else:
        initial['plan'].update(side='SHORT', stop_loss=101, take_profit=99, take_profit_2=97)
        partial, terminal = 98.5, 97

    def funding(offset, rate):
        return {'kind': 'funding', 'received_ms': STAMP + offset, 'funding_time_ms': STAMP + offset,
                'exchange': 'binance', 'symbol': 'BTC/USDT', 'funding_rate': rate}

    events = [initial, funding(1, 9), quote(100, 1), funding(2, .002),
              quote(partial, 3), funding(4, .004), funding(5, .001), quote(terminal, 5),
              {'kind': 'funding_coverage', 'received_ms': STAMP + 6, 'start_ms': STAMP + 1,
               'end_ms': STAMP + 5, 'exchange': 'binance', 'symbol': 'BTC/USDT',
               'source': 'exchange_funding_history'}]
    report = replay(tmp_path, events)
    branch = report['branches']['baseline']
    row = branch['ledger'][0]
    audit = branch['funding_diagnostics']['positions'][0]
    assert audit['settlement_count'] == 3  # funding exactly at entry is excluded
    # partial-remainder-v1: the remainder is the contracts actually left after
    # the rounded partial, not the configured 50%.
    from learning.execution.partial_exit import applied_fraction
    fraction = applied_fraction(row)
    assert fraction == pytest.approx(.5, abs=.01)
    expected = .002 + (1 - fraction) * (.004 + .001)
    assert audit['realized_funding_rate_sum_long'] == pytest.approx(expected)
    assert audit['historical_funding_cost_usdt'] == pytest.approx(
        row['notional_usdt'] * expected * (1 if side == 'LONG' else -1))
    assert audit['authoritative_for_ledger'] is False
    assert 'runtime_funding_is_context_estimate' in branch['coverage']['blocking_reasons']
    assert 'missing_historical_funding_coverage' not in branch['coverage']['blocking_reasons']
    # P0.5: the partial is the filled quantity times 0.5 rounded down to the
    # 0.001 quantity step, so the applied fraction can sit just under 0.5.
    fraction = row['partial_fraction_applied']
    assert 0 < fraction <= .5
    assert round(row['quantity'] * fraction / .001, 6) == pytest.approx(
        round(row['quantity'] * fraction / .001))
    expected_exit_turnover = row['quantity'] * (fraction * partial + (1 - fraction) * terminal)
    assert branch['metrics']['turnover_usdt'] == pytest.approx(row['notional_usdt'] + expected_exit_turnover)
    assert branch['metrics']['net_pnl_usdt'] == row['net_pnl_usdt']


def test_funding_known_zero_and_missing_range_have_different_results(tmp_path):
    events = [setup(), quote(100, 1), quote(102, 2)]
    missing = replay(tmp_path, events)['branches']['baseline']['funding_diagnostics']
    events.append({'kind': 'funding_coverage', 'received_ms': STAMP + 3, 'start_ms': STAMP + 1,
                   'end_ms': STAMP + 2, 'exchange': 'binance', 'symbol': 'BTC/USDT',
                   'source': 'exchange_funding_history'})
    known = replay(tmp_path, events, name='known')['branches']['baseline']['funding_diagnostics']
    assert missing['historical_funding_cost_usdt'] is None
    assert missing['missing_positions'] == 1
    assert known['historical_funding_cost_usdt'] == 0
    assert known['missing_positions'] == 0


def test_adverse_latency_and_depth_stress_change_real_matching_and_allocations(tmp_path):
    events = [setup(), quote(100, 1), quote(102, 2)]
    locked = contract(events)
    locked['stress'] = {'latency_ms': 2100, 'depth_multiplier': .00001}
    report = replay(tmp_path, events, locked=locked)
    assert report['branches']['baseline']['metrics']['funded_fills'] == 1
    for scenario in report['stress']:
        branch = scenario['branches']['baseline']
        assert branch['metrics']['funded_fills'] == 0
        assert branch['rejections']['invalid_or_out_of_order_quote'] == 2
    locked['stress']['latency_ms'] = 0
    depth = replay(tmp_path, events, locked=locked, name='depth')
    locked['stress']['depth_multiplier'] = 1
    control = replay(tmp_path, events, locked=locked, name='normal-depth')
    assert depth['stress'][0]['branches']['baseline']['ledger'][0]['quantity'] < \
        control['stress'][0]['branches']['baseline']['ledger'][0]['quantity']


def test_breakers_are_branch_local_and_cannot_be_bypassed_by_filtered_pnl(tmp_path):
    events = [setup(method='skip'), quote(100, 1), quote(98, 2),
              setup('ETH/USDT', 3, 'keep'), quote(100, 4, 'ETH/USDT'), quote(102, 5, 'ETH/USDT')]
    locked = contract(events)
    locked['configs']['portfolio'].update(circuit_breakers_enabled=True, max_consecutive_losses=1)
    report = replay(tmp_path, events, candidate={'allowed_method': 'keep'}, locked=locked)
    baseline, candidate = (report['branches'][key] for key in ('baseline', 'candidate'))
    assert baseline['metrics']['funded_fills'] == 1
    assert baseline['rejections']['BLOCKED_CIRCUIT_BREAKER'] == 1
    assert candidate['metrics']['funded_fills'] == 1
    assert candidate['metrics']['net_pnl_usdt'] > 0
