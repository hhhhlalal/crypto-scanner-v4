"""Stage authority comes from a disjoint, sealed chain, never a result's copy."""
import copy
import json

import pytest

from learning.economic_evidence import canonical_hash
from learning.experiment_matrix import ExperimentRegistry


@pytest.fixture
def trial(tmp_path, monkeypatch):
    monkeypatch.setattr('learning.experiment_matrix.time.time', lambda: 100.)
    registry = ExperimentRegistry(tmp_path)
    registry.register({
        'experiment_id': 'trial', 'family_id': 'family', 'trial_budget': 4,
        'hypotheses': ['candidate', 'other'], 'candidate_id': 'candidate',
        'baseline_id': 'baseline', 'window_start_ms': 10_000,
        'window_end_ms': 20_000, 'horizon_ms': 10_000, 'embargo_ms': 5_000,
        'thresholds': {'alpha': .05, 'seed': 7}, 'contract_hash': 'research-contract',
        'engine_hash': 'engine', 'scope': {'symbol': 'BTC/USDT'},
    })
    registry.select_holdout('trial', 'candidate')
    return registry


def holdout(trial):
    return trial.register_stage('trial', 'holdout', {
        'window_start_ms': 110_000, 'window_end_ms': 120_000,
        'contract_hash': 'holdout-contract'})


def forward(trial):
    return trial.register_forward('trial', {
        'window_start_ms': 135_001, 'window_end_ms': 150_000,
        'contract_hash': 'forward-contract'})


def reseal(path, edit):
    value = json.loads(path.read_text(encoding='utf-8'))['payload']
    edit(value)
    path.write_text(json.dumps({'payload': value, 'hash': canonical_hash(value)}), encoding='utf-8')


@pytest.mark.parametrize('override', [
    {'trial_budget': 1}, {'family_id': 'new'}, {'hypotheses': ['candidate']},
    {'thresholds': {'alpha': .05, 'seed': 8}}, {'horizon_ms': 1}, {'embargo_ms': 0},
    {'engine_hash': 'new'}, {'scope': {}}, {'experiment_id': 'different'}, {'unknown': True},
    {'registered_at_ms': 1}, {'stage': 'forward'},
])
def test_only_stage_fields_may_change(trial, override):
    with pytest.raises(ValueError, match='locked'):
        trial.register_stage('trial', 'holdout', {
            'window_start_ms': 110_000, 'window_end_ms': 120_000, **override})
    assert not (trial._directory('trial') / 'stage-registration').exists()


def test_same_inherited_values_and_late_exact_retry_keep_budget(trial, monkeypatch):
    original = trial.get('trial')['registration']
    request = {**original, 'window_start_ms': 110_000, 'window_end_ms': 120_000}
    first = trial.register_stage('trial', 'holdout', request)
    assert first['trial_budget'] == 4
    monkeypatch.setattr('learning.experiment_matrix.time.time', lambda: 999.)
    assert trial.register_stage('trial', 'holdout', request) == first
    assert len(list((trial.root / 'families').glob('*/trial-*.json'))) == 1
    with pytest.raises(ValueError, match='immutable'):
        trial.register_stage('trial', 'holdout', {'window_end_ms': 120_001})


@pytest.mark.parametrize('start', [110_000, 120_000, 129_999, 130_000, 134_999, 135_000])
def test_forward_excludes_holdout_outcomes_and_embargo_inclusive_boundary(trial, start):
    holdout(trial)
    with pytest.raises(ValueError, match='disjoint'):
        trial.register_forward('trial', {'window_start_ms': start, 'window_end_ms': 150_000})


def test_forward_requires_holdout_and_accepts_first_safe_millisecond(trial):
    with pytest.raises(FileNotFoundError):
        forward(trial)
    prior = holdout(trial)
    stage = forward(trial)
    assert stage['window_start_ms'] == prior['window_end_ms'] + prior['horizon_ms'] + prior['embargo_ms'] + 1
    assert stage['previous_registration_hash'] == canonical_hash(prior)


def test_holdout_purges_research_outcomes_even_when_future(trial):
    parent_path = trial._directory('trial') / 'registration.json'
    reseal(parent_path, lambda value: value.update(window_end_ms=105_000))
    parent = trial.get('trial')['registration']
    reseal(trial._directory('trial') / 'selection.json',
           lambda value: value.update(registration_hash=canonical_hash(parent)))
    with pytest.raises(ValueError, match='disjoint'):
        holdout(trial)


