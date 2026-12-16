import asyncio
from dataclasses import replace
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from config.observability import DerivativeObserverConfig
from market.derivative_observer import DerivativeObserver, normalize_oi_history, read_derivatives
from learning.store import LearningStore
from data_collector.derivatives import fetch_open_interest, funding_context, fetch_derivatives
from utils.rate_limiter import AsyncRateLimiter


NOW = 1900000200000


def history():
    return [{'timestamp': NOW-(5-i)*300000, 'openInterestAmount': 100+i,
             'openInterestValue': 10000+i*100} for i in range(6)]


class DerivativeQualityTests(unittest.TestCase):
    def test_history_sorted_same_units_actual_window_and_zero_preserved(self):
        rows = list(reversed(history()))
        out = normalize_oi_history(rows, now_ms=NOW)
        self.assertAlmostEqual(out['oi_change_pct'], 5)
        self.assertEqual(out['window_ms'], 25*60*1000)
        self.assertEqual(out['unit'], 'amount')
        self.assertEqual(out['source_time_ms'], NOW)
        self.assertEqual(out, normalize_oi_history(rows+[rows[0]], now_ms=NOW))
        rows[0]['openInterestAmount'] = 0
        self.assertEqual(normalize_oi_history(rows, now_ms=NOW)['oi_change_pct'], -100)

    def test_no_mixed_units_gaps_invalid_or_future_timestamps(self):
        cases = []
        mixed = history()
        mixed[0]['openInterestAmount'] = None
        mixed[1]['openInterestValue'] = None
        cases.append((mixed, 'inconsistent_units_or_values'))
        cases.append((history()[1:3]+history()[4:], 'gapped_window'))
        future = history()
        future[-1]['timestamp'] = NOW+1
        cases.append((future, 'invalid_timestamp'))
        missing = history()
        missing[0].pop('timestamp')
        cases.append((missing, 'invalid_timestamp'))
        conflict = history()+[dict(history()[0], openInterestAmount=999)]
        cases.append((conflict, 'conflicting_duplicate'))
        for rows, reason in cases:
            with self.subTest(reason=reason):
                out = normalize_oi_history(rows, now_ms=NOW)
                self.assertIsNone(out['oi_change_pct'])
                self.assertEqual(out['quality'], reason)

    def test_notional_only_is_explicit_and_zero_baseline_cannot_divide(self):
        rows = history()
        for row in rows:
            row.pop('openInterestAmount')
        self.assertEqual(normalize_oi_history(rows, now_ms=NOW)['unit'], 'quote_value')
        rows[0]['openInterestValue'] = 0
        self.assertEqual(normalize_oi_history(rows, now_ms=NOW)['quality'], 'zero_baseline')

    def test_funding_timestamp_is_not_next_settlement_time(self):
        context = funding_context(None, {'lastFundingRate': '0', 'time': NOW,
            'nextFundingTime': NOW+3600000}, {}, [])
        self.assertEqual(context['funding_rate_source_ms'], NOW)
        self.assertEqual(context['funding_interval_source'], 'default')
        missing = funding_context(None, {'lastFundingRate': '.001', 'nextFundingTime': NOW+1000}, {}, [])
        self.assertIsNone(missing['funding_rate_source_ms'])


class DerivativeWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = LearningStore(self.tmp.name+'/paper.db')
        self.payload = {'funding_rate': 0.0001, 'funding_rate_source_ms': NOW,
            'funding_interval_hours': 8, 'funding_interval_source': 'exchange',
            'oi_observation': normalize_oi_history(history(), now_ms=NOW)}
        self.collector = SimpleNamespace(fetch_derivatives=AsyncMock(return_value={'BTC/USDT': self.payload}))
        self.config = DerivativeObserverConfig(enabled=True, max_symbols=1)

    def observer(self, **kwargs):
        return DerivativeObserver(self.store, self.collector, lambda: ['BTC/USDT', 'BTC/USDT', 'ETH/USDT'],
            config=self.config, exchange='binance', **kwargs)

    async def test_worker_bounded_shadow_and_cache_cannot_renew_source_age(self):
        with patch('market.derivative_observer.time.time', return_value=NOW/1000):
            await self.observer().cycle()
        self.collector.fetch_derivatives.assert_awaited_once_with(['BTC/USDT'])
        fresh = read_derivatives(self.store, now_ms=NOW)
        self.assertTrue(fresh['rows'][0]['funding']['data_quality']['usable'])
        with patch('market.derivative_observer.time.time', return_value=(NOW+700000)/1000):
            await self.observer().cycle()  # Same cached source values, newer receipt.
        old = read_derivatives(self.store, now_ms=NOW+700000)
        self.assertFalse(old['heartbeat_stale'])
        self.assertEqual(old['rows'][0]['funding']['data_quality']['status'], 'stale')
        self.assertFalse(old['rows'][0]['open_interest']['change_usable'])
        future = read_derivatives(self.store, now_ms=NOW-1)
        self.assertEqual(future['rows'][0]['funding']['data_quality']['status'], 'future')
        with self.store._connect() as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM paper_trades').fetchone()[0], 0)

    async def test_disabled_or_testnet_never_calls_production(self):
        self.assertIsNone(await self.observer(testnet=True).cycle())
        self.config = replace(self.config, enabled=False)
        self.assertIsNone(await self.observer().cycle())
        self.collector.fetch_derivatives.assert_not_awaited()

    async def test_failure_publishes_error_and_no_fake_values(self):
        self.collector.fetch_derivatives.side_effect = TimeoutError('network')
        with self.assertLogs('derivative_observer', level='WARNING'):
            out = await self.observer().cycle()
        self.assertEqual(out['state'], 'error')
        self.assertEqual(out['rows'], [])

    async def test_collector_exposes_oi_provenance(self):
        c = SimpleNamespace(exchange=SimpleNamespace(has={'fetchOpenInterestHistory': True},
            fetch_open_interest_history=AsyncMock()), _limiter=AsyncRateLimiter(),
            _exchange_call=AsyncMock(return_value=history()))
        with patch('data_collector.derivatives.time.time', return_value=NOW/1000):
            result = await fetch_open_interest(c, 'BTC/USDT')
        self.assertEqual(result['window_ms'], 1500000)
        self.assertEqual(result['source_time_ms'], NOW)

    async def test_refreshing_funding_does_not_refresh_cached_oi_timestamp(self):
        import time
        from config import EXCHANGE
        c = SimpleNamespace(_derivatives_cache={'BTC/USDT': (time.monotonic(), self.payload)},
            exchange=SimpleNamespace(market=lambda _: {'id': 'BTCUSDT'}))
        with patch('data_collector.EXCHANGE', replace(EXCHANGE, exchange_id='binance')):
            with patch('data_collector.derivatives.fetch_binance_funding_snapshot', AsyncMock(return_value={
                'BTCUSDT': {'lastFundingRate': '.0002', 'time': NOW+60000}})):
                with patch('data_collector.derivatives.fetch_binance_funding_info', AsyncMock(return_value={})):
                    result = await fetch_derivatives(c, ['BTC/USDT'])
        self.assertEqual(result['BTC/USDT']['funding_rate_source_ms'], NOW+60000)
        self.assertEqual(result['BTC/USDT']['oi_observation']['source_time_ms'], NOW)

    async def test_cancellation_while_throttled_does_not_leak_capacity(self):
        limiter = AsyncRateLimiter(max_concurrent=1, min_interval_ms=0)
        entered_sleep = asyncio.Event()

        async def pause(_):
            entered_sleep.set()
            await asyncio.Event().wait()

        async with limiter:
            pass
        limiter._min_interval = 100
        with patch('utils.rate_limiter.asyncio.sleep', side_effect=pause):
            pending = asyncio.create_task(limiter.__aenter__())
            await asyncio.wait_for(entered_sleep.wait(), 1)
            pending.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await pending
        limiter._min_interval = 0
        await asyncio.wait_for(limiter.__aenter__(), 1)
        await limiter.__aexit__(None, None, None)
