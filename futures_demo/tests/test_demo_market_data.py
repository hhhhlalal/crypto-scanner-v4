"""Mechanism fixtures only: never market labels or account fills."""
import asyncio
from copy import deepcopy
from dataclasses import replace
import io,json
from pathlib import Path
import tempfile
from types import SimpleNamespace as N
import unittest
from unittest.mock import patch,AsyncMock
import urllib.request

from futures_demo import demo_market_data as dm,binance_preview as bp,scanner_recorder as sr
from futures_demo.tests.test_binance_preview import RULES

NOW=1796558400000+30000
STEPS={'15m':900000,'1h':3600000,'4h':14400000,'1d':86400000}


class FixtureClient:
    def __init__(self,missing=None,future=False):self.requests=[];self.missing=missing;self.future=future
    def get(self,path,**q):
        request=urllib.request.Request(bp.HOST+path+('?' +dm.urllib.parse.urlencode(q) if q else ''))
        dm.validate_request(request)
        self.requests.append(dict(source=bp.HOST,path=path,query=q,status=200))
        if path==self.missing:raise dm.MissingInput(path+': Demo HTTP 404')
        raw=q.get('symbol')
        if path=='/fapi/v1/time':return dict(serverTime=NOW)
        if path=='/fapi/v1/exchangeInfo':return dict(symbols=[dict(symbol=s,status='TRADING',contractType='PERPETUAL',quoteAsset='USDT',filters=[dict(filterType=k,**v) for k,v in RULES.items()]) for s in bp.SYMBOLS])
        if path=='/fapi/v1/fundingInfo':return [dict(symbol=s,fundingIntervalHours=8,adjustedFundingRateCap='.0075',adjustedFundingRateFloor='-.0075') for s in bp.SYMBOLS]
        if path=='/fapi/v1/klines':
            step=STEPS[q['interval']];current=NOW//step*step
            # Deliberately include the currently open candle. The normalizer
            # must exclude it before TA even if its price is extreme.
            return [[current-(249-i)*step,100,101,99,100,10] if i<249 else [current,100,9999,99,999,10] for i in range(250)]
        if path=='/fapi/v1/ticker/24hr':return dict(symbol=raw,lastPrice='100',quoteVolume='100000000',priceChangePercent='1',closeTime=NOW)
        if path=='/fapi/v1/premiumIndex':return dict(symbol=raw,markPrice='100',indexPrice='100',lastFundingRate='.0001',time=NOW+100000 if self.future else NOW,nextFundingTime=NOW+28800000)
        if path=='/fapi/v1/fundingRate':return [dict(symbol=raw,fundingTime=(NOW//28800000-5+i)*28800000,fundingRate='.0001',markPrice='100') for i in range(6)]
        if path=='/futures/data/openInterestHist':return [dict(timestamp=(NOW//300000-5+i)*300000,sumOpenInterest=str(100+i),sumOpenInterestValue=str(10000+i*100)) for i in range(6)]
        if path=='/futures/data/globalLongShortAccountRatio':return [dict(timestamp=NOW//3600000*3600000,longShortRatio='1.2')]
        if path=='/futures/data/takerlongshortRatio':return [dict(timestamp=(NOW//900000-4+i)*900000,buyVol='100',sellVol='50') for i in range(5)]
        if path=='/fapi/v1/depth':return dict(E=NOW,T=NOW,lastUpdateId=7,bids=[['99.9','10']],asks=[['100.1','10']])
        raise AssertionError('Unexpected endpoint '+path)


class DemoTransportTests(unittest.TestCase):
    def test_origin_scope_methods_credentials_and_redirect_guard(self):
        good=bp.HOST+'/fapi/v1/klines?symbol=BTCUSDT&interval=15m&limit=250&endTime=1000'
        dm.validate_request(urllib.request.Request(good))
        cases=[urllib.request.Request(good.replace('demo-fapi','fapi')),
               urllib.request.Request(good.replace('demo-fapi.binance.com','demo-fapi.binance.com.evil')),
               urllib.request.Request(good,method='POST'),urllib.request.Request(good,data=b'x',method='GET'),
               urllib.request.Request(good,headers={'X-MBX-APIKEY':'dummy'}),
               urllib.request.Request(good,headers={'Cookie':'dummy'}),
               urllib.request.Request(good+'&signature=dummy'),
               urllib.request.Request(bp.HOST+'/fapi/v1/order?symbol=BTCUSDT'),
               urllib.request.Request(good.replace('BTCUSDT','SOLUSDT')),
               urllib.request.Request(good.replace('limit=250','limit=1001'))]
        client=dm.PublicClient()
        for request in cases:
            with patch.object(dm.urllib.request,'build_opener') as socket:
                with self.assertRaises((bp.Reject,ValueError)):dm.validate_request(request)
                socket.assert_not_called()
        self.assertIsNone(bp.NoRedirect().redirect_request(None,None,302,'',{},'https://fapi.binance.com/fapi/v1/time'))
        with patch.object(dm.urllib.request,'build_opener') as socket:
            with self.assertRaises(bp.Reject):client.get('/fapi/v1/order',symbol='BTCUSDT')
            socket.assert_not_called()

    def test_clock_timeout_is_scoped_and_reports_observed_stage(self):
        for path, timeout in [('/fapi/v1/time', 15), ('/fapi/v1/exchangeInfo', 8)]:
            client = dm.PublicClient()
            with patch.object(dm.urllib.request, 'build_opener') as opener:
                opener.return_value.open.side_effect = dm.urllib.error.URLError(TimeoutError())
                with self.assertRaisesRegex(dm.MissingInput, 'timeout during open'):
                    client.get(path)
                self.assertEqual(opener.return_value.open.call_count, 1)
                self.assertEqual(opener.return_value.open.call_args.kwargs['timeout'], timeout)
                self.assertEqual(client.requests[0]['reason_class'], 'TimeoutError')

    def test_http_failure_has_no_retry_or_other_destination(self):
        client=dm.PublicClient()
        error=dm.urllib.error.HTTPError(bp.HOST+'/fapi/v1/time',404,'missing',{},None)
        with patch.object(dm.urllib.request,'build_opener') as opener:
            opener.return_value.open.side_effect=error
            with self.assertRaises(dm.MissingInput):client.get('/fapi/v1/time')
        self.assertEqual(opener.return_value.open.call_count,1)
        self.assertEqual(client.requests[0]['source'],bp.HOST)
        self.assertEqual(client.requests[0]['status'],404)


class DemoCollectorTests(unittest.IsolatedAsyncioTestCase):
    async def test_book_after_concurrent_clock_requires_one_fresh_exchange_time(self):
        for fresh, valid in [(NOW + 150, True), (NOW + 2200, False), (NOW, False), (NOW - 1, False)]:
            client = FixtureClient()
            original = client.get
            clocks = []
            def get(path, **query):
                row = original(path, **query)
                if path == '/fapi/v1/time':
                    clocks.append(path)
                    return dict(serverTime=fresh if len(clocks) == 3 else NOW)
                if path == '/fapi/v1/depth' and query['symbol'] == 'ETHUSDT':
                    row['E'] += 113
                return row
            client.get = get
            collector = dm.DemoPublicCollector(client)
            if valid:
                self.assertEqual(await collector.get_server_time_ms(), fresh)
                self.assertEqual(collector._snapshot['input_cutoff_ms'], NOW)
            else:
                with self.assertRaises(dm.MissingInput):
                    await collector.get_server_time_ms()
            self.assertEqual(len(clocks), 3)

    async def test_atomic_replacement_has_new_books_or_no_snapshot(self):
        for mode in ['fresh', 'stale', 'future', 'mixed', 'crossed', 'first_crossed']:
            client = FixtureClient()
            original = client.get
            counts = {}
            def get(path, **query):
                row = original(path, **query)
                key = (path, query.get('symbol'))
                counts[key] = counts.get(key, 0) + 1
                if path == '/fapi/v1/time' and counts[key] == 3:
                    return dict(serverTime=NOW + 6000)
                if path == '/fapi/v1/depth':
                    if counts[key] == 1:
                        row['E'] += 45
                        if mode == 'first_crossed':
                            row['asks'] = row['bids']
                    else:
                        row.update(E=NOW + 5900, lastUpdateId=88)
                        if mode == 'mixed':
                            if query['symbol'] == 'BTCUSDT':
                                f = dm.InputFailure(bp.HOST,path,'BTCUSDT',None,'transport_timeout','read')
                                raise dm.InputBatchError([f], 'fixture timeout')
                            raise dm.MissingInput('invalid fixture response')
                        if mode == 'crossed':
                            row['asks'] = row['bids']
                        if mode == 'stale':
                            row['E'] = NOW
                        if mode == 'future':
                            row['E'] = NOW + 6001
                return row
            client.get = get
            collector = dm.DemoPublicCollector(client)
            if mode == 'fresh':
                self.assertEqual(await collector.get_server_time_ms(), NOW + 6000)
                books = await collector.fetch_order_books(list(bp.SYMBOLS.values()))
                self.assertTrue(all(b['nonce'] == 88 for b in books.values()))
                self.assertEqual(collector.cohort_provenance()['final_batch_attempt'], 2)
            else:
                with self.assertRaises(dm.MissingInput) as caught:
                    await collector.get_server_time_ms()
                self.assertFalse(collector.audit()['ready'])
                if mode == 'mixed':
                    self.assertFalse(caught.exception.only_transport_timeouts)
            attempts = 1 if mode == 'first_crossed' else 2
            self.assertEqual(counts[('/fapi/v1/time',None)], attempts + 1)
            for raw in bp.SYMBOLS:
                self.assertEqual(counts[('/fapi/v1/depth',raw)], attempts)

    async def test_complete_cohort_uses_native_normalizers_and_only_closed_bars(self):
        client=FixtureClient();c=dm.DemoPublicCollector(client)
        cutoff=await c.get_server_time_ms()
        bundles=await c.fetch_universe(list(bp.SYMBOLS.values()),False,as_of_ms=cutoff)
        self.assertEqual(cutoff,NOW)
        for bundle in bundles.values():
            self.assertEqual(set(bundle.ohlcv),dm.TF)
            for tf,frame in bundle.ohlcv.items():
                self.assertLessEqual(int(frame.index[-1].timestamp()*1000)+STEPS[tf],cutoff)
                self.assertNotIn(999,frame.close.tolist())
            # Preliminary scoring stays neutral in exactly the same staged API.
            self.assertIsNone(bundle.funding_rate)
        symbols=list(bp.SYMBOLS.values())
        derivatives=await c.fetch_derivatives(symbols)
        for v in derivatives.values():self.assertAlmostEqual(v['open_interest_change_pct'],5)
        self.assertTrue(all(v['funding_interval_source']=='exchange' for v in derivatives.values()))
        flows=await c.fetch_taker_volume_flows(symbols)
        self.assertTrue(all(f.quality=='complete_closed_intervals' and f.window_end_ms<=cutoff for f in flows.values()))
        self.assertTrue(c.audit()['ready']);self.assertFalse(c.audit()['ccxt_exchange_constructed'])
        self.assertTrue(all(r['source']==bp.HOST for r in client.requests))
        with self.assertRaises(dm.MissingInput):await c.fetch_universe(symbols,as_of_ms=cutoff+1)
        await c.close()

    async def test_missing_mandatory_input_invalidates_whole_cycle_no_neutral_replacement(self):
        for path in ['/futures/data/takerlongshortRatio','/futures/data/openInterestHist','/futures/data/globalLongShortAccountRatio','/fapi/v1/fundingRate']:
            c=dm.DemoPublicCollector(FixtureClient(missing=path))
            with self.assertRaises(dm.MissingInput) as error:await c.get_server_time_ms()
            self.assertIn(path,str(error.exception));self.assertFalse(c.audit()['ready'])
            with self.assertRaises(dm.MissingInput):await c.fetch_derivatives(list(bp.SYMBOLS.values()))

    async def test_clock_estimate_uses_only_final_time_request_rtt(self):
        c=dm.DemoPublicCollector(FixtureClient())
        with patch.object(dm.time,'time_ns',side_effect=[NOW*1000000,(NOW+100)*1000000]):
            await c.get_server_time_ms()
        self.assertEqual(c.clock_skew_ms,-50)

    async def test_no_local_clock_fallback_when_demo_time_is_missing(self):
        c=dm.DemoPublicCollector(FixtureClient(missing='/fapi/v1/time'))
        with self.assertRaises(dm.MissingInput):await c.get_server_time_ms()
        self.assertEqual(len(c.client.requests),1)
        self.assertFalse(c.audit()['ready'])

    async def test_future_premium_cannot_enter_features(self):
        c=dm.DemoPublicCollector(FixtureClient(future=True))
        with self.assertRaises(dm.MissingInput):await c.get_server_time_ms()
        self.assertTrue(any('timestamp' in s or 'time' in s for s in c.audit()['missing_inputs']))

    async def test_fractional_source_timestamp_is_not_rounded_into_the_past(self):
        class BadClock(FixtureClient):
            def get(self,path,**q):
                value=super().get(path,**q)
                if path=='/fapi/v1/premiumIndex':value['time']=NOW+.5
                return value
        c=dm.DemoPublicCollector(BadClock())
        with self.assertRaises(dm.MissingInput):await c.get_server_time_ms()
        self.assertFalse(c.audit()['ready'])

    async def test_stale_ticker_or_settled_history_is_not_relabelled_fresh(self):
        for route in ['/fapi/v1/ticker/24hr','/fapi/v1/fundingRate']:
            class Stale(FixtureClient):
                def get(self,path,**q):
                    value=super().get(path,**q)
                    if path==route:
                        if isinstance(value,list):
                            for r in value:r['fundingTime']-=10*86400000
                        else:value['closeTime']-=120000
                    return value
            c=dm.DemoPublicCollector(Stale())
            with self.assertRaises(dm.MissingInput):await c.get_server_time_ms()
            self.assertFalse(c.audit()['ready'])

    async def test_wrong_symbol_aggregate_is_not_used_for_requested_contract(self):
        class WrongSymbol(FixtureClient):
            def get(self,path,**q):
                value=super().get(path,**q)
                if path=='/futures/data/openInterestHist':
                    for r in value:r['symbol']='SOLUSDT'
                return value
        c=dm.DemoPublicCollector(WrongSymbol())
        with self.assertRaises(dm.MissingInput):await c.get_server_time_ms()
        self.assertFalse(c.audit()['ready'])

    async def test_previous_valid_cohort_not_reused_after_failure(self):
        client=FixtureClient();c=dm.DemoPublicCollector(client)
        await c.get_server_time_ms();client.missing='/fapi/v1/klines'
        with self.assertRaises(dm.MissingInput):await c.get_server_time_ms()
        self.assertFalse(c.audit()['ready'])
        with self.assertRaises(dm.MissingInput):await c.fetch_order_books(list(bp.SYMBOLS.values()))

    async def test_recorder_factory_never_constructs_normal_collector(self):
        from config import LEARNING
        import scanner_core
        with tempfile.TemporaryDirectory() as directory,patch.object(scanner_core,'DataCollector',side_effect=AssertionError('production collector instantiated')):
            scanner,tracker=sr.build_runtime(directory)
            self.assertIsInstance(scanner.collector,dm.DemoPublicCollector)
            self.assertEqual(scanner.collector.market_data_origin,bp.HOST)
            await scanner.close()

    async def test_default_scanner_constructor_unchanged_and_injection_requires_opt_in(self):
        from config import LEARNING
        import scanner_core
        collector=N(close=AsyncMock())
        with patch.object(scanner_core,'DataCollector',return_value=collector) as factory:
            scanner=scanner_core.ScannerCore(learning_config=replace(LEARNING,enabled=False))
            factory.assert_called_once_with()
            await scanner.close()
        with self.assertRaises(ValueError):scanner_core.ScannerCore(market_collector=N(public_only=True),learning_config=replace(LEARNING,enabled=False))

    async def test_actual_scanner_entrypoint_with_complete_fixture_is_offline_only(self):
        client=FixtureClient()
        with tempfile.TemporaryDirectory() as directory,patch.object(sr,'DemoPublicCollector',return_value=dm.DemoPublicCollector(client)):
            scanner,tracker=sr.build_runtime(directory)
            try:
                cycle=await scanner.run_cycle(symbols=list(bp.SYMBOLS.values()),record_learning=False)
                self.assertEqual(cycle.symbols_scanned,2)
                self.assertEqual(cycle.symbols_failed,0)
                self.assertEqual(cycle.as_of_ms,NOW)
                self.assertTrue(cycle.setup_pipeline_complete)
                with patch.object(scanner, '_finalize_trade_setups', side_effect=dm.MissingInput('fixture finalizer')):
                    failed = await scanner.run_cycle(symbols=list(bp.SYMBOLS.values()), record_learning=False)
                self.assertEqual(failed.symbols_scanned, 2)
                self.assertEqual(failed.symbols_failed, 0)
                self.assertFalse(failed.setup_pipeline_complete)
            finally:await scanner.close()
        self.assertTrue(all(r['source']==bp.HOST for r in client.requests))


class ProvenanceTests(unittest.TestCase):
    def test_recorder_refuses_resume_of_old_or_unassigned_market_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)/'new';r=sr.Recorder(root)
            from learning.store import LearningStore
            LearningStore(str(root/'paper.db'));r.close()
            events=[json.loads(line) for line in (root/'arrival.jsonl').read_text().splitlines()]
            self.assertEqual(events[0]['market_data_origin'],bp.HOST)
            events[0].pop('market_data_origin')
            raw=('\n'.join(json.dumps(e) for e in events)+'\n').encode();(root/'arrival.jsonl').write_bytes(raw)
            from hashlib import sha256
            (root/'receipt.json').write_text(json.dumps(dict(input_sha256=sha256(raw).hexdigest())))
            with self.assertRaises(bp.Reject):sr.Recorder(root,resume=True)


if __name__=='__main__':unittest.main()
