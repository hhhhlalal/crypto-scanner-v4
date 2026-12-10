"""Offline fixtures for timeout verification and the next fresh BTC/ETH scan."""
from collections import Counter
import json
import threading
import unittest
from unittest.mock import patch
import urllib.error
import urllib.parse

from futures_demo import demo_market_data as dm
from futures_demo.tests.test_demo_market_data import FixtureClient, NOW
from futures_demo.tests.test_preprocessing_refill import Response


class PremiumTimeoutTests(unittest.IsolatedAsyncioTestCase):
    async def test_same_collector_checks_siblings_before_allowing_next_scan(self):
        native = FixtureClient()
        collector = dm.DemoPublicCollector(public_stats=True, verify_premium_timeout=True)
        counts = Counter()
        mode = 'clean'
        timed_out = threading.Event()

        def open_request(request, **kwargs):
            url = urllib.parse.urlsplit(request.full_url)
            path = url.path
            query = dict(urllib.parse.parse_qsl(url.query))
            for field in ('endTime', 'limit'):
                if field in query:
                    query[field] = int(query[field])
            key = (mode, path, query.get('symbol'))
            counts[key] += 1
            if path == '/fapi/v1/premiumIndex' and query['symbol'] == 'ETHUSDT' and mode not in {'clean', 'fresh'}:
                timed_out.set()
                raise urllib.error.URLError(TimeoutError())
            if path == '/fapi/v1/premiumIndex' and query['symbol'] == 'BTCUSDT' and mode == 'late_http':
                if not timed_out.wait(2):
                    raise AssertionError('Expected ETH to time out before BTC returns')
                raise urllib.error.HTTPError(request.full_url, 401, 'fixture', {}, None)
            if path == '/fapi/v1/ticker/24hr' and query['symbol'] == 'BTCUSDT' and mode == 'unknown':
                raise urllib.error.URLError(OSError('fixture'))
            value = native.get(path, **query)
            if path == '/fapi/v1/ticker/24hr' and query['symbol'] == 'BTCUSDT':
                if mode == 'schema':
                    value['lastPrice'] = 'NaN'
                if mode == 'stale':
                    value['closeTime'] = NOW - 60001
            if path == '/fapi/v1/premiumIndex' and query['symbol'] == 'BTCUSDT' and mode == 'funding_boundary':
                value['nextFundingTime'] = NOW + 20
            if path == '/fapi/v1/fundingRate' and query['symbol'] == 'ETHUSDT' and mode == 'missing_mark_boundary':
                for i, row in enumerate(reversed(value)):
                    row['fundingTime'] = NOW - (i+1)*28800000
            if path == '/fapi/v1/fundingInfo' and mode == 'funding_history':
                for row in value:
                    row['fundingIntervalHours'] = .001
            if path == '/fapi/v1/time' and counts[key] == 2:
                if mode == 'clock_timeout':
                    raise urllib.error.URLError(TimeoutError())
                if mode == 'funding_boundary':
                    value['serverTime'] += 20
            if path == '/fapi/v1/premiumIndex' and mode == 'fresh':
                value['markPrice'] = '101'
            return Response(json.dumps(value).encode())

        with patch.object(dm.urllib.request, 'build_opener') as opener, patch.object(
                dm.time, 'time_ns', return_value=(NOW+150)*1000000):
            opener.return_value.open.side_effect = open_request
            self.assertEqual(await collector.get_server_time_ms(), NOW)
            for mode in ['pure', 'late_http', 'schema', 'stale', 'funding_boundary',
                         'funding_history', 'missing_mark_boundary', 'clock_timeout', 'unknown']:
                with self.subTest(mode=mode):
                    timed_out.clear()
                    with self.assertRaises(dm.InputBatchError) as caught:
                        await collector.get_server_time_ms()
                    error = caught.exception
                    self.assertEqual(error.only_transport_timeouts, mode == 'pure')
                    self.assertEqual(error.checked_responses, 21 if mode == 'pure' else 0)
                    self.assertEqual(counts[(mode, '/fapi/v1/premiumIndex', 'ETHUSDT')], 1)
                    self.assertEqual(counts[(mode, '/fapi/v1/depth', 'ETHUSDT')], 0)
                    self.assertFalse(collector.audit()['ready'])
                    with self.assertRaises(dm.MissingInput):
                        await collector.fetch_derivatives(list(dm.bp.SYMBOLS.values()))
                    if mode == 'late_http':
                        self.assertIn(401, [f.http_status for f in error.failures])
                        self.assertEqual(counts[(mode, '/fapi/v1/time', None)], 1)
            mode = 'fresh'
            self.assertEqual(await collector.get_server_time_ms(), NOW)
            derivatives = await collector.fetch_derivatives(list(dm.bp.SYMBOLS.values()))
            self.assertEqual({v['mark_price'] for v in derivatives.values()}, {101})
            self.assertTrue(collector.audit()['ready'])
            self.assertEqual(collector.audit()['input_failures'], [])
            for symbol in dm.bp.SYMBOLS:
                self.assertEqual(counts[('fresh','/fapi/v1/premiumIndex',symbol)], 1)
                self.assertEqual(counts[('fresh','/fapi/v1/depth',symbol)], 1)
