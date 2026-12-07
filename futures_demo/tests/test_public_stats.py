"""Offline mechanism fixtures; not realtime training samples."""
import asyncio
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import urllib.request
from futures_demo import demo_market_data as dm, scanner_recorder as sr, binance_preview as bp
from futures_demo.tests.test_demo_market_data import FixtureClient, NOW

class PublicScopeTests(unittest.TestCase):
    def url(self,path,symbol='BTCUSDT'):
        period,limit=dm.PUBLIC_STATS[path]
        return dm.PUBLIC_STATS_ORIGIN+path+'?'+dm.urllib.parse.urlencode(dict(symbol=symbol,period=period,limit=limit,endTime=NOW))
    def test_exact_six_pairs_and_default_demo_only(self):
        for path in dm.PUBLIC_STATS:
            for symbol in bp.SYMBOLS:
                u=self.url(path,symbol)
                dm.validate_request(urllib.request.Request(u),public_stats=True)
                with self.assertRaises(bp.Reject):dm.validate_request(urllib.request.Request(u))
                with self.assertRaises(bp.Reject):dm.validate_request(urllib.request.Request(u.replace('fapi.binance.com','demo-fapi.binance.com')),public_stats=True)
        self.assertFalse(dm.PublicClient().public_stats)
        for path in set(dm.PATHS)-set(dm.PUBLIC_STATS):self.assertEqual(dm.origin_for(path,True),bp.HOST)
    def test_no_other_production_path_symbol_query_method_header_or_origin(self):
        u=self.url('/futures/data/openInterestHist')
        urls=[u.replace('BTCUSDT','SOLUSDT'),u+'&signature=x',u+'&symbol=ETHUSDT',u.replace('period=5m','period=1h'),u.replace('limit=6','limit=7'),u.replace('endTime=','startTime='),u.replace('https:','http:'),u.replace('fapi.binance.com','fapi.binance.com:443'),u.replace('fapi.binance.com','fapi.binance.com.evil'),u+'#x',dm.PUBLIC_STATS_ORIGIN+'/fapi/v1/time',dm.PUBLIC_STATS_ORIGIN+'/fapi/v1/order']
        hidden=urllib.request.Request(u);hidden.add_unredirected_header('Authorization','dummy')
        reqs=[hidden]+[urllib.request.Request(v) for v in urls]+[urllib.request.Request(u,method='POST'),urllib.request.Request(u,data=b'x',method='GET')]+[urllib.request.Request(u,headers={h:'dummy'}) for h in ['Authorization','X-MBX-APIKEY','Cookie','Proxy-Authorization','Host']]
        for req in reqs:
            with self.subTest(url=req.full_url,method=req.get_method()):
                with self.assertRaises((ValueError,bp.Reject)):dm.validate_request(req,public_stats=True)
    def test_first_observed_is_not_refreshed_and_revisions_have_distinct_provenance(self):
        c=dm.PublicClient(public_stats=True)
        payload=[dict(timestamp=NOW-300000,sumOpenInterest='100',sumOpenInterestValue='10000')]
        class Response:
            status=200;headers={'Content-Type':'application/json'}
            def __enter__(self):return self
            def __exit__(self,*a):pass
            def read(self,*a):return json.dumps(payload).encode()
        q=dict(symbol='BTCUSDT',period='5m',limit=6,endTime=NOW)
        with patch.object(dm.urllib.request,'build_opener') as op,patch.object(dm.time,'time_ns',side_effect=[x*1000000 for x in [1000,1100,1200,2000,2100,2200,3000,3100,3200]]):
            op.return_value.open.return_value=Response()
            c.get('/futures/data/openInterestHist',**q);c.get('/futures/data/openInterestHist',**q)
            payload[0]['sumOpenInterest']='101';c.get('/futures/data/openInterestHist',**q)
        self.assertEqual([r['row_observations'][0]['first_observed_ms'] for r in c.requests],[1100,1100,3100])
        self.assertNotEqual(c.requests[0]['row_observations'][0]['row_sha256'],c.requests[-1]['row_observations'][0]['row_sha256'])
        self.assertTrue(all(r['source']==dm.PUBLIC_STATS_ORIGIN for r in c.requests))
    def test_resume_cannot_mix_profiles(self):
        from learning.store import LearningStore
        for mode in [False,True]:
            with tempfile.TemporaryDirectory() as directory:
                root=Path(directory)/'capture';r=sr.Recorder(root,public_stats=mode);LearningStore(str(root/'paper.db'));r.close();(root/'receipt.json').write_text(json.dumps(r.receipt()))
                with self.assertRaises(bp.Reject):sr.Recorder(root,resume=True,public_stats=not mode)
    def test_cli_default_has_no_network_or_directory(self):
        with patch.object(sr,'run_recording') as runner,patch('sys.stdout',new=io.StringIO()):
            self.assertEqual(sr.main(['--public-stats']),0);runner.assert_not_called()

