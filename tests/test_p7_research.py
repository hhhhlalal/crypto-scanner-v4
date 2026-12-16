import json
import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest
from aiohttp.test_utils import TestClient, TestServer
from app_dashboard.research import read_summary
from app_dashboard.service import DashboardService
from app_dashboard.web import create_web_app, register_dashboard_routes
from config import LEARNING, ECONOMIC_LEARNING, TRADE_LIFECYCLE
from learning.research.scalp_research import VERSION, init_schema


def read(path, now=100000):
    return read_summary(path, learning=LEARNING, economic=ECONOMIC_LEARNING,
                        policy=TRADE_LIFECYCLE, now_ms=now)


def test_missing_database_does_not_create_it(tmp_path):
    path = tmp_path / 'missing.db'
    assert read(path)['status'] == 'database_missing'
    assert not path.exists()


def test_empty_database_is_not_migrated(tmp_path):
    path = tmp_path / 'empty.db'
    with sqlite3.connect(path):
        pass
    before = path.read_bytes()
    assert read(path)['scalp']['status'] == 'not_started'
    assert path.read_bytes() == before


def test_saved_projection_is_scoped_read_only_and_hides_payloads(tmp_path):
    path = tmp_path / 'reports.db'
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE learning_metadata(key TEXT PRIMARY KEY,value TEXT,updated_at_ms INTEGER)')
        init_schema(conn)
        scope = VERSION + ':scalp-single-entry-v1:' + TRADE_LIFECYCLE.policy_version
        report = {'status': 'review_candidate', 'selected': 'order_flow', 'holdout_opened': True,
                  'research': {'order_flow': {'coverage': .98, 'delta_net_r': .2, 'passed': True}},
                  'holdout': {'paired': 110, 'passed': True}, 'private_path': '/secret/model.pkl'}
        state = {'holdout': [{'private_data': 'DO_NOT_EXPOSE'}], 'forward': {'start_ms': 90000, 'end_ms': 200000}}
        conn.execute('INSERT INTO scalp_research_experiments VALUES (?,?,?,?,?,NULL)',
                     (scope, 1, 80000, json.dumps(state), json.dumps(report)))
        conn.execute('INSERT INTO scalp_research_experiments VALUES (?,?,?,?,?,NULL)',
                     ('unrelated', 99, 99999, '{}', json.dumps({'status': 'wrong_scope'})))
        conn.execute('INSERT INTO learning_metadata VALUES (?,?,?)', ('scalp_execution_metrics', json.dumps({
            'last_quote_ms': 98000, 'queue_size': 2, 'queue_capacity': 500,
            'last_error': '/secret/error', 'timings': {'event_to_commit_ms': {'p50': 1.2, 'p95': 5, 'p99': 8, 'count': 100}}}), 99000))
    before = path.read_bytes()
    result = read(path)
    assert result['scalp']['selected'] == 'order_flow'
    assert result['scalp']['forward']['status'] == 'registered'
    assert result['scalp']['forward']['window']['start_ms'] == 90000
    assert result['telemetry']['status'] == 'fresh'
    assert result['telemetry']['timings']['queue_ms']['p95'] is None
    assert '/secret' not in json.dumps(result)
    assert 'DO_NOT_EXPOSE' not in json.dumps(result)
    assert path.read_bytes() == before
    assert read(path, now=200000)['telemetry']['status'] == 'stale'
    assert read(path, now=90000)['telemetry']['status'] == 'stale'
    # A new metrics heartbeat must not make an old quote look current.
    with sqlite3.connect(path) as conn:
        conn.execute('UPDATE learning_metadata SET updated_at_ms=199000')
    assert read(path, now=200000)['telemetry']['status'] == 'stale'


def test_invalid_json_metadata_is_missing(tmp_path):
    path = tmp_path / 'bad.db'
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE learning_metadata(key TEXT PRIMARY KEY,value TEXT,updated_at_ms INTEGER)')
        conn.execute("INSERT INTO learning_metadata VALUES ('scalp_execution_metrics','{bad',99000)")
    assert read(path)['telemetry']['status'] == 'missing'


def test_service_reuses_cached_report_without_running_research(tmp_path):
    service = DashboardService(str(tmp_path / 'cache.db'))
    with patch('app_dashboard.research.read_summary', return_value={'read_only': True}) as reader:
        first = service.research_summary()
        first['read_only'] = False
        assert service.research_summary()['read_only'] is True
        assert reader.call_count == 1


class TestRoutes:
    def test_routes(self, tmp_path):
        import asyncio
        async def check():
            service = DashboardService(str(tmp_path / 'web.db'))
            for embedded in (False, True):
                if embedded:
                    from aiohttp import web
                    app = web.Application()
                    register_dashboard_routes(app, service, include_root_index=False)
                else:
                    app = create_web_app(service)
                async with TestClient(TestServer(app)) as client:
                    response = await client.get('/api/v1/research')
                    assert response.status == 200
                    assert response.headers['Cache-Control'] == 'no-store'
                    assert (await response.json())['read_only'] is True
                    assert (await client.post('/api/v1/research', json={})).status == 405
                    for path in ('/research', '/research/', '/assets/research.js', '/assets/research.css', '/assets/research-icon.svg'):
                        assert (await client.get(path)).status == 200
                    manifest = await client.get('/research.webmanifest')
                    assert manifest.content_type == 'application/manifest+json'
                    assert (await manifest.json())['start_url'] == '/research'
                    worker = await client.get('/research-sw.js')
                    assert worker.headers['Service-Worker-Allowed'] == '/research'
                    assert worker.headers['Cache-Control'] == 'no-cache'
        asyncio.run(check())


def test_registry_scope_and_calibration_projection(tmp_path):
    from learning.training.model_bundles import ModelRegistry
    path = tmp_path / 'scoped.db'
    key = 'model_governance:' + str(ModelRegistry(ECONOMIC_LEARNING).path)
    guard = {'status': 'passed', 'passed': True, 'known_coverage': 1,
             'groups': {'TREND_UP': {'samples': 100, 'filled': 50, 'passed': True,
                        'fill': {'candidate': {'ece': .05, 'private_path': '/secret'}}}}}
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE learning_metadata(key TEXT PRIMARY KEY,value TEXT,updated_at_ms INTEGER)')
        conn.execute('INSERT INTO learning_metadata VALUES (?,?,?)',
                     (key, json.dumps({'trial': {'regime_calibration': guard}}), 99000))
    state = {'phase': 'monitoring', 'active': {'run_id': 'champion'},
             'database': str(path.resolve()), 'scope': [LEARNING.strategy_version,
             TRADE_LIFECYCLE.policy_version, ECONOMIC_LEARNING.target_version]}
    with patch.object(ModelRegistry, 'read', return_value=state):
        result = read(path)['governance']
    assert result['active_run_id'] == 'champion'
    assert result['calibration']['groups']['TREND_UP']['fill']['candidate']['ece'] == .05
    assert '/secret' not in json.dumps(result)
    with patch.object(ModelRegistry, 'read', return_value={**state, 'database': 'different.db'}):
        result = read(path)['governance']
    assert result['status'] == 'scope_mismatch'
    assert result['active_run_id'] is None
    assert result['calibration']['groups'] == {}
