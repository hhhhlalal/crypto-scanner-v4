"""P1.2a · opportunity-accounting-v1 on the isolated two-account replay.

Synthetic fixtures on temp directories only. No keys, no orders, no
operational database.
"""
import copy
import sqlite3

import pytest

from learning.research import opportunity_accounting as oa
from learning.research.economic_portfolio import verify_portfolio_report
from tests.test_p9_portfolio_replay import contract, quote, replay, setup


def two_symbol_feed():
    first, second = setup('BTC/USDT', 0, 'a'), setup('ETH/USDT', 0, 'b')
    return [first, second, quote(100, 1), quote(100, 1, 'ETH/USDT'),
            quote(102, 2), quote(102, 2, 'ETH/USDT')]


def risk_capped(events, pct=1):
    locked = contract(events)
    locked['configs']['portfolio'].update(max_total_open_risk_pct=pct, max_same_side_open_risk_pct=pct)
    return locked


def states(branch):
    return {row['symbol']: (row['state'], row['reason'])
            for row in branch['opportunity_accounting']['opportunities']}


def test_identical_branches_one_state_each_money_matches_ledger_and_no_difference(tmp_path):
    events = two_symbol_feed()
    report = replay(tmp_path, events)
    for branch in report['branches'].values():
        accounting = branch['opportunity_accounting']
        assert accounting['version'] == oa.VERSION
        assert accounting['every_opportunity_has_one_state']
        assert len(accounting['opportunities']) == 2
        assert accounting['counts'] == {'funded_closed': 2}
        assert accounting['unresolved'] == 0
        money = branch['money_reconciliation']
        assert money['ok'] and money['account']['ok']
        assert money['closed_positions_mismatched'] == []
        assert money['closed_net_pnl_usdt'] == pytest.approx(branch['metrics']['net_pnl_usdt'])
        assert 'branch_money_does_not_match_ledger' not in branch['coverage']['blocking_reasons']
    comparison = report['branch_comparison']
    assert comparison['difference_usdt'] == 0
    assert set(comparison['parts_usdt'].values()) == {0.0}
    assert comparison['opportunity_counts'] == {'both_closed': 2}
    assert verify_portfolio_report(report)


def test_filtered_opportunity_is_selection_and_parts_sum_to_total(tmp_path):
    report = replay(tmp_path, two_symbol_feed(), candidate={'allowed_method': 'b'})
    assert states(report['branches']['candidate'])['BTC/USDT'] == ('filtered', 'filtered_method')
    comparison = report['branch_comparison']
    base_btc = next(row for row in report['branches']['baseline']['ledger'] if row['symbol'] == 'BTC/USDT')
    assert comparison['parts_usdt']['selection_only_in_baseline'] == pytest.approx(-base_btc['net_pnl_usdt'])
    assert comparison['check_usdt'] == pytest.approx(0, abs=1e-9)
    assert sum(comparison['parts_usdt'].values()) == pytest.approx(comparison['difference_usdt'])


def test_risk_budget_refusal_is_displacement_not_selection(tmp_path):
    events = two_symbol_feed()
    report = replay(tmp_path, events, candidate={'allowed_method': 'b'}, locked=risk_capped(events))
    base, cand = report['branches']['baseline'], report['branches']['candidate']
    assert states(base)['BTC/USDT'][0] == 'funded_closed'
    eth_state = next(row for row in base['opportunity_accounting']['opportunities']
                     if row['symbol'] == 'ETH/USDT')
    assert eth_state['state'] == 'filled_not_funded'
    assert eth_state['account_state_refusal'] is True
    assert states(cand)['ETH/USDT'][0] == 'funded_closed'
    comparison = report['branch_comparison']
    eth = next(row for row in cand['ledger'] if row['symbol'] == 'ETH/USDT')
    assert comparison['parts_usdt']['displaced_in_baseline'] == pytest.approx(eth['net_pnl_usdt'])
    assert comparison['opportunity_counts']['displaced_in_baseline'] == 1
    assert comparison['displaced_opportunities'] == {'baseline': 1, 'candidate': 0}
    assert comparison['check_usdt'] == pytest.approx(0, abs=1e-9)
    # Refused trades stay as counterfactual information; no money is booked.
    assert base['money_reconciliation']['ok']
    assert sum(row['allocation_status'] in ('OPEN', 'CLOSED') for row in base['ledger']) == 1


def test_account_state_refusal_rules():
    assert oa.account_state_refusal({'allocation_status': 'BLOCKED_PORTFOLIO_RISK'})
    assert oa.account_state_refusal({'allocation_status': 'REJECTED_NO_FREE_MARGIN'})
    assert oa.account_state_refusal({'allocation_status': 'REJECTED_EXCHANGE_RULES',
                                     'portfolio_risk_status': 'SCALED_PORTFOLIO_RISK'})
    assert not oa.account_state_refusal({'allocation_status': 'REJECTED_EXCHANGE_RULES',
                                         'portfolio_risk_status': 'PASSED_PORTFOLIO_RISK'})
    assert not oa.account_state_refusal({'allocation_status': 'RESEARCH_ONLY_MISSING_INPUTS'})