@pytest.mark.parametrize('value', [-1, True, 1.5, None])
def test_invalid_embargo_rejected_before_reserving_trial(tmp_path, value):
    registry = ExperimentRegistry(tmp_path / 'unused')
    with pytest.raises(ValueError, match='embargo'):
        registry.register({'embargo_ms': value})
    assert not registry.root.exists()


def test_new_registration_explicitly_normalizes_zero_embargo(tmp_path):
    registry = ExperimentRegistry(tmp_path)
    spec = {'experiment_id': 'trial', 'family_id': 'family', 'trial_budget': 1,
            'hypotheses': ['candidate'], 'candidate_id': 'candidate', 'baseline_id': 'baseline'}
    registered = registry.register(spec)
    assert registered['registration']['embargo_ms'] == 0
    assert registry.register(spec) == registered


@pytest.fixture
def saved_chain(trial, monkeypatch):
    # This evaluator stub isolates persisted binding checks from economic statistics.
    # The real evaluator is exercised with disjoint observations in test_experiment_matrix.
    def evaluate(report, registration):
        return {'economic_evidence_passed': True, 'blocking_reasons': [],
                'report_hash': canonical_hash(report), 'registration_hash': canonical_hash(registration),
                'evidence_id': registration['stage'], 'scope': registration['scope'],
                'engine_hash': registration['engine_hash']}
    monkeypatch.setattr('learning.experiment_matrix.evaluate_economic_evidence', evaluate)
    holdout(trial)
    forward(trial)
    for stage in ('research', 'holdout', 'forward'):
        trial.evaluate('trial', {'source': 'prospective_capture', 'branches': {}}, stage=stage)
    return trial


def verify(trial):
    result = trial.get('trial')['results']['forward']
    return trial.verify_forward({'experiment_id': 'trial', 'stage': 'forward',
                                 'report_hash': result['report_hash']},
                                expected={'evidence_id': 'holdout'}, now_ms=170_000)


@pytest.mark.parametrize('artifact,edit', [
    ('registration.json', lambda v: v.pop('embargo_ms')),
    ('registration.json', lambda v: v.update(trial_budget=1)),
    ('selection.json', lambda v: v.update(registration_hash='wrong')),
    ('selection.json', lambda v: v.update(selected_at_ms=130_000)),
    ('stage-registration/holdout.json', lambda v: v.update(parent_registration_hash='wrong')),
    ('stage-registration/holdout.json', lambda v: v.update(trial_budget=1)),
    ('stage-registration/forward.json', lambda v: v.update(window_start_ms=110_000)),
    ('stage-registration/forward.json', lambda v: v.update(previous_registration_hash='wrong')),
    ('stage-registration/forward.json', lambda v: v.pop('selection_hash')),
    ('stage-registration/forward.json', lambda v: v.update(unrecognized=True)),
    ('results/forward.json', lambda v: v['registration'].update(trial_budget=1)),
    ('results/forward.json', lambda v: v.update(registration_hash='wrong')),
    ('results/holdout.json', lambda v: v.update(stage='research')),
    ('results/research.json', lambda v: v['evaluation'].update(evidence_id='invented')),
])
def test_correctly_resealed_legacy_chain_cannot_certify(saved_chain, artifact, edit):
    path = saved_chain._directory('trial') / artifact
    reseal(path, edit)
    before = path.read_bytes()
    assert saved_chain.get('trial')  # Retained and readable for diagnostics.
    checked = verify(saved_chain)
    assert checked == {'valid': False, 'paper_ready': False,
                       'blocking_reasons': ['invalid_or_missing_forward_artifact']}
    assert path.read_bytes() == before  # Validation never rewrites old evidence.


def test_evaluate_and_registration_retry_recheck_saved_chain(saved_chain):
    path = saved_chain._directory('trial') / 'stage-registration' / 'forward.json'
    reseal(path, lambda value: value.update(trial_budget=1))
    with pytest.raises(ValueError, match='locked'):
        forward(saved_chain)
    with pytest.raises(ValueError, match='locked'):
        saved_chain.evaluate('trial', {'source': 'prospective_capture'}, stage='forward')


def test_valid_chain_reaches_capture_gate_and_result_retry_is_exact(saved_chain):
    checked = verify(saved_chain)
    assert 'invalid_or_missing_forward_artifact' not in checked['blocking_reasons']
    assert 'trusted_capture_verification_required' in checked['blocking_reasons']
    result = saved_chain.get('trial', include_reports=True)['results']['forward']
    assert saved_chain.evaluate('trial', copy.deepcopy(result['report']), stage='forward') == result
