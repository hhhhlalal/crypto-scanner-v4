"""Presentation-only aggregation of existing status readers; no research runs."""
from __future__ import annotations

from datetime import datetime, timezone
from importlib import import_module
from collections.abc import Mapping

from config import ECONOMIC_LEARNING, EXCHANGE, LEARNING, TRADE_LIFECYCLE


def _call(module, name, *args, **kwargs):
    return getattr(import_module(module), name)(*args, **kwargs)


def _feedback(store):
    return _call('learning.evaluation.feedback', 'load_latest_feedback',
                 store, LEARNING.strategy_version) or {'status': 'not_run'}


def status_readers(store):
    # Keep imports inside each reader so one unavailable module cannot hide others.
    # Both feedback rows share the same cached report and query it only once.
    feedback = []

    def read_feedback():
        if not feedback:
            feedback.append(_feedback(store))
        return feedback[0]

    return {
        'status': store.status,
        'active-learning-status': lambda: read_feedback().get('active_learning') or {'status': 'not_run'},
        'drift-status': lambda: _call('learning.economics.drift', 'load_latest_drift', store,
                                     LEARNING.strategy_version),
        'feedback-status': read_feedback,
        'forward-trial-status': lambda: _call('learning.forward_trial', 'trial_status', store,
            LEARNING.strategy_version, TRADE_LIFECYCLE.policy_version, ECONOMIC_LEARNING.target_version),
        'learning-efficacy-status': lambda: _call('learning.learning_efficacy', 'load_efficacy_report', store,
            LEARNING.strategy_version, TRADE_LIFECYCLE.policy_version,
            ECONOMIC_LEARNING.target_version, history=False),
        'macro-correlation-status': lambda: _call('market.macro_correlation', 'MacroCorrelation',
                                                 store, EXCHANGE.exchange_id).status(),
        'model-governance-status': lambda: _call('learning.governance.model_governance', 'governance_status', store),
        'paper-repair-status': lambda: _call('learning.tracking.recovery', 'recovery_status', store),
        'policy-status': lambda: _call('learning.governance.policy_governance', 'PolicyGovernance', store).status(),
    }


def _timestamp(report):
    for key in ('updated_at_ms', 'computed_at_ms', 'generated_at_ms'):
        value = report.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            try:
                return datetime.fromtimestamp(value / 1000, timezone.utc).isoformat(timespec='seconds')
            except (ValueError, OverflowError, OSError):
                pass
    return None


def _row(name, report):
    if report is None:
        report = {'status': 'not_run'}
    if not isinstance(report, Mapping):
        raise ValueError('Status reader must return an object')
    status = report.get('status') or 'unknown'
    stamp = report
    detail = report.get('reason') or ''
    if name == 'status':
        # Store counts do not certify scanner health or model readiness.
        status = 'reported'
        stamp = {}
        detail = 'bars={bars}, samples={samples}, labeled={labeled}'.format(
            **{k: report.get(k, '?') for k in ('bars', 'samples', 'labeled')})
    elif name == 'policy-status':
        stamp = report.get('state') or {}  # generated_at_ms is only read time.
    elif name == 'forward-trial-status':
        stamp = report.get('report') or {}  # started_at_ms is not last update.
    elif name == 'paper-repair-status':
        stamp = report.get('latest') or {}
        status = stamp.get('status') or ('reported' if stamp else 'not_run')
        if report.get('pending_trades', 0):
            status = 'pending_repair'
        detail = f"pending_trades={report.get('pending_trades', 0)}"
    return {'name': name, 'status': str(status), 'updated_at_utc': _timestamp(stamp),
            'detail': str(detail)}


def collect_overview(store):
    rows = []
    for name, reader in status_readers(store).items():
        try:
            rows.append(_row(name, reader()))
        except Exception as exc:
            # Avoid exposing local paths/secrets embedded in arbitrary exceptions.
            rows.append({'name': name, 'status': 'error', 'updated_at_utc': None,
                         'detail': type(exc).__name__})
    return rows


def render_overview(rows):
    def cell(value):
        return ' '.join(str(value if value is not None else '-').split()).replace('|', '/')

    lines = ['| Component | Status | Last update (UTC) | Detail |',
             '| --- | --- | --- | --- |']
    lines.extend('| ' + ' | '.join(cell(row[key]) for key in
                 ('name', 'status', 'updated_at_utc', 'detail')) + ' |' for row in rows)
    lines.append('\n- = no reliable update timestamp; reported = data read, not a health verdict.')
    return '\n'.join(lines)