def test_non_entry_pending_and_repeated_opportunities_get_exactly_one_state(tmp_path):
    rejected = {**setup('SOL/USDT', 0), 'kind': 'opportunity', 'status': 'rejected_spread',
                'opportunity_id': 'opp-sol'}
    first = {**setup('BTC/USDT', 0), 'opportunity_id': 'opp-btc'}
    again = {**setup('BTC/USDT', 1), 'opportunity_id': 'opp-btc'}
    waiting = {**setup('ETH/USDT', 1), 'opportunity_id': 'opp-eth'}
    events = [rejected, first, again, waiting, quote(100, 2), quote(102, 3)]
    report = replay(tmp_path, events)
    accounting = report['branches']['baseline']['opportunity_accounting']
    rows = {row['opportunity_id']: row for row in accounting['opportunities']}
    assert sorted(rows) == ['opp-btc', 'opp-eth', 'opp-sol']
    assert rows['opp-sol']['state'] == 'captured_non_entry' and rows['opp-sol']['reason'] == 'rejected_spread'
    assert rows['opp-btc']['state'] == 'funded_closed' and rows['opp-btc']['events'] == 2
    assert rows['opp-eth']['state'] == 'pending_unfilled' and rows['opp-eth']['final'] is False
    assert accounting['unresolved'] == 1
    assert sum(accounting['counts'].values()) == 3


def test_missing_geometry_variant_is_its_own_state(tmp_path):
    events = two_symbol_feed()
    report = replay(tmp_path, events, candidate={'geometry_key': 'absent'})
    assert {state for state, _ in states(report['branches']['candidate']).values()} == {'missing_geometry'}


def test_sizing_cost_and_fill_parts_add_up():
    def branch(qty, pnl, cost):
        return {'ledger': [{'paper_trade_id': 't', 'allocation_status': 'CLOSED', 'quantity': qty,
                            'net_pnl_usdt': pnl, 'cost_usdt': cost, 'margin_usdt': 5,
                            'opened_at_ms': 0, 'closed_at_ms': oa.HOUR_MS}],
                'opportunity_accounting': {'opportunities': [
                    {'opportunity_id': 'o', 'state': 'funded_closed', 'reason': 'TP1', 'paper_trade_id': 't'}]}}
    result = oa.compare(branch(1, 10, 1), branch(2, 17, 3), as_of_ms=oa.HOUR_MS)
    assert result['parts_usdt']['sizing'] == pytest.approx(10)
    assert result['parts_usdt']['cost'] == pytest.approx(-1)
    assert result['parts_usdt']['fill_and_path'] == pytest.approx(-2)
    assert result['difference_usdt'] == pytest.approx(7)
    assert result['check_usdt'] == pytest.approx(0)
    assert result['capital_occupied_usdt_hours'] == {'baseline': 5.0, 'candidate': 5.0}


def test_open_in_other_branch_is_unsettled():
    closed = {'ledger': [{'paper_trade_id': 't', 'allocation_status': 'CLOSED', 'quantity': 1,
                          'net_pnl_usdt': 4, 'cost_usdt': 0, 'margin_usdt': 1, 'opened_at_ms': 0,
                          'closed_at_ms': 10}],
              'opportunity_accounting': {'opportunities': [
                  {'opportunity_id': 'o', 'state': 'funded_closed', 'reason': 'TP1', 'paper_trade_id': 't'}]}}
    open_ = {'ledger': [{'paper_trade_id': 't', 'allocation_status': 'OPEN', 'quantity': 1,
                         'net_pnl_usdt': None, 'cost_usdt': 0, 'margin_usdt': 1, 'opened_at_ms': 0,
                         'closed_at_ms': None}],
             'opportunity_accounting': {'opportunities': [
                 {'opportunity_id': 'o', 'state': 'funded_open', 'reason': None, 'paper_trade_id': 't'}]}}
    result = oa.compare(closed, open_, as_of_ms=20)
    assert result['parts_usdt']['unsettled_in_candidate'] == -4
    assert result['check_usdt'] == 0


def test_reconciliation_reports_a_position_the_ledger_does_not_back(tmp_path):
    report = replay(tmp_path, two_symbol_feed(), name='run')
    ledger = copy.deepcopy(report['branches']['baseline']['ledger'])
    ledger[0]['net_pnl_usdt'] += 0.5
    conn = sqlite3.connect(tmp_path / 'run' / 'base' / 'baseline' / 'ledger.db')
    conn.row_factory = sqlite3.Row
    try:
        account_id = ledger[0]['account_id']
        result = oa.reconcile_branch(conn, account_id, ledger)
    finally:
        conn.close()
    assert not result['ok']
    assert result['closed_positions_mismatched'][0]['difference_usdt'] == pytest.approx(-0.5)


def test_stress_scenarios_carry_their_own_comparison(tmp_path):
    report = replay(tmp_path, two_symbol_feed(), candidate={'allowed_method': 'b'})
    assert [s['extra_roundtrip_bps'] for s in report['stress']] == [6, 12]
    for scenario in report['stress']:
        assert scenario['branch_comparison']['check_usdt'] == pytest.approx(0, abs=1e-9)
        for branch in scenario['branches'].values():
            assert branch['money_reconciliation']['ok']


def test_feed_without_ranks_past_the_cut_limits_conclusions_to_top_five(tmp_path):
    events = two_symbol_feed()
    report = replay(tmp_path, events)
    assert report['selection_scope']['scope'] == 'top5_only'
    assert 'top 5' in report['selection_scope']['conclusion_limit']
    ranked = copy.deepcopy(events)
    ranked[0]['metadata'].update(signal_rank=1, ranked_count=9)
    ranked[1]['metadata'].update(signal_rank=7, ranked_count=9)
    scope = oa.selection_scope(ranked)
    assert scope['scope'] == 'all_ranked_opportunities'
    assert scope['conclusion_limit'] is None and scope['events_ranked_past_cut'] == 1
    ranked[1]['metadata'].update(signal_rank=4)
    assert oa.selection_scope(ranked)['scope'] == 'top5_only'
    ranked[1]['metadata'].pop('signal_rank')
    assert oa.selection_scope(ranked)['events_without_rank'] == 1
