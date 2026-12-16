"""Compact stored P9/P10 projections. GET never replays or evaluates evidence."""
from pathlib import Path
import time


def matches_scope(row, key, value):
    scope = row.get('scope')
    scope = scope if isinstance(scope, dict) else {}
    actual = row.get(key, scope.get(key))
    if isinstance(actual, list):
        return value in actual
    return actual == value or (key == 'regime' and isinstance(actual, str) and actual.startswith(value + '__'))


def read_portfolio_summary(root=None, *, filters=None, limit=100):
    from learning.research.experiment_matrix import ExperimentRegistry, build_matrix
    from utils.paths import portfolio_research_root
    path = Path(root or portfolio_research_root()).resolve()
    result = {'read_only': True, 'generated_at_ms': int(time.time()*1000),
              'status': 'not_started', 'experiments': [], 'matrix': {'rows': []},
              'economic_evidence_passed': False, 'pilot_enabled': False}
    if not path.exists():
        return result
    try:
        experiments = ExperimentRegistry(path).list(limit=min(100, max(1, limit)))
        matrix = build_matrix(experiments)
        result.update(status='stored_reports' if experiments else 'not_started', matrix=matrix)
        result['experiments'] = [{'experiment_id': item.get('experiment_id'),
            'candidate_id': item.get('registration', {}).get('candidate_id'),
            'results': {stage: {'status': value.get('status'), 'report_hash': value.get('report_hash'),
                'evaluation': value.get('evaluation')} for stage, value in item.get('results', {}).items()}}
            for item in experiments]
        selected = filters or {}
        rows = result['matrix'].get('rows', [])
        for key, value in selected.items():
            if value:
                rows = [row for row in rows if matches_scope(row, key, value)]
        result['matrix']['rows'] = rows
        result['filters'] = selected
    except (OSError, ValueError, KeyError, TypeError):
        result.update(status='registry_error', experiments=[], matrix={'rows': []})
    return result
