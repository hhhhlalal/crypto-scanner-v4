"""Research integration remains read-only and capture retains rejected alternatives."""
import asyncio
from dataclasses import replace
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from aiohttp.test_utils import TestClient, TestServer

from app_dashboard.research_portfolio import read_portfolio_summary
from app_dashboard.service import DashboardService
from app_dashboard.web import create_web_app
from ops.research_capture import book_event, captured_opportunity
from portfolio_research import main


def test_absent_registry_is_not_created(tmp_path):
    root = tmp_path / 'absent'
    assert read_portfolio_summary(root)['status'] == 'not_started'
    assert not root.exists()


def test_rejected_opportunity_preserves_identity_and_missing_context():
    item = {'signal_time_ms': 10000, 'opportunity_id': 'same', 'candidate_id': 'rejected',
            'symbol': 'BTC/USDT', 'exchange': 'binance', 'status': 'missing_flow',
            'method': 'order_flow', 'regime': {'trend_regime': 'RANGE'},
            'regime_version': 'closed-v1', 'plan': None}
    bundle = SimpleNamespace(ohlcv={}, max_leverage=None, execution_rules={},
        funding_rate=None, funding_rate_mean=None, funding_interval_hours=None,
        next_funding_time_ms=None, mark_price_source_ms=None)
    event = captured_opportunity(item, bundle, None, 10001)
    assert event['status'] == 'missing_flow' and event['opportunity_id'] == 'same'
    assert event['metadata']['funding_rate'] is None
    assert event['plan'] is None and event['received_ms'] == 10001


def test_capture_retains_each_scoped_book_quote_including_decreasing_exchange_time():
    contracts = {'BTCUSDT': 'BTC/USDT', 'ETHUSDT': 'ETH/USDT'}
    row = {'e': 'bookTicker', 's': 'BTCUSDT', 'b': '100', 'a': '100.01',
           'B': '1', 'A': '2', 'u': 10, 'E': 10000}
    first = book_event(row, contracts, 10001)
    second = book_event({**row, 's': 'ETHUSDT', 'u': 11, 'E': 9999}, contracts, 10002)
    assert first['symbol'] == 'BTC/USDT' and second['symbol'] == 'ETH/USDT'
    assert second['event_ms'] < first['event_ms'] < second['received_ms']
    assert book_event({**row, 's': 'SOLUSDT'}, contracts, 10001) is None


def test_api_reads_saved_summaries_without_evaluation_and_rejects_writes(tmp_path, monkeypatch):
    monkeypatch.setenv('PORTFOLIO_RESEARCH_ROOT', str(tmp_path / 'absent-registry'))
    async def run():
        service = DashboardService(str(tmp_path / 'isolated.db'))
        with patch('learning.research.economic_portfolio.replay_portfolios', side_effect=AssertionError('GET replayed')), \
             patch('learning.economics.evidence.evaluate_economic_evidence', side_effect=AssertionError('GET evaluated')):
            async with TestClient(TestServer(create_web_app(service))) as client:
                response = await client.get('/api/v1/portfolio-research?method=sweep_reclaim')
                assert response.status == 200 and response.headers['Cache-Control'] == 'no-store'
                assert (await response.json())['read_only'] is True
                assert (await client.post('/api/v1/portfolio-research')).status == 405
    asyncio.run(run())
    assert not (tmp_path / 'absent-registry').exists()


def test_cli_audit_does_not_migrate_existing_database(tmp_path, capsys):
    import sqlite3
    path = tmp_path / 'empty.db'
    with sqlite3.connect(path):
        pass
    before = path.read_bytes()
    assert main(['audit', '--database', str(path)]) == 0
    assert 'no_mature_single_entry_scalp_cohort' in capsys.readouterr().out
    assert path.read_bytes() == before


def test_cli_report_is_lossless_on_legacy_console(tmp_path):
    import io
    import json
    from portfolio_research import write_report
    report = {'symbol': 'Tiếng Việt 马 🐉', 'missing': None}
    raw = io.BytesIO()
    console = io.TextIOWrapper(raw, encoding='ascii')
    output = tmp_path / 'report.json'
    with patch('sys.stdout', console):
        write_report(report, output)
    console.flush()
    assert json.loads(raw.getvalue().decode('ascii')) == report
    assert json.loads(output.read_text(encoding='utf-8')) == report


@pytest.mark.parametrize('failure', ['partial_schema', 'bad_json', 'wrong_shape', 'missing_keys'])
def test_corrupt_router_does_not_break_read_only_research_summary(tmp_path, failure):
    import sqlite3
    from app_dashboard.research import read_summary
    from config import LEARNING, ECONOMIC_LEARNING, TRADE_LIFECYCLE
    path = tmp_path / 'router.db'
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE market_router_decisions(decision_id TEXT, payload_json TEXT, '
                     'captured_at_ms INTEGER, decision_time_ms INTEGER)')
        if failure != 'partial_schema':
            conn.execute('CREATE TABLE market_router_opportunities(payload_json TEXT)')
            conn.execute('CREATE TABLE market_router_state(singleton INTEGER, payload_json TEXT)')
            payload = {'bad_json': '{broken', 'wrong_shape': '[]', 'missing_keys': '{}'}[failure]
            conn.execute('INSERT INTO market_router_decisions VALUES (?,?,1,1)', ('id', payload))
    before = path.read_bytes()
    result = read_summary(path, learning=LEARNING, economic=ECONOMIC_LEARNING,
                          policy=TRADE_LIFECYCLE)
    assert result['status'] == 'ready'
    assert result['scalp']['status'] == 'not_started'
    assert result['market_router']['status'] == 'unavailable'
    assert result['market_router']['capital_effect'] is False
    assert path.read_bytes() == before