class QualityTests(unittest.IsolatedAsyncioTestCase):
    async def test_opt_in_reaches_runtime_factory_through_entrypoint(self):
        import scanner_core
        with tempfile.TemporaryDirectory() as directory,patch.object(scanner_core,'DataCollector',side_effect=AssertionError('normal production collector')):
            scanner,tracker=sr.build_runtime(directory,public_stats=True)
            try:
                self.assertTrue(scanner.collector.client.public_stats)
                self.assertEqual(scanner.collector.statistics_origin,dm.PUBLIC_STATS_ORIGIN)
                self.assertEqual(scanner.collector.market_data_origin,bp.HOST)
            finally:await scanner.close()
    async def test_opt_in_forward_profile_checkpoint_and_factory(self):
        from futures_demo import forward_session as fs
        from futures_demo.tests.test_binance_preview import RULES
        from types import SimpleNamespace as N
        from unittest.mock import AsyncMock
        info=dict(symbols=[dict(symbol=s,status='TRADING',contractType='PERPETUAL',quoteAsset='USDT',filters=[dict(filterType=k,**v) for k,v in RULES.items()]) for s in bp.SYMBOLS])
        scanner=N(close=AsyncMock(),run_cycle=AsyncMock())
        with tempfile.TemporaryDirectory() as directory:
            target=Path(directory)/'forward'
            with patch.object(fs,'LEASE_DIRECTORY',Path(directory)),patch.object(fs,'build_runtime',return_value=(scanner,N())) as factory,patch.object(fs.bp,'_get',return_value=info),patch.object(fs.aiohttp,'ClientSession') as client,patch('sys.stdout',new=io.StringIO()):
                result=await fs.run_session(target,duration_seconds=0,public_stats=True)
            factory.assert_called_once_with(target,public_stats=True);client.assert_not_called()
            self.assertEqual(result['session']['statistics_origin'],dm.PUBLIC_STATS_ORIGIN)
            fs.validate_forward_resume(target,public_stats=True)
            from futures_demo import realtime_learning as learning
            with patch.object(learning.es,'replay') as legacy:
                with self.assertRaisesRegex(bp.Reject,'provenance-aware'):learning.read_session(target)
                legacy.assert_not_called()
            with self.assertRaises(bp.Reject):fs.validate_forward_resume(target)
    async def test_oi_age_gate_not_relaxed_or_relabelled_by_new_profile(self):
        for delta in [-600000,300000]:
            class Bad(FixtureClient):
                def get(self,path,**q):
                    value=super().get(path,**q)
                    if path=='/futures/data/openInterestHist':
                        for r in value:r['timestamp']+=delta
                    return value
            collector=dm.DemoPublicCollector(Bad(),public_stats=True)
            with self.assertRaises(dm.MissingInput):await collector.get_server_time_ms()
            self.assertFalse(collector.audit()['ready'])
    async def test_final_two_books_and_clock_are_concurrent_after_other_inputs(self):
        c=dm.DemoPublicCollector(FixtureClient(),public_stats=True)
        original=c._get;clock_count=0;book_count=0;ready=asyncio.Event()
        async def read(path,**q):
            nonlocal clock_count,book_count
            if path=='/fapi/v1/time':
                clock_count+=1
                if clock_count==2:
                    self.assertEqual(book_count,2);ready.set()
            if path=='/fapi/v1/depth':
                book_count+=1
                await ready.wait()
            return await original(path,**q)
        c._get=read
        await asyncio.wait_for(c.get_server_time_ms(),timeout=3)
        self.assertTrue(c.audit()['ready']);self.assertEqual(book_count,2)
        self.assertTrue(all(r['query']['limit']==100 for r in c.client.requests if r['path']=='/fapi/v1/depth'))
    async def test_provenance_selects_only_closed_taker_rows(self):
        c=dm.DemoPublicCollector(FixtureClient(),public_stats=True)
        await c.get_server_time_ms()
        c.client.latest={}
        for path in dm.PUBLIC_STATS:
            for raw in bp.SYMBOLS:
                c.client.latest[(path,raw)]=dict(received_ms=NOW+100,row_observations=[dict(source_ms=NOW//900000*900000,first_observed_ms=NOW+100,row_sha256='open'),dict(source_ms=NOW//900000*900000-900000,first_observed_ms=NOW+100,row_sha256='closed')])
        result=c.cohort_provenance()
        self.assertEqual(len(result['inputs']),6)
        for item in result['inputs']:
            if item['path'].endswith('takerlongshortRatio'):self.assertEqual([r['row_sha256'] for r in item['selected_rows']],['closed'])

class ProbeTests(unittest.IsolatedAsyncioTestCase):
    async def test_six_pairs_cutoff_and_no_future_timestamps(self):
        from futures_demo import stats_probe as probe
        class Client:
            latest={}
            def get(self,path,**q):
                if path=='/fapi/v1/time':return dict(serverTime=NOW)
                self.latest[(path,q['symbol'])]=dict(row_observations=[],sent_ms=NOW,received_ms=NOW+1,response_sha256='fixture')
                self.assert_query(q)
                return [dict(timestamp=NOW-300000)]
            def assert_query(self,q):
                assert q['symbol'] in bp.SYMBOLS and q['endTime']==NOW
        sample=await probe.sample(Client())
        self.assertEqual(len(sample['pairs']),6)
        self.assertTrue(all(r['source']==dm.PUBLIC_STATS_ORIGIN for r in sample['pairs']))
        class Future(Client):
            def get(self,path,**q):
                value=super().get(path,**q)
                return value if path=='/fapi/v1/time' else [dict(timestamp=NOW+1)]
        with self.assertRaises(dm.MissingInput):await probe.sample(Future())
    async def test_failed_probe_saves_checkpoint_and_does_not_retry(self):
        from futures_demo import stats_probe as probe
        from unittest.mock import AsyncMock
        with tempfile.TemporaryDirectory() as directory,patch.object(probe,'sample',new=AsyncMock(side_effect=dm.MissingInput('fixture missing'))) as sampling:
            result=await probe.run(Path(directory)/'probe',boundary_ms=probe.time.time_ns()//1000000,offsets=(0,))
            self.assertEqual(result['status'],'blocked');sampling.assert_awaited_once()
            self.assertTrue((Path(directory)/'probe'/'receipt.json').is_file())

if __name__=='__main__':unittest.main()
