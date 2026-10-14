"""Locked family search, retained failures and causal diagnostic-only matrices."""
import copy
import json

import numpy as np
import pytest
from test_economic_evidence import fixture_registration, fixture_report, seal

from learning.economic_evidence import DAY_MS
from learning.experiment_matrix import (
    ExperimentRegistry,
    build_matrix,
    covariance_diagnostics,
    interaction_matrix,
)


def shifted_report(report, days):
    """Move every observation and settlement together into a disjoint window."""
    def shift(value):
        if isinstance(value, dict):
            return {key: (item + days * DAY_MS if key in {
                'as_of_ms', 'block_start_ms', 'signal_time_ms', 'close_received_ms', 'received_ms'
            } else shift(item)) for key, item in value.items()}
        if isinstance(value, list):
            return [shift(item) for item in value]
        return value
    return seal(shift(report))


def test_registry_read_paths_do_not_create_storage(tmp_path):
    registry = ExperimentRegistry(tmp_path / 'missing')
    assert registry.list() == registry.summaries() == []
    with pytest.raises(FileNotFoundError):
        registry.get('missing')
    assert not registry.root.exists()


def test_register_idempotent_evaluate_sealed_retains_failed_trials_and_no_raw_dashboard(tmp_path):
    report = fixture_report()
    report['source'] = 'synthetic_fixture'
    seal(report)
    spec = fixture_registration(report)
    registry = ExperimentRegistry(tmp_path / 'registry')
    first = registry.register(spec)
    assert registry.register(spec) == first
    result = registry.evaluate('trial', report)
    assert result['status'] == 'blocked'
    assert registry.evaluate('trial', report) == result
    summary = registry.list()[0]
    assert 'report' not in summary['results']['research']
    assert '"ledger":' not in json.dumps(summary)
    matrix = build_matrix(registry.list())
    assert matrix['rows'][0]['status'] == 'blocked'
    assert matrix['rows'][0]['delta_net_pnl_usdt'] == pytest.approx(216.)
    assert matrix['rows'][0]['paper_ready'] is False
    assert matrix['rows'][0]['confidence_interval'] == matrix['rows'][0]['ci']
    cell = matrix['method_regime_cells'][0]
    assert cell['method'] == spec['scope']['method']
    assert cell['regime'] == spec['scope']['regime']
    assert cell['metrics'] == matrix['rows'][0]['metrics']
    another = {**spec, 'experiment_id': 'trial-two'}
    with pytest.raises(ValueError, match='budget exhausted'):
        registry.register(another)
    assert len(registry.list()) == 1


def test_locked_family_correction_and_candidate_or_result_edit_rejected(tmp_path):
    report = fixture_report()
    spec = fixture_registration(report)
    spec['trial_budget'] = 4
    spec['hypotheses'] = ['candidate', 'candidate-two']
    spec['thresholds']['draws'] = 2000
    registry = ExperimentRegistry(tmp_path)
    registry.register(spec)
    result = registry.evaluate('trial', report)
    assert result['evaluation']['config']['adjusted_alpha'] == .0125
    changed = copy.deepcopy(spec)
    changed['thresholds']['min_improvement_usdt'] = .01
    with pytest.raises(ValueError, match='immutable'):
        registry.register(changed)
    altered = copy.deepcopy(report)
    altered['source'] = 'synthetic_fixture'
    seal(altered)
    with pytest.raises(ValueError, match='immutable'):
        registry.evaluate('trial', altered)
    assert registry.get('trial')['results']['research']['status'] == 'passed'


def test_tampered_registration_is_visible_and_failed_seal_never_forward_ready(tmp_path):
    report = fixture_report()
    registry = ExperimentRegistry(tmp_path)
    registry.register(fixture_registration(report))
    path = tmp_path / 'experiments' / 'trial' / 'registration.json'
    envelope = json.loads(path.read_text())
    envelope['payload']['candidate_id'] = 'edited'
    path.write_text(json.dumps(envelope))
    assert registry.list()[0]['status'] == 'blocked'
    with pytest.raises(ValueError, match='integrity'):
        registry.get('trial')
    assert not registry.verify_forward({'experiment_id': 'trial', 'stage': 'forward', 'report_hash': 'fake'},
                                       expected={})['paper_ready']


