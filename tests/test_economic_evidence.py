"""Money inference is reconciled, paired, locked and independent of Brier."""
import copy

import numpy as np
import pytest

from learning.economics.evidence import (
    DAY_MS,
    canonical_hash,
    cost_fingerprint,
    evaluate_economic_evidence,
    paired_block_interval,
    verify_evidence_cell,
)

START = 1_700_006_400_000 // DAY_MS * DAY_MS


def seal(report):
    for branch in report['branches'].values():
        branch['ledger_hash'] = canonical_hash(branch['ledger'])
    for stress in report['stress']:
        for branch in stress['branches'].values():
            branch['ledger_hash'] = canonical_hash(branch['ledger'])
    report['report_hash'] = canonical_hash({key: value for key, value in report.items() if key != 'report_hash'})
    return report


def fixture_report(*, candidate_daily=12., baseline_daily=6., days=36):
    scope = {'method': 'breakout_retest', 'producer_version': 'producer-v1',
             'regime': 'RANGE:NORMAL', 'regime_version': 'p5-v1', 'exchange': 'binance',
             'symbol': 'BTC/USDT', 'timeframe': '5m'}
    scope.update(routing_engine_hash='producer-engine', routing_config_hash='producer-config')
    coverage = {'eligible_for_economic_evidence': True, 'blocking_reasons': [], 'missing_metadata': {}}
    report = {'version': 'economic-portfolio-v1', 'source': 'observed_feed', 'scope': scope,
              'contract_hash': 'contract', 'cohort_hash': 'cohort', 'config_hash': 'configuration',
              'engine_hash': 'engine', 'as_of_ms': START + days * DAY_MS,
              'effective_configs': {'portfolio': {'max_total_open_risk_pct': 1},
                                    'learning': {'fee_bps_per_side': 4., 'slippage_bps_per_side': 2.,
                                                 'funding_bps_per_8h': 1.}, 'execution': {}},
              'branch_policies': {'baseline': {}, 'candidate': {'allowed_method': ['breakout_retest']}},
              'coverage': coverage, 'branches': {}, 'paired_blocks': [], 'stress': []}
    for name, daily in (('baseline', baseline_daily), ('candidate', candidate_daily)):
        ledger, curve = [], []
        balance = 10_000.
        for day in range(days):
            stamp = START + day * DAY_MS
            for fill in range(6):
                ledger.append({'paper_trade_id': name + f'-{day}-{fill}', 'allocation_status': 'CLOSED',
                               'signal_time_ms': stamp, 'close_received_ms': stamp + 1000,
                               'gross_pnl_usdt': daily / 6 + .1, 'cost_usdt': .1,
                               'net_pnl_usdt': daily / 6, 'method': scope['method'], 'regime': scope['regime']})
            balance += daily
            curve.append({'received_ms': stamp, 'equity_usdt': balance,
                          'total_open_risk_usdt': 0., 'reserved_margin_usdt': 0., 'missing_marks': []})
        peak, mdd = 10_000., 0.
        for point in curve:
            peak = max(peak, point['equity_usdt'])
            mdd = max(mdd, (peak - point['equity_usdt']) / peak * 100)
        report['branches'][name] = {'ledger': ledger, 'equity_curve': curve,
            'coverage': copy.deepcopy(coverage), 'semantics': {'funding': 'actual_settlement'},
            'metrics': {'initial_capital_usdt': 10_000., 'net_pnl_usdt': daily * days,
                        'funded_fills': days * 6, 'closed_positions': days * 6, 'open_positions': 0,
                        'observation_days': days - 1, 'max_drawdown_pct': mdd,
                        'cvar_95_pct': max(0., -daily / 10_000 * 100) if days >= 20 else None,
                        'net_cost_usdt': days * .6, 'fill_rate': 1., 'allocation_rate': 1.,
                        'signal_to_fill_ms': {'p50': 1, 'p95': 2, 'p99': 3}}}
    for day in range(days):
        report['paired_blocks'].append({'block_start_ms': START + day * DAY_MS,
            'baseline_pnl_usdt': baseline_daily, 'candidate_pnl_usdt': candidate_daily,
            'baseline_settlements': 6, 'candidate_settlements': 6, 'opportunity_count': 6})
    for bps in (6, 12):
        report['stress'].append({'extra_roundtrip_bps': bps, 'latency_ms': 100,
                                'depth_multiplier': .5, 'branches': copy.deepcopy(report['branches'])})
    report['cost_hash'] = cost_fingerprint(report)
    report['config_hash'] = canonical_hash(report['effective_configs'])
    return seal(report)


