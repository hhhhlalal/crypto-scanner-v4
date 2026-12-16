"""P1.2b · opportunity-ranking-v1 on the isolated two-account replay.

Synthetic fixtures on temp directories only. No keys, no orders.
"""
import pytest

from learning.research import opportunity_ranking as ranking
from tests.test_p9_portfolio_replay import quote, replay, setup

SYMBOLS = ('BTC/USDT', 'ETH/USDT', 'SOL/USDT')


def ranked_feed(scores=(1.0, 3.0, 2.0), offsets=(0, 0, 0)):
    events = []
    for symbol, value, offset in zip(SYMBOLS, scores, offsets):
        event = setup(symbol, offset)
        event['opportunity_id'] = symbol
        if value is not None:
            event['ranking_features'] = {'expected_incremental_usdt': value}
        events.append(event)
    for step, price in ((20, 100), (30, 102)):
        events += [quote(price, step + i, symbol) for i, symbol in enumerate(SYMBOLS)]
    return events


def accounting(branch):
    return {row['opportunity_id']: row for row in branch['opportunity_accounting']['opportunities']}


def test_arrival_policy_without_window_matches_the_earlier_behaviour(tmp_path):
    events = ranked_feed()
    report = replay(tmp_path, events, candidate={'rank_by': 'arrival'})
    base, cand = report['branches']['baseline'], report['branches']['candidate']
    assert base['selection_policy'] is None
    assert cand['selection_policy']['ranked_out'] == 0
    assert cand['ledger'] == base['ledger']
    assert report['branch_comparison']['difference_usdt'] == 0


def test_cap_takes_the_best_scores_and_records_the_rest_with_their_rank(tmp_path):
    policy = {'rank_by': 'expected_incremental_usdt', 'batch_window_ms': 5, 'max_per_batch': 1}
    report = replay(tmp_path, ranked_feed(), candidate=policy)
    rows = accounting(report['branches']['candidate'])
    assert rows['ETH/USDT']['state'] == 'funded_closed'
    assert (rows['SOL/USDT']['state'], rows['SOL/USDT']['reason']) == ('ranked_out_by_policy', 'rank_2')
    assert (rows['BTC/USDT']['state'], rows['BTC/USDT']['reason']) == ('ranked_out_by_policy', 'rank_3')
    summary = report['branches']['candidate']['selection_policy']
    assert summary['batches'] == 1 and summary['largest_batch'] == 3 and summary['ranked_out'] == 2
    assert summary['wait_ms'] == {'mean': 5, 'max': 5}
    assert report['branches']['candidate']['rejections']['ranked_out_by_policy'] == 2
    comparison = report['branch_comparison']
    assert comparison['check_usdt'] == pytest.approx(0, abs=1e-9)
    base_rows = accounting(report['branches']['baseline'])
    closed_elsewhere = sum(base_rows[name]['state'] == 'funded_closed' for name in ('BTC/USDT', 'SOL/USDT'))
    assert closed_elsewhere >= 1
    assert comparison['opportunity_counts']['selection_only_in_baseline'] == closed_elsewhere
    assert report['ranking_comparison']['same_batching'] is False


def test_waiting_in_a_batch_is_real_a_quote_during_the_wait_cannot_fill(tmp_path):
    first = setup('BTC/USDT', 0)
    events = [first, quote(100, 1), quote(101, 8), quote(100, 9), quote(102, 10)]
    report = replay(tmp_path, events, candidate={'batch_window_ms': 5})
    base_fill = report['branches']['baseline']['ledger'][0]['fill_received_ms']
    cand_fill = report['branches']['candidate']['ledger'][0]['fill_received_ms']
    assert base_fill == events[1]['received_ms']
    assert cand_fill == events[3]['received_ms']
    assert report['branches']['candidate']['selection_policy']['wait_ms']['max'] == 5


def test_a_later_arrival_cannot_take_an_earlier_batch_place(tmp_path):
    policy = {'rank_by': 'expected_incremental_usdt', 'batch_window_ms': 5, 'max_per_batch': 1}
    events = ranked_feed(scores=(1.0, 9.0, None), offsets=(0, 10, 12))
    report = replay(tmp_path, events, candidate=policy)
    rows = accounting(report['branches']['candidate'])
    # BTC's batch closed at +5 before ETH arrived at +10, so both are taken.
    assert rows['BTC/USDT']['state'] != 'ranked_out_by_policy'
    assert rows['ETH/USDT']['state'] != 'ranked_out_by_policy'
    # SOL arrived inside ETH's batch with no score: it ranks last and is counted.
    assert rows['SOL/USDT']['state'] == 'ranked_out_by_policy'
    summary = report['branches']['candidate']['selection_policy']
    assert summary['batches'] == 2 and summary['missing_scores'] == 1


def test_same_batching_isolates_ranking(tmp_path):
    common = {'batch_window_ms': 5, 'max_per_batch': 1}
    from learning.research.economic_portfolio import replay_portfolios
    from tests.test_p9_portfolio_replay import contract
    events = ranked_feed()
    paired = replay_portfolios(events, output_directory=tmp_path / 'paired',
                               baseline={**common, 'rank_by': 'arrival'},
                               candidate={**common, 'rank_by': 'expected_incremental_usdt'},
                               contract=contract(events))
    assert paired['ranking_comparison']['same_batching'] is True
    assert paired['ranking_comparison']['note'] is None
    assert accounting(paired['branches']['baseline'])['BTC/USDT']['state'] == 'funded_closed'
    assert accounting(paired['branches']['candidate'])['ETH/USDT']['state'] == 'funded_closed'


@pytest.mark.parametrize('policy', [
    {'batch_window_ms': -1}, {'batch_window_ms': 1.5}, {'max_per_batch': 0},
    {'rank_by': ''}, {'rank_by': 'setup_score', 'max_per_batch': 1},
    {'leverage': 5},
])
def test_invalid_policies_are_refused(tmp_path, policy):
    with pytest.raises(ValueError):
        replay(tmp_path, ranked_feed(), candidate=policy)


def test_score_lookup_and_expected_value_helpers():
    event = {'ranking_features': {'a': 2}, 'metadata': {'b': 3}, 'c': 4, 'bad': float('nan'),
             'flag': True}
    assert ranking.score(event, 'a') == 2 and ranking.score(event, 'b') == 3 and ranking.score(event, 'c') == 4
    assert ranking.score(event, 'bad') is None and ranking.score(event, 'flag') is None
    assert ranking.score(event, 'missing') is None and ranking.score(event, 'arrival') is None
    assert ranking.expected_incremental_usdt(0.5, 0.4, 1.0) == pytest.approx(0.2)
    assert ranking.expected_incremental_usdt(1, -1, 2) == -2
    for args in ((1.2, 1, 1), (0.5, float('inf'), 1), (0.5, 1, -1)):
        with pytest.raises(ValueError):
            ranking.expected_incremental_usdt(*args)
    assert ranking.per_capital_hour(2, 4, 0.5) == 1
    assert ranking.per_capital_hour(2, 0, 1) is None