def test_scanner_shadow_observes_range_without_writing_trade_or_capital_tables(tmp_path):
    import pandas as pd
    import config.router
    from learning.store import LearningStore
    from scanner.core import ScannerCore
    stamp = int(time.time()*1000)
    closed = stamp // 300_000 * 300_000
    frame = pd.DataFrame({'open': [100.]*32, 'high': [101.]*32,
        'low': [99.]*32, 'close': [100.]*32, 'volume': [100.]*32},
        index=pd.to_datetime([closed - 300_000*i for i in range(32, 0, -1)], unit='ms', utc=True))
    bundle = SimpleNamespace(ohlcv={'5m': frame}, quote_volume_24h=100_000,
        max_leverage=10, execution_rules={'quantity_step': .001},
        funding_rate=None, funding_interval_hours=None)
    ta = SimpleNamespace(as_of_ms=closed, trend_score=50,
        per_tf={'1h': SimpleNamespace(event_time_ms=closed // 3_600_000 * 3_600_000 - 3_600_000,
                                    adx=15, bb_bandwidth_pctile=50)})
    class Collector:
        async def get_server_time_ms(self):
            return int(time.time()*1000)
        async def fetch_fine_timeframes(self, symbol, timeframes, **kwargs):
            return {'5m': frame}
        async def fetch_taker_volume_flows(self, symbols):
            return {}
    scanner = ScannerCore.__new__(ScannerCore)
    scanner.learning = SimpleNamespace(store=LearningStore(str(tmp_path / 'shadow.db')))
    scanner.collector = Collector()
    async def run():
        cfg = replace(config.router.ROUTER, enabled=True, mode='shadow')
        with patch.object(config.router, 'ROUTER', cfg):
            scanner._schedule_router_shadow({'RANGE/USDT': ta}, {'RANGE/USDT': bundle})
            first = scanner._router_observation_task
            scanner._schedule_router_shadow({'RANGE/USDT': ta}, {'RANGE/USDT': bundle})
            assert scanner._router_observation_task is first
            await first
    asyncio.run(run())
    with scanner.learning.store._connect() as conn:
        assert conn.execute('SELECT COUNT(*) FROM market_router_opportunities').fetchone()[0] == 6
        assert conn.execute('SELECT COUNT(*) FROM paper_trades').fetchone()[0] == 0
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='paper_portfolio_positions'").fetchone() is None


def test_scanner_close_awaits_shadow_writer_before_closing_resources():
    import threading
    import config.router
    from scanner.core import ScannerCore
    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    closed = []

    class Collector:
        async def get_server_time_ms(self):
            return int(time.time()*1000)
        async def fetch_fine_timeframes(self, *args, **kwargs):
            return {}
        async def fetch_taker_volume_flows(self, *args):
            return {}
        async def close(self):
            closed.append('closed')

    class Recorder:
        def __init__(self, *args, **kwargs):
            pass
        def capture(self, *args, **kwargs):
            started.set()
            assert release.wait(10), 'Test did not release the shadow writer'
            finished.set()
            return {'captured': 6}

    async def run():
        scanner = ScannerCore.__new__(ScannerCore)
        scanner.learning = SimpleNamespace(store=object())
        scanner.collector = scanner.sentiment = scanner.market_data = Collector()
        scanner._executor = SimpleNamespace(shutdown=lambda **kwargs: None)
        cfg = replace(config.router.ROUTER, enabled=True, mode='shadow')
        closer = None
        try:
            with patch.object(config.router, 'ROUTER', cfg), \
                 patch('learning.capture.market_producers.select_observation_symbols', return_value=['X/USDT']), \
                 patch('learning.capture.market_router.observe_market', return_value=[]), \
                 patch('learning.capture.market_router.prepare_evidence_cells', return_value=None), \
                 patch('learning.capture.market_router.route', return_value=None), \
                 patch('learning.capture.market_router.ShadowRecorder', Recorder):
                scanner._schedule_router_shadow({'X/USDT': object()},
                    {'X/USDT': SimpleNamespace(ohlcv={})})
                assert await asyncio.to_thread(started.wait, 5)
                closer = asyncio.create_task(scanner.close())
                await asyncio.sleep(.02)
                assert not closer.done() and not finished.is_set() and not closed
                release.set()
                await asyncio.wait_for(closer, 5)
                assert finished.is_set() and len(closed) == 3
        finally:
            release.set()
            if closer is not None:
                await asyncio.gather(closer, return_exceptions=True)
    asyncio.run(run())