def fixture_registration(report):
    return {'experiment_id': 'trial', 'family_id': 'family', 'hypotheses': ['candidate'],
            'baseline_id': 'baseline', 'candidate_id': 'candidate', 'trial_budget': 1,
            'stage': 'research', 'registered_at_ms': START - DAY_MS,
            'window_start_ms': START, 'window_end_ms': report['paired_blocks'][-1]['block_start_ms'],
            'horizon_ms': DAY_MS, 'scope': copy.deepcopy(report['scope']),
            **{key: report[key] for key in ('contract_hash', 'cohort_hash', 'config_hash', 'engine_hash', 'cost_hash')},
            'branch_policies': copy.deepcopy(report['branch_policies']),
            'thresholds': {'min_improvement_usdt': .1},
            'validity_ms': {'start_ms': report['as_of_ms'], 'end_ms': report['as_of_ms'] + DAY_MS},
            'stress': [{key: stress[key] for key in ('extra_roundtrip_bps', 'latency_ms', 'depth_multiplier')}
                       for stress in report['stress']]}


def test_positive_reconciled_money_gate_deterministic_but_historical_never_ready():
    report = fixture_report()
    registration = fixture_registration(report)
    before = copy.deepcopy(report)
    result = evaluate_economic_evidence(report, registration)
    assert report == before
    assert result['economic_evidence_passed'], result['blocking_reasons']
    assert result['paper_ready'] is False
    assert result['ci']['delta_lower_usdt'] == pytest.approx(6.)
    assert result['ci']['candidate_lower_usdt'] == pytest.approx(12.)
    assert result['probability_quality_passed'] is None
    assert result == evaluate_economic_evidence(report, registration)
    checked = verify_evidence_cell({'report': report, 'registration': registration, 'evaluation': result})
    assert checked['valid'] and not checked['paper_ready']
    assert checked['blocking_reasons'] == ['verified_prospective_forward_required']


@pytest.mark.parametrize('baseline,candidate,reason', [
    (6., 6., 'improvement_ci_below_registered_minimum'),
    (-12., -6., 'absolute_utility_ci_not_positive'),
    (6., 6.1, 'improvement_ci_below_registered_minimum')])
def test_no_edge_or_negative_absolute_utility_cannot_be_rescued_by_brier(baseline, candidate, reason):
    report = fixture_report(baseline_daily=baseline, candidate_daily=candidate)
    registration = fixture_registration(report)
    registration['probability_model'] = 'direction-model'
    report['probability_quality'] = {'passed': True, 'brier': .01}
    seal(report)
    result = evaluate_economic_evidence(report, registration)
    assert not result['economic_evidence_passed']
    assert reason in result['blocking_reasons']
    assert result['probability_quality_passed'] is True
    assert result['paper_ready'] is False


@pytest.mark.parametrize('change,reason', [
    ('synthetic', 'synthetic_or_unknown_source'), ('funding', 'candidate:missing_actual_funding_settlement'),
    ('tail', 'candidate:missing_tail_or_drawdown:cvar_95_pct'),
    ('labels', 'cohort:missing_outcomes'), ('stress', 'missing_or_duplicate_registered_stress'),
    ('immature', 'immature_registered_window'), ('ledger', 'candidate:pnl_reconciliation'),
    ('blocks', 'paired_block_ledger_reconciliation'), ('risk', 'candidate:portfolio_risk_or_margin_limit'),
    ('scope', 'registration_mismatch:scope'), ('policies', 'registration_mismatch:branch_policies')])
def test_data_risk_stress_and_locked_contract_gates(change, reason):
    report = fixture_report()
    registration = fixture_registration(report)
    if change == 'synthetic':
        report['source'] = 'synthetic_fixture'
    elif change == 'funding':
        report['branches']['candidate']['semantics']['funding'] = 'runtime_context_estimate'
    elif change == 'tail':
        report['branches']['candidate']['metrics']['cvar_95_pct'] = None
    elif change == 'labels':
        report['coverage']['missing_outcomes'] = 1
    elif change == 'stress':
        report['stress'].pop()
    elif change == 'immature':
        report['as_of_ms'] = registration['window_end_ms']
    elif change == 'ledger':
        report['branches']['candidate']['metrics']['net_pnl_usdt'] += 1
    elif change == 'blocks':
        report['paired_blocks'][0]['candidate_pnl_usdt'] += 1
    elif change == 'risk':
        report['branches']['candidate']['equity_curve'][0]['total_open_risk_usdt'] = 200
    elif change == 'scope':
        registration['scope']['regime'] = 'TREND:NORMAL'
    elif change == 'policies':
        registration['branch_policies']['candidate'] = {}
    seal(report)
    result = evaluate_economic_evidence(report, registration)
    assert not result['economic_evidence_passed']
    assert reason in result['blocking_reasons']