def test_holdout_selection_and_future_stage_are_immutable_and_cannot_be_retrospective(tmp_path, monkeypatch):
    report = fixture_report()
    spec = fixture_registration(report)
    registry = ExperimentRegistry(tmp_path)
    now = spec['window_start_ms'] - DAY_MS
    monkeypatch.setattr('learning.experiment_matrix.time.time', lambda: now / 1000)
    registry.register(spec)
    with pytest.raises(FileNotFoundError):
        registry.register_forward('trial', {'window_start_ms': now + 1, 'window_end_ms': now + DAY_MS})
    registry.select_holdout('trial', 'candidate')
    with pytest.raises(ValueError, match='differs'):
        registry.select_holdout('trial', 'other')
    with pytest.raises(ValueError, match='precede'):
        registry.register_stage('trial', 'holdout', {'window_start_ms': now, 'window_end_ms': now + DAY_MS})
    holdout_report = shifted_report(report, 40)
    stage = registry.register_stage('trial', 'holdout', {
        'window_start_ms': spec['window_start_ms'] + 40 * DAY_MS,
        'window_end_ms': spec['window_end_ms'] + 40 * DAY_MS})
    assert stage['registered_at_ms'] < stage['window_start_ms']
    registry.evaluate('trial', holdout_report, stage='holdout')
    with pytest.raises(ValueError, match='immutable'):
        registry.register_stage('trial', 'holdout', {'window_end_ms': stage['window_end_ms'] + DAY_MS})
    with pytest.raises(ValueError, match='edit locked'):
        registry.register_forward('trial', {'window_start_ms': now + DAY_MS,
                                           'window_end_ms': now + 40 * DAY_MS,
                                           'engine_hash': 'new-engine'})


def test_future_dataset_unknown_at_preregistration_but_untrusted_capture_blocked(tmp_path, monkeypatch):
    report = fixture_report()
    spec = fixture_registration(report)
    now = spec['window_start_ms'] - DAY_MS
    monkeypatch.setattr('learning.experiment_matrix.time.time', lambda: now / 1000)
    registry = ExperimentRegistry(tmp_path)
    registry.register(spec)
    registry.select_holdout('trial', 'candidate')
    registry.register_stage('trial', 'holdout', {'window_start_ms': spec['window_start_ms'] + 40 * DAY_MS,
                                                'window_end_ms': spec['window_end_ms'] + 40 * DAY_MS})
    registry.evaluate('trial', shifted_report(report, 40), stage='holdout')
    forward = registry.register_forward('trial', {'window_start_ms': spec['window_start_ms'] + 80 * DAY_MS,
                                                 'window_end_ms': spec['window_end_ms'] + 80 * DAY_MS,
                                                 'contract_hash': 'future-capture-contract'})
    assert 'cohort_hash' not in forward
    prospective = shifted_report(report, 80)
    prospective.update(source='prospective_capture', cohort_hash='new-captured-cohort',
                       contract_hash='future-capture-contract', capture_proof={'status': 'complete'})
    seal(prospective)
    result = registry.evaluate('trial', prospective, stage='forward')
    verified = registry.verify_forward({'experiment_id': 'trial', 'stage': 'forward',
                                       'report_hash': result['report_hash']},
                                      expected=registry.get('trial')['results']['holdout']['evaluation'],
                                      now_ms=prospective['as_of_ms'])
    assert not verified['paper_ready']
    assert 'trusted_capture_verification_required' in verified['blocking_reasons']


def test_matrix_missing_is_not_zero_and_corrupt_trial_is_retained():
    matrix = build_matrix([{'experiment_id': 'unrun', 'registration': {'scope': {'method': 'range'}}},
                           {'experiment_id': 'bad', 'status': 'blocked', 'blocking_reasons': ['tamper']}])
    assert len(matrix['rows']) == 2
    assert all(row['delta_net_pnl_usdt'] is None for row in matrix['rows'])
    assert matrix['rows'][1]['blocking_reasons'] == ['tamper']


