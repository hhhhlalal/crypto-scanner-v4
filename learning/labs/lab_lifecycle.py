"""Operator-reviewed lab lifecycle annotations, separate from research verdicts.

No hypothesis is automatically rejected and no scheduler/holdout is changed.
The CLI records review references, not an independently verified statistical claim.
"""
from __future__ import annotations

import json
import time

LABS = ('entry_policy', 'exit_policy', 'execution', 'regime_evaluation',
        'session_breakout', 'macro_correlation')
STATUSES = ('active', 'rejected', 'retired')


def _key(lab, scope):
    if lab not in LABS or not isinstance(scope, str) or not scope.strip():
        raise ValueError('A known lab and a nonempty scope are required')
    # JSON tuple prevents ambiguous separators in operator-supplied scopes.
    return 'lab_lifecycle:' + json.dumps([lab, scope], separators=(',', ':'))


def _decode(raw, lab, scope):
    if raw is None:
        return {'status': 'active', 'lab': lab, 'scope': scope, 'revision': 0,
                'updated_at_ms': None, 'reason': 'not_reviewed', 'evidence_refs': []}
    value = json.loads(raw)
    if (not isinstance(value, dict) or value.get('status') not in STATUSES
            or value.get('lab') != lab or value.get('scope') != scope
            or type(value.get('revision')) is not int or value['revision'] < 1):
        raise ValueError('Invalid lab lifecycle record; do not silently reactivate')
    return value


def lifecycle_status(store, lab, scope):
    # Older report-only sinks expose set_metadata but no read API. They have no
    # lifecycle registry; keep their additive default annotation compatible.
    key = _key(lab, scope)
    read = getattr(store, 'get_metadata', None)
    return _decode(read(key) if read else None, lab, scope)


def annotate_report(store, lab, scope, report):
    """Add current review status without rewriting a cached or frozen report."""
    return {**report, 'lifecycle': lifecycle_status(store, lab, scope)}


def record_decision(store, lab, scope, status, *, reason, evidence_refs,
                    expected_revision, now_ms=None):
    """Record an explicit review using compare-and-swap and an audit receipt.

    Rejection requires three distinct report/review references per policy v1;
    a human must verify non-overlap, quality gates and CI bounds in those reports.
    This function does not open holdouts or infer rejection from lack of samples.
    """
    key = _key(lab, scope)
    if status not in STATUSES or not isinstance(reason, str) or not reason.strip():
        raise ValueError('A valid status and review reason are required')
    if type(expected_revision) is not int or expected_revision < 0:
        raise ValueError('expected_revision must be a nonnegative integer')
    if (not isinstance(evidence_refs, (list, tuple))
            or any(not isinstance(r, str) or not r.strip() for r in evidence_refs)):
        raise ValueError('Evidence references must be nonempty strings')
    refs = [r.strip() for r in evidence_refs]
    if len(set(refs)) != len(refs) or not refs:
        raise ValueError('Provide distinct evidence/review references')
    if status == 'rejected' and len(refs) < 3:
        raise ValueError('Rejection policy v1 requires three independent review references')
    now = int(time.time()*1000) if now_ms is None else int(now_ms)
    with store._connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT value FROM learning_metadata WHERE key=?', (key,)).fetchone()
        before = _decode(row[0] if row else None, lab, scope)
        if before['revision'] != expected_revision:
            raise ValueError('Lifecycle revision changed; read the current state before retrying')
        if before['status'] == 'retired' or (before['status'] == 'rejected' and status == 'active'):
            raise ValueError('Do not reactivate a closed hypothesis; register a new scoped study')
        value = {'status': status, 'lab': lab, 'scope': scope, 'revision': expected_revision+1,
                 'updated_at_ms': now, 'reason': reason.strip(), 'evidence_refs': refs,
                 'decision_source': 'operator_review', 'policy_version': 'lab-lifecycle-v1'}
        encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)
        event = json.dumps({'before': before, 'after': value}, sort_keys=True, ensure_ascii=False)
        conn.execute('INSERT INTO learning_metadata(key,value,updated_at_ms) VALUES (?,?,?)',
                     (key+':event:'+str(value['revision']), event, now))
        conn.execute('INSERT INTO learning_metadata(key,value,updated_at_ms) VALUES (?,?,?) '
                     'ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at_ms=excluded.updated_at_ms',
                     (key, encoded, now))
    return value