def test_empty_calendar_days_do_not_inflate_observed_sample_blocks():
    report = fixture_report()
    for name in ('baseline', 'candidate'):
        branch = report['branches'][name]
        pnl = branch['metrics']['net_pnl_usdt']
        for row in branch['ledger']:
            row['signal_time_ms'] = START
            row['close_received_ms'] = START + 1000
        for day, block in enumerate(report['paired_blocks']):
            block[name + '_pnl_usdt'] = pnl if day == 0 else 0.
            block[name + '_settlements'] = len(branch['ledger']) if day == 0 else 0
    seal(report)
    result = evaluate_economic_evidence(report, fixture_registration(report))
    assert result['counts']['observed_blocks'] == 1
    assert 'insufficient_observed_settlement_blocks' in result['blocking_reasons']


@pytest.mark.parametrize('key,value', [('horizon_ms', DAY_MS + 1), ('min_improvement_usdt', 0),
                                      ('min_fills', 5), ('max_drawdown_pct', 50), ('draws', 'invalid')])
def test_invalid_or_weakened_preregistration_fails_closed(key, value):
    report = fixture_report()
    registration = fixture_registration(report)
    if key == 'horizon_ms':
        registration[key] = value
    else:
        registration['thresholds'][key] = value
    result = evaluate_economic_evidence(report, registration)
    assert not result['economic_evidence_passed']
    assert any(reason.startswith('invalid_registration:') for reason in result['blocking_reasons'])


def test_ci_crossing_zero_and_paired_coin_clusters_are_not_iid_fills():
    base = np.full(60, 100.)
    delta = np.tile(np.array([-20.] * 7 + [21.] * 7), 5)[:60]
    ci = paired_block_interval(np.column_stack((base, base + delta)), block_length=7)
    assert ci['delta_lower_usdt'] < 0
    assert ci['calendar_blocks'] == 60
    assert ci['draws'] == 1000


def test_tampered_evaluation_and_arbitrary_forward_bool_do_not_authorize_paper():
    report = fixture_report()
    registration = fixture_registration(report)
    evaluation = evaluate_economic_evidence(report, registration)
    evaluation['paper_ready'] = True
    cell = {'report': report, 'registration': registration, 'evaluation': evaluation,
            'forward_evidence': {'passed': True}}
    checked = verify_evidence_cell(cell)
    assert not checked['valid'] and not checked['paper_ready']
    assert 'evaluation_seal_mismatch' in checked['blocking_reasons']


def test_missing_data_and_bad_threshold_container_are_reported_blocked():
    report = {'version': 'economic-portfolio-v1', 'source': 'observed_feed'}
    result = evaluate_economic_evidence(report, {'thresholds': None})
    assert not result['economic_evidence_passed']
    assert result['ci'] is None
    assert 'invalid_registration:thresholds' in result['blocking_reasons']
    assert 'missing_paired_blocks' in result['blocking_reasons']


def test_family_correction_cannot_claim_bootstrap_precision_without_tail_draws():
    report = fixture_report()
    registration = fixture_registration(report)
    registration['trial_budget'] = 1000
    result = evaluate_economic_evidence(report, registration)
    assert not result['economic_evidence_passed']
    assert 'insufficient_bootstrap_tail_resolution' in result['blocking_reasons']
    assert result['ci'] is None


def test_scoped_cell_cannot_relabel_global_winning_ledger():
    report = fixture_report()
    report['branches']['candidate']['ledger'][0]['method'] = 'different-method'
    seal(report)
    result = evaluate_economic_evidence(report, fixture_registration(report))
    assert 'candidate:funded_scope_mismatch:method' in result['blocking_reasons']


def test_ineligible_coverage_retains_actual_funding_failure():
    report = fixture_report()
    report['coverage'].update(eligible_for_economic_evidence=False,
                              blocking_reasons=['runtime_funding_is_context_estimate'])
    seal(report)
    result = evaluate_economic_evidence(report, fixture_registration(report))
    assert 'cohort:runtime_funding_is_context_estimate' in result['blocking_reasons']
