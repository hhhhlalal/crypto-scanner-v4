"""Bounded, read-only projections of saved evidence. Never run research on GET."""
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3
import time

from app_version import APP_VERSION
from learning.training.model_bundles import ModelRegistry
from learning.research.scalp_research import VERSION as RESEARCH_VERSION, HYPOTHESES

MAX_JSON = 2_000_000


def decode(raw):
    if not isinstance(raw, str) or len(raw) > MAX_JSON:
        return {}
    try:
        value = json.loads(raw)
        return value if isinstance(value, dict) else {}
    except (ValueError, TypeError):
        return {}


def pick(value, keys):
    value = value if isinstance(value, dict) else {}
    # Only scalar, finite values cross this boundary; no artifact paths/errors.
    return {k: (v if isinstance(v, (str, bool, int, float)) and
                not (isinstance(v, float) and not math.isfinite(v)) else None)
            for k in keys for v in [value.get(k)]}


def comparison(value):
    return pick(value, ('status', 'passed', 'setups', 'paired', 'coverage', 'filled',
                       'delta_net_r', 'lower_bound', 'candidate_net_r', 'stress_net_r'))


def calibration(value):
    value = value if isinstance(value, dict) else {}
    result = pick(value, ('status', 'passed', 'known_coverage'))
    result['groups'] = {}
    for name in ('TREND_UP', 'TREND_DOWN', 'RANGE', 'TRANSITION', 'HIGH_VOL'):
        group = value.get('groups', {}).get(name) if isinstance(value.get('groups'), dict) else None
        if not isinstance(group, dict):
            continue
        item = pick(group, ('samples', 'filled', 'passed', 'reason'))
        for head in ('fill', 'profit'):
            scores = group.get(head) or {}
            item[head] = {arm: pick(scores.get(arm), ('ece', 'brier', 'samples'))
                          for arm in ('candidate', 'control')} if isinstance(scores, dict) else {}
        result['groups'][name] = item
    return result