def test_four_branch_interaction_uses_portfolio_ledgers_and_rejects_version_mix():
    reports = [fixture_report(candidate_daily=value) for value in (6., 8., 9., 14.)]
    for index, report in enumerate(reports):
        report['branches']['candidate']['ledger_provenance'] = {'isolated': True, 'branch_id': str(index)}
    result = interaction_matrix(*reports)
    assert result['valid']
    assert result['interaction_usdt'] == pytest.approx(108.)  # (14 - 8 - 9 + 6) * 36
    changed = copy.deepcopy(reports[-1])
    changed['engine_hash'] = 'new'
    assert not interaction_matrix(*reports[:-1], changed)['valid']
    duplicate = interaction_matrix(reports[0], reports[1], reports[2], reports[2])
    assert 'four_independent_branch_ledgers_required' in duplicate['blocking_reasons']


def test_independent_interaction_branches_can_have_identical_content():
    reports = [fixture_report() for _ in range(4)]
    for index, report in enumerate(reports):
        report['branches']['candidate']['ledger_provenance'] = {'isolated': True, 'branch_id': str(index)}
    result = interaction_matrix(*reports)
    assert result['valid']
    assert len(set(result['ledger_hashes'])) == 1
    assert result['interaction_usdt'] == 0


def closed_returns(values, *, start=0, horizon=300_000):
    return [{'event_time_ms': start + index * horizon, 'close_time_ms': start + (index + 1) * horizon,
             'return': float(value)} for index, value in enumerate(values)]


def test_covariance_closed_aligned_signed_shrunk_psd_and_stress_keeps_caps():
    values = np.sin(np.arange(40)) / 100
    rows = {'BTC': closed_returns(values), 'ETH': closed_returns(values * 2)}
    rows['BTC'].append({'event_time_ms': 40 * 300_000, 'close_time_ms': 41 * 300_000, 'return': 999.})
    hedge = covariance_diagnostics(rows, {'BTC': 2., 'ETH': -1.}, as_of_ms=40 * 300_000,
                                  horizon_ms=300_000, shrinkage=.1)
    same = covariance_diagnostics(rows, {'BTC': 2., 'ETH': 1.}, as_of_ms=40 * 300_000,
                                 horizon_ms=300_000, shrinkage=.1)
    assert hedge['valid'] and hedge['psd']
    assert hedge['observations'] == 40
    assert hedge['excluded_unclosed_or_invalid']['BTC'] == 1
    assert hedge['signed_portfolio_variance'] < same['signed_portfolio_variance']
    assert hedge['all_correlated_stress_variance'] >= same['signed_portfolio_variance']
    assert hedge['diagnostic_only'] and not hedge['changes_p8_caps']
    assert np.linalg.eigvalsh(hedge['covariance']).min() >= 0


def test_covariance_missing_horizon_and_duplicate_not_silently_imputed():
    values = np.linspace(-.01, .01, 35)
    rows = {'BTC': closed_returns(values), 'ETH': closed_returns(values)[10:]}
    result = covariance_diagnostics(rows, {'BTC': 1, 'ETH': -1}, as_of_ms=40 * 300_000,
                                    horizon_ms=300_000)
    assert not result['valid'] and result['covariance'] is None
    assert result['missingness']['ETH'] == 10
    rows['ETH'] = closed_returns(values)
    rows['BTC'].append(rows['BTC'][0])
    result = covariance_diagnostics(rows, {'BTC': 1, 'ETH': -1}, as_of_ms=40 * 300_000,
                                    horizon_ms=300_000)
    assert 'duplicate_return_timestamp:BTC' in result['blocking_reasons']
    assert not result['valid']


def test_registry_ids_cannot_escape_and_family_changes_cannot_add_search(tmp_path):
    registry = ExperimentRegistry(tmp_path)
    report = fixture_report()
    spec = fixture_registration(report)
    with pytest.raises(ValueError, match='identifier'):
        registry.register({**spec, 'experiment_id': '../escape'})
    registry.register(spec)
    with pytest.raises(ValueError, match='Immutable artifact'):
        registry.register({**spec, 'experiment_id': 'two', 'trial_budget': 2})
