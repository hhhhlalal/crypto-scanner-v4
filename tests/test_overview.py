"""Overview must not run research or disguise missing/stale evidence."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

from learning.cli.overview import collect_overview, render_overview
from learning.store import LearningStore

ROOT = Path(__file__).resolve().parents[1]


def test_empty_store_uses_status_readers_without_running_workers():
    with tempfile.TemporaryDirectory() as directory:
        store = LearningStore(str(Path(directory) / 'test.db'))
        from market.macro_correlation import MacroCorrelation
        from learning.evaluation.feedback import FeedbackEvaluator
        from learning.governance.policy_governance import PolicyGovernance
        with patch.object(MacroCorrelation, 'run', side_effect=AssertionError('research run')) as macro, \
             patch.object(FeedbackEvaluator, 'run', side_effect=AssertionError('feedback run')) as feedback, \
             patch.object(PolicyGovernance, '_publish', side_effect=AssertionError('publish')) as publish:
            rows = collect_overview(store)
        assert len(rows) == 10
        assert all(row['status'] != 'error' for row in rows)
        assert all(row['updated_at_utc'] is None for row in rows)
        assert next(r for r in rows if r['name'] == 'macro-correlation-status')['status'] == 'no_report'
        macro.assert_not_called()
        feedback.assert_not_called()
        publish.assert_not_called()
        with store._connect() as conn:
            assert conn.execute('SELECT COUNT(*) FROM macro_correlation_runs').fetchone()[0] == 0
            assert conn.execute('SELECT COUNT(*) FROM shadow_policy_state').fetchone()[0] == 0


def test_cached_feedback_is_shared_and_preserves_status_and_timestamp():
    with tempfile.TemporaryDirectory() as directory:
        store = LearningStore(str(Path(directory) / 'test.db'))
        payload = {'status': 'stale', 'generated_at_ms': 1000,
                   'active_learning': {'status': 'insufficient_data', 'generated_at_ms': 2000}}
        with patch('learning.evaluation.feedback.load_latest_feedback', return_value=payload) as read:
            rows = {r['name']: r for r in collect_overview(store)}
        read.assert_called_once()
        assert rows['feedback-status']['status'] == 'stale'
        assert rows['feedback-status']['updated_at_utc'] == '1970-01-01T00:00:01+00:00'
        assert rows['active-learning-status']['status'] == 'insufficient_data'
        assert rows['active-learning-status']['updated_at_utc'] == '1970-01-01T00:00:02+00:00'


def test_update_times_do_not_use_read_time_or_trial_start():
    readers = {
        'policy-status': lambda: {'status': 'shadow', 'generated_at_ms': 999999,
                                 'state': {'updated_at_ms': 1000}},
        'forward-trial-status': lambda: {'status': 'running', 'started_at_ms': 1000},
        'paper-repair-status': lambda: {'pending_trades': 2, 'latest': {'generated_at_ms': 2000}},
    }
    with patch('learning.cli.overview.status_readers', return_value=readers):
        rows = collect_overview(None)
    assert rows[0]['updated_at_utc'] == '1970-01-01T00:00:01+00:00'
    assert rows[1]['updated_at_utc'] is None
    assert rows[2]['status'] == 'pending_repair'
    assert rows[2]['updated_at_utc'] == '1970-01-01T00:00:02+00:00'


def test_failure_and_malformed_report_are_isolated_and_table_is_escaped():
    def broken():
        raise ValueError('secret location')
    with patch('learning.cli.overview.status_readers', return_value={
        'broken': broken, 'bad-report': lambda: [],
        'healthy': lambda: {'status': 'rejected', 'reason': 'a|b\nc', 'updated_at_ms': float('inf')},
    }):
        rows = collect_overview(None)
    assert [row['status'] for row in rows] == ['error', 'error', 'rejected']
    text = render_overview(rows)
    assert 'secret location' not in text
    assert 'a/b c' in text
    assert rows[-1]['updated_at_utc'] is None


def test_real_cli_table_json_and_legacy_parser():
    from learning_cli import build_parser
    parser = build_parser()
    for name in ('status', 'active-learning-status', 'drift-status', 'feedback-status',
                 'forward-trial-status', 'learning-efficacy-status', 'macro-correlation-status',
                 'model-governance-status', 'paper-repair-status', 'policy-status'):
        assert parser.parse_args([name]).command == name
    with tempfile.TemporaryDirectory() as directory:
        env = dict(os.environ, LEARNING_DB_PATH=str(Path(directory) / 'test.db'),
                   NTFY_ENABLED='false', PYTHONUTF8='1')
        for flags in ([], ['--json']):
            result = subprocess.run([sys.executable, str(ROOT / 'learning_cli.py'), 'overview', *flags],
                                    env=env, cwd=directory, capture_output=True, text=True, timeout=60)
            assert result.returncode == 0, result.stderr
            if flags:
                rows = json.loads(result.stdout)['rows']
                assert len(rows) == 10
                assert not any(r['status'] == 'error' for r in rows)
            else:
                assert '| Component | Status | Last update (UTC) |' in result.stdout
                assert '| policy-status |' in result.stdout