def read_summary(database_path, *, learning, economic, policy, now_ms=None):
    now = int(time.time() * 1000) if now_ms is None else now_ms
    result = {'version': APP_VERSION, 'generated_at_ms': now, 'read_only': True,
              'refresh_seconds': 10, 'status': 'ready', 'scalp': {'status': 'not_started'},
              'adaptive': {'status': 'not_started'}, 'governance': {'status': 'not_started'},
              'telemetry': {'status': 'missing'}, 'archive': {'status': 'missing'}}
    from app_dashboard.research_portfolio import read_portfolio_summary
    result['portfolio_research'] = read_portfolio_summary()
    path = Path(database_path).resolve()
    if not path.exists():
        return {**result, 'status': 'database_missing'}
    class ReadOnlyStore:
        def _connect(self):
            return closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=2))
    from learning.capture.market_router import summarize
    try:
        result['market_router'] = summarize(ReadOnlyStore())
    except (sqlite3.Error, ValueError, OSError, TypeError, KeyError):
        result['market_router'] = {'status': 'unavailable', 'read_only': True,
            'blocking_reasons': ['router_projection_unavailable'], 'capital_effect': False}
    registry = ModelRegistry(economic)
    try:
        state = registry.read() or {}
        expected_scope = [learning.strategy_version, policy.policy_version, economic.target_version]
        if state and (state.get('scope') != expected_scope or state.get('database') != str(path)):
            state = {'phase': 'scope_mismatch'}
        result['governance'] = {**pick(state, ('updated_at_ms', 'last_reason', 'managed')),
            'status': state.get('phase', 'not_started'), 'shadow_only': True,
            **{arm + '_run_id': (state.get(arm) or {}).get('run_id')
               for arm in ('active', 'candidate', 'previous')}}
    except (sqlite3.Error, ValueError, OSError, TypeError):
        result['governance'] = {'status': 'registry_error'}
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=2)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA query_only=ON')
        conn.execute('BEGIN')
        def exists(name):
            return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
        def metadata(key):
            if not exists('learning_metadata'):
                return {}, None
            row = conn.execute('SELECT substr(value,1,?),updated_at_ms FROM learning_metadata WHERE key=?',
                               (MAX_JSON + 1, key)).fetchone()
            return (decode(row[0]), row[1]) if row else ({}, None)
        if exists('scalp_research_experiments'):
            scope = RESEARCH_VERSION + ':scalp-single-entry-v1:' + policy.policy_version
            # Do not deserialize frozen holdout rows. JSON extraction reads only the small window.
            row = conn.execute('''SELECT epoch,created_at_ms,substr(report_json,1,?),
                substr(forward_json,1,?),
                CASE WHEN json_valid(state_json) THEN json_extract(state_json,'$.forward') END
                FROM scalp_research_experiments WHERE scope=? ORDER BY epoch DESC LIMIT 1''',
                (MAX_JSON+1, MAX_JSON+1, scope)).fetchone()
            if row:
                report, forward, window = decode(row[2]), decode(row[3]), decode(row[4])
                result['scalp'] = {**pick(report, ('status', 'selected', 'holdout_opened', 'generated_at_ms')),
                    'status': report.get('status', 'report_unavailable'), 'epoch': row[0], 'created_at_ms': row[1],
                    'research': {name: comparison((report.get('research') or {}).get(name)) for name in HYPOTHESES},
                    'holdout': comparison(report.get('holdout')),
                    'forward': {**pick(forward, ('status', 'plans', 'missing_capture', 'pending_outcomes')),
                                'status': forward.get('status', 'registered' if window else 'not_started'),
                                'window': pick(window, ('start_ms', 'end_ms')),
                                'comparison': comparison(forward.get('comparison'))}}
        if exists('adaptive_cycles'):
            scope = ':'.join((learning.strategy_version, policy.policy_version, economic.target_version))
            row = conn.execute('SELECT status,started_at_ms,substr(report_json,1,?) FROM adaptive_cycles WHERE scope=? ORDER BY day DESC LIMIT 1',
                               (MAX_JSON+1, scope)).fetchone()
            if row:
                result['adaptive'] = {**pick(decode(row[2]), ('candidate_run_id', 'reason', 'generated_at_ms')),
                                      'status': row[0], 'started_at_ms': row[1]}
        report, _ = metadata('model_governance:' + str(registry.path))
        if result['governance']['status'] in ('scope_mismatch', 'registry_error', 'not_started'):
            report = {}
        result['governance']['calibration'] = calibration((report.get('trial') or {}).get('regime_calibration'))
        health = report.get('health') or {}
        result['governance']['health'] = pick(health, ('healthy', 'checked_at_ms', 'stale_marks', 'repair_pending', 'mature_feedback_pending'))
        metrics, recorded = metadata('scalp_execution_metrics')
        age = now-recorded if isinstance(recorded, (int, float)) else None
        quote = metrics.get('last_quote_ms')
        quote_age = now-quote if isinstance(quote, (int, float)) else None
        fresh = bool(metrics) and age is not None and 0 <= age <= 15000 and quote_age is not None and 0 <= quote_age <= 15000
        result['telemetry'] = {**pick(metrics, ('processed', 'rejected', 'queue_size', 'queue_capacity', 'queue_high_water', 'backpressure', 'last_quote_ms')),
            'status': 'fresh' if fresh else ('stale' if metrics else 'missing'), 'recorded_at_ms': recorded,
            'timings': {name: pick((metrics.get('timings') or {}).get(name), ('p50', 'p95', 'p99', 'count'))
                        for name in ('event_to_commit_ms', 'receive_age_ms', 'queue_ms', 'matching_ms', 'db_wait_ms')}}
        archive, recorded = metadata('last_retention_archive')
        result['archive'] = {**pick(archive, ('verified',)), 'recorded_at_ms': recorded,
                             'status': 'recorded' if archive else 'missing'}
    return result
