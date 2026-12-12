"""P1.2c · probability-evaluation-v1. Synthetic data and temp dirs only."""
import json

import pytest

from learning import probability_evaluation as pe
from tests.test_p9_portfolio_replay import quote, replay, setup


def calibrated(phase, n_per_band=40, strategy='scalp', version='v1', shift=0.0, net=None):
    rows = []
    for band in range(5):
        p = band / 5 + 0.1
        wins = round((p + shift) * n_per_band)
        for i in range(n_per_band):
            outcome = int(i < max(0, min(n_per_band, wins)))
            rows.append({'probability': p, 'outcome': outcome, 'phase': phase,
                         'strategy': strategy, 'version': version,
                         'realized_net': None if net is None else net(band, outcome)})
    return rows


def group(report, strategy='scalp', version='v1'):
    return next(g for g in report['groups'] if (g['strategy'], g['version']) == (strategy, version))


def test_calibrated_forecasts_beat_the_base_rate_and_bands_carry_money():
    report = pe.evaluate(calibrated('research', net=lambda band, y: 1.0 if y else -1.0))
    research = group(report)['research']
    assert research['samples'] == 200
    assert research['ece'] == pytest.approx(0, abs=1e-9)
    assert research['brier'] < research['brier_base_rate']
    assert research['brier_skill'] > 0
    assert [b['samples'] for b in research['bands']] == [40] * 5
    assert all(b['enough_samples'] for b in research['bands'])
    top = research['bands'][-1]
    assert top['observed_rate'] == pytest.approx(0.9)
    assert top['realized_net_mean'] == pytest.approx(0.9 - 0.1)
    assert group(report)['forward'] is None and group(report)['research_to_forward'] is None


def test_a_well_calibrated_band_that_loses_money_is_visible():
    report = pe.evaluate(calibrated('research', net=lambda band, y: -0.5 if band == 4 else (1 if y else -1)))
    top = group(report)['research']['bands'][-1]
    assert top['observed_rate'] == pytest.approx(0.9)
    assert top['realized_net_mean'] == -0.5


def test_research_to_forward_degradation_is_reported():
    rows = (calibrated('research', net=lambda b, y: 1 if y else -1)
            + calibrated('forward', shift=-0.2, net=lambda b, y: 1 if y else -1))
    report = pe.evaluate(rows)
    change = group(report)['research_to_forward']
    assert change['brier_change'] > 0 and change['ece_change'] > 0
    assert change['realized_net_mean_change'] < 0
    assert all(band['observed_rate_change'] <= 0 for band in change['bands'])


def test_groups_by_strategy_and_version_and_leaves_out_accuracy():
    rows = calibrated('research') + calibrated('research', strategy='swing', version='v2')
    report = pe.evaluate(rows)
    assert [(g['strategy'], g['version']) for g in report['groups']] == [('scalp', 'v1'), ('swing', 'v2')]
    assert report['excluded_metrics'] == ['accuracy', 'threshold_score', 'signal_count']
    assert 'accuracy' not in json.dumps(report).replace('"accuracy",', '')
    small = pe.evaluate(calibrated('research', n_per_band=3))
    assert not any(b['enough_samples'] for b in group(small)['research']['bands'])


@pytest.mark.parametrize('row', [
    {'probability': 1.2, 'outcome': 1, 'phase': 'research'},
    {'probability': float('nan'), 'outcome': 1, 'phase': 'research'},
    {'probability': .5, 'outcome': True, 'phase': 'research'},
    {'probability': .5, 'outcome': 2, 'phase': 'research'},
    {'probability': .5, 'outcome': 1, 'phase': 'live'},
    {'probability': .5, 'outcome': 1, 'phase': 'forward', 'realized_net': float('inf')},
])
def test_invalid_observations_are_refused(row):
    with pytest.raises(ValueError):
        pe.evaluate([row])


def test_invalid_bins_are_refused():
    for bins in (1, 21, 2.5, True):
        with pytest.raises(ValueError):
            pe.evaluate([], bins=bins)


def test_ml_that_changes_no_decision_has_zero_impact():
    rows = [{'rule_takes': True, 'ml_takes': True, 'realized_net': 5},
            {'rule_takes': False, 'ml_takes': False, 'realized_net': None}]
    result = pe.decision_impact(rows)
    assert result['status'] == 'no_decision_change' and result['impact'] == 0.0


def test_changed_decisions_count_added_minus_dropped_and_missing_outcomes_block_the_figure():
    rows = [{'rule_takes': True, 'ml_takes': False, 'realized_net': -2},
            {'rule_takes': False, 'ml_takes': True, 'realized_net': 3},
            {'rule_takes': True, 'ml_takes': True, 'realized_net': 10}]
    result = pe.decision_impact(rows)
    assert result['status'] == 'decisions_changed'
    assert result['impact'] == 5 and result['added'] == 1 and result['dropped'] == 1
    rows.append({'rule_takes': False, 'ml_takes': True, 'realized_net': None})
    incomplete = pe.decision_impact(rows)
    assert incomplete['status'] == 'incomplete_outcomes' and incomplete['impact'] is None
    assert incomplete['changed_without_outcome'] == 1


def test_rows_from_replay_use_probabilities_captured_at_signal_time(tmp_path):
    first, second, third = setup('BTC/USDT', 0), setup('ETH/USDT', 0), setup('SOL/USDT', 0)
    first['ranking_features'] = {'p_profit': .7}
    second['ranking_features'] = {'p_profit': .4}
    third['plan'] = {**third['plan'], 'entry': 90, 'entry_low': 89.9, 'entry_high': 90.1,
                     'stop_loss': 89, 'take_profit': 92}
    third['ranking_features'] = {'p_profit': .2}
    events = [first, second, third, quote(100, 1), quote(100, 1, 'ETH/USDT'), quote(100, 1, 'SOL/USDT'),
              quote(102, 2), quote(102, 2, 'ETH/USDT')]
    report = replay(tmp_path, events)
    branch = report['branches']['baseline']
    built = pe.rows_from_replay(events, branch, probability_field='p_profit',
                                target='net_profit_if_filled', phase='research')
    assert sorted(row['probability'] for row in built['rows']) == [.4, .7]
    assert all(row['outcome'] == 1 for row in built['rows'])
    assert all(row['realized_net'] is not None for row in built['rows'])
    assert built['skipped'] == {'not_filled': 1}
    fill = pe.rows_from_replay(events, branch, probability_field='p_profit', target='fill', phase='research')
    assert sorted(row['outcome'] for row in fill['rows']) == [1, 1]
    missing = pe.rows_from_replay(events, branch, probability_field='absent', target='fill', phase='research')
    assert missing['rows'] == [] and missing['skipped']['missing_probability'] == 2
    with pytest.raises(ValueError):
        pe.rows_from_replay(events, branch, probability_field='p_profit', target='win', phase='research')
