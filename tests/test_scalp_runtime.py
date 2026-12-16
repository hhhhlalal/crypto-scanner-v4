import asyncio
from dataclasses import replace
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from config import LIVE_PRICES, EXCHANGE
from config.execution import ExecutionConfig
from learning.store import LearningStore
from learning.paper_trade_tracker import PaperTradeTracker
from learning.scalp_replay import replay_events, forward_report
from scanner.scalp_execution import ScalpExecutionService, percentiles
from scanner.core import ScannerCore


class ScalpRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = LearningStore(self.tmp.name + '/test.db')
        self.tracker = PaperTradeTracker(self.store)

    async def test_book_ticks_are_not_coalesced(self):
        service = ScalpExecutionService(self.store, SimpleNamespace(), tracker=self.tracker)
        service.watched = {'BTCUSDT'}
        with patch('scanner.scalp_execution.now_ms', return_value=10000):
            for index, bid in enumerate((100, 98, 100)):
                await service.accept({'e': 'bookTicker', 's': 'BTCUSDT', 'E': 10000, 'u': index+1, 'b': str(bid), 'a': str(bid+.01)})
        self.assertEqual(service.queue.qsize(), 3)
        self.assertEqual([service.queue.get_nowait()[0]['bid'] for _ in range(3)], [100, 98, 100])

    async def test_scalp_only_bypasses_sentiment_and_swing(self):
        scanner = ScannerCore.__new__(ScannerCore)
        scanner.collector = SimpleNamespace(get_server_time_ms=AsyncMock(return_value=1900000000000), fetch_universe=AsyncMock(return_value={}))
        scanner._compute_ta_pool = AsyncMock(return_value={})
        scanner._run_scalp_pass = AsyncMock(return_value=[])
        scanner.learning = None
        with patch('scanner.core.EXECUTION', ExecutionConfig(trading_mode='SCALP_ONLY', max_scalp_symbols=2)):
            result = await scanner.run_cycle(['BTC/USDT', 'ETH/USDT', 'SOL/USDT'])
        self.assertEqual(result.trade_setups, [])
        self.assertEqual(scanner.collector.fetch_universe.await_args.args[0], ['BTC/USDT', 'ETH/USDT'])

    def test_arrival_order_replay_and_forward_sample_gate(self):
        stamp = 1900000000000
        events = [
            {'kind': 'setup', 'symbol': 'BTC/USDT', 'received_ms': stamp, 'confirmed': True,
             'plan': {'side': 'LONG', 'entry': 100, 'stop_loss': 99, 'take_profit': 102, 'risk_reward': 2,
                      'basis': 'replay', 'entry_low': 99.9, 'entry_high': 100.1}},
            {'kind': 'quote', 'symbol': 'BTC/USDT', 'event_ms': stamp+2, 'received_ms': stamp+2, 'bid': 100, 'ask': 100.01},
            {'kind': 'quote', 'symbol': 'BTC/USDT', 'event_ms': stamp+1, 'received_ms': stamp+3, 'bid': 98, 'ask': 98.01},
            {'kind': 'quote', 'symbol': 'BTC/USDT', 'event_ms': stamp+4, 'received_ms': stamp+4, 'bid': 102.1, 'ask': 102.11},
        ]
        result = replay_events(self.tracker, events)
        self.assertEqual(result['filled'], 1)
        self.assertEqual(result['exited'], 1)
        self.assertEqual(result['rejected_quotes'], 1)
        report = forward_report(self.store)
        self.assertEqual(report['closed'], 1)
        self.assertFalse(report['sample_gate_met'])
        self.assertFalse(report['auto_promote'])

    def test_latency_percentiles_and_bad_mode(self):
        self.assertEqual(percentiles(range(100))['p95'], 94)
        with self.assertRaises(ValueError):
            ExecutionConfig(trading_mode='LIVE')
