"""Transition ordering and real SQLite failure boundaries for policy migration."""
import pytest
from unittest.mock import patch

from learning.governance_kernel import gated_transition, restore_target
import test_policy_governance as policy_tests


@pytest.mark.parametrize('failure', ['evaluate', 'gate', 'artifact', 'publish', None])
def test_gate_failure_never_reaches_later_steps(failure):
    trace = []
    evidence = {'promotion_eligible': True}
    def step(name, result=None):
        trace.append(name)
        if name == failure:
            raise ValueError(name)
        return result
    def gate(value):
        assert value is evidence
        step('gate')
    def publish(value):
        assert value is evidence
        return step('publish', 'new-state')
    def run():
        return gated_transition(evaluate=lambda: step('evaluate', evidence), require_eligible=gate,
                                validate_artifacts=lambda: step('artifact'), publish=publish)
    if failure:
        with pytest.raises(ValueError, match=failure):
            run()
        assert trace == ['evaluate', 'gate', 'artifact', 'publish'][:trace.index(failure)+1]
    else:
        assert run() == 'new-state'
        assert trace == ['evaluate', 'gate', 'artifact', 'publish']


def test_rollback_does_not_publish_invalid_target():
    def invalid(target):
        assert target == 'previous'
        raise ValueError('corrupt')
    with patch('builtins.print') as publish, pytest.raises(ValueError, match='corrupt'):
        restore_target('previous', validate=invalid, publish=publish)
    publish.assert_not_called()


@pytest.fixture
def manager():
    case = policy_tests.PolicyGovernanceTests(methodName='runTest')
    case.setUp()
    try:
        yield case
    finally:
        case.tearDown()


def snapshot(case):
    with case.store._connect() as conn:
        return {table: [tuple(r) for r in conn.execute('SELECT * FROM '+table)]
                for table in ('shadow_policies', 'shadow_policy_state', 'shadow_policy_events')}


@pytest.mark.parametrize('action', ['register', 'promote', 'rollback'])
def test_audit_failure_rolls_back_pointer_epoch_and_candidate(manager, action):
    case = manager
    if action == 'register':
        case.g._ensure(1)
        operation = case.register
    else:
        case.register()
        now = case.seed_pairs()
        operation = (lambda: case.g.promote('canary', now_ms=now)) if action == 'promote' else (
            lambda: case.g.rollback('test', now_ms=now))
    before = snapshot(case)
    with patch.object(case.g.registry, 'event', side_effect=RuntimeError('audit failed')):
        with pytest.raises(RuntimeError, match='audit failed'):
            operation()
    assert snapshot(case) == before


def test_corrupt_candidate_after_passed_evidence_does_not_move_pointer(manager):
    case = manager
    candidate = case.register()['state']['challenger_id']
    now = case.seed_pairs()
    with case.store._connect() as conn:
        conn.execute("UPDATE shadow_policies SET payload_json='{}' WHERE policy_id=?", (candidate,))
    before = snapshot(case)
    with pytest.raises((KeyError, ValueError)):
        case.g.promote('canary', now_ms=now)
    assert snapshot(case) == before


def test_invalid_stage_is_rejected_before_evidence(manager):
    case = manager
    case.register()
    before = snapshot(case)
    with patch.object(case.g, '_evidence', side_effect=AssertionError('must not evaluate')):
        with pytest.raises(ValueError, match='Invalid promotion stage'):
            case.g.promote('champion')
    assert snapshot(case) == before
