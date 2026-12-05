from contextlib import redirect_stdout
import io,json
from pathlib import Path
import sys,tempfile
from types import SimpleNamespace as N
import unittest
from unittest.mock import patch, AsyncMock
from futures_demo import forward_session as fs


def payload():
    return dict(stream='btcusdt@bookTicker',data=dict(e='bookTicker',s='BTCUSDT',E=1000,T=999,u=1,b='100',a='101',B='2',A='3'))


def quote(stamp,update):
    return dict(type='quote',symbol='BTCUSDT',received_ms=stamp,event_ms=stamp,
                event_age_ms=0,update_id=update,source=fs.bp.HOST,bid='100',ask='101',bid_qty='2',ask_qty='3')


class ForwardSessionTests(unittest.TestCase):
    def setUp(self):
        # Test locks must never contend with the real foreground capture.
        self.locks=tempfile.TemporaryDirectory()
        self.lease_patch=patch.object(fs,'LEASE_DIRECTORY',Path(self.locks.name))
        self.lease_patch.start()

    def tearDown(self):
        self.lease_patch.stop();self.locks.cleanup()

    def test_overlap_lease_rejects_second_session_and_releases(self):
        with fs.session_lease():
            with self.assertRaises(fs.bp.Reject):
                with fs.session_lease():pass
        with fs.session_lease():pass

    def test_duration_cap_rejects_before_output_or_runtime(self):
        with patch.object(fs, 'Recorder') as recorder:
            for duration in [-1,7201]:
                with self.assertRaises(fs.bp.Reject):fs.asyncio.run(fs.run_session('unused',duration_seconds=duration))
        recorder.assert_not_called()
        self.assertEqual(fs.MAX_SECONDS,120*60)
        self.assertGreaterEqual(fs.MAX_EVENTS,150000)

    def test_fixed_demo_read_only_stream_and_scoped_parser(self):
        self.assertEqual(fs.validate_stream(fs.STREAM),fs.STREAM)
        for url in ['wss://fstream.binance.com/public/stream','https://demo-fapi.binance.com/fapi/v1/order',fs.STREAM+'&method=order.place']:
            with self.assertRaises(fs.bp.Reject):fs.validate_stream(url)
        q=fs.quote_from_message(payload(),1010)
        self.assertEqual((q['bid'],q['ask'],q['event_age_ms']),('100','101',10))
        self.assertEqual(q['source'],fs.bp.HOST)
        p=payload();p['data']['s']='SOLUSDT'
        with self.assertRaises(fs.bp.Reject):fs.quote_from_message(p,1010)

    def test_bad_book_or_missing_timestamp_not_synthesized(self):
        p=payload();p['data']['a']='99'
        with self.assertRaises(fs.bp.Reject):fs.quote_from_message(p,1010)
        p=payload();del p['data']['E']
        with self.assertRaises(KeyError):fs.quote_from_message(p,1010)

    def test_coverage_unions_overlap_and_includes_missing_tail(self):
        quality=fs.Quality(1000)
        quality.last['BTCUSDT']=quote(4000,1)
        quality.gaps=[dict(symbol='BTCUSDT',start_ms=0,end_ms=3000),
                      dict(symbol='ALL',start_ms=2000,end_ms=3500)]
        result=fs.coverage_statistics(quality,7000)['by_symbol']
        self.assertEqual(result['BTCUSDT']['window_ms'],6000)
        self.assertEqual(result['BTCUSDT']['unobserved_ms'],5500)
        self.assertEqual(result['ETHUSDT']['unobserved_ms'],6000)
        self.assertAlmostEqual(result['BTCUSDT']['observed_fraction'],500/6000)

    def test_continuous_path_and_any_overlap_gap(self):
        points=[quote(1000,1),quote(2000,2),quote(3000,3)]
        self.assertTrue(fs.covered_path('BTCUSDT',1000,3000,points,[]))
        self.assertFalse(fs.covered_path('BTCUSDT',1000,3000,points,[dict(symbol='BTCUSDT',start_ms=1500,end_ms=2500)]))
        self.assertFalse(fs.covered_path('BTCUSDT',1000,6000,points,[]))
        points[1]['event_ms']=9999
        self.assertFalse(fs.covered_path('BTCUSDT',1000,3000,points,[]))

    def test_quality_records_silence_and_non_increasing_update(self):
        q=fs.Quality(1000)
        self.assertEqual(q.observe(quote(1000,1)),[])
        gaps=q.observe(quote(4500,2))
        self.assertEqual(gaps[0]['reason'],'no_observed_book_update')
        q.observe(quote(4600,2))
        self.assertEqual(q.bad['duplicate_or_out_of_order'],1)
        self.assertEqual(q.quotes,3)

    def test_gap_closed_trade_never_enters_comparison(self):
        row=dict(status='closed',setup=dict(symbol='BTCUSDT'),confirmation_ms=1000,
                 exits=[dict(received_ms=3000)])
        replay=dict(setups=[row],metrics=dict(setups=1,fills=1,unmeasured_setups=0))
        events=[dict(type='dataset',funding_complete=True),quote(1000,1),quote(3000,2),
                dict(type='capture_gap',symbol='ALL',start_ms=1500,end_ms=2500,received_ms=3000)]
        with tempfile.TemporaryDirectory() as directory:
            p=Path(directory);(p/'arrival.jsonl').write_text(''.join(json.dumps(e)+'\n' for e in events))
            with patch.object(fs.es,'replay',return_value=replay) as run:
                result=fs.summarize(p,fs.Quality(1000))
            self.assertFalse(result['comparison_ran'])
            self.assertEqual(result['scoreable_closed'],0)
            self.assertEqual(run.call_count,1)
            self.assertIsNone(result['net_pnl_per_setup'])

    def test_mixed_valid_and_gapped_closes_cannot_leak_into_pair_score(self):
        rows=[dict(status='closed',setup=dict(symbol=symbol),confirmation_ms=1000,exits=[dict(received_ms=3000)])
              for symbol in ['BTCUSDT','ETHUSDT']]
        replay=dict(setups=rows,metrics=dict(setups=2,fills=2,unmeasured_setups=0))
        events=[dict(type='dataset',funding_complete=True),quote(1000,1),quote(2000,2),quote(3000,3)]
        for stamp,update in [(1000,1),(3000,2)]:
            point=quote(stamp,update);point['symbol']='ETHUSDT';events.append(point)
        events.append(dict(type='capture_gap',symbol='ETHUSDT',start_ms=1500,end_ms=2500,received_ms=3000))
        with tempfile.TemporaryDirectory() as directory:
            p=Path(directory);(p/'arrival.jsonl').write_text(''.join(json.dumps(e)+'\n' for e in events))
            with patch.object(fs.es,'replay',return_value=replay) as run:
                result=fs.summarize(p,fs.Quality(1000))
            self.assertFalse(result['comparison_ran'])
            self.assertEqual(result['scoreable_closed'],0)
            self.assertEqual(run.call_count,1)

    def test_complete_fixture_runs_only_the_locked_pair_at_two_bps(self):
        row=dict(status='closed',setup=dict(symbol='BTCUSDT'),confirmation_ms=1000,
                 exits=[dict(received_ms=3000)])
        initial=dict(setups=[row],metrics=dict(setups=1,fills=1,unmeasured_setups=0))
        events=[dict(type='dataset',funding_complete=True),quote(1000,1),quote(2000,2),quote(3000,3)]
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);(root/'arrival.jsonl').write_text(''.join(json.dumps(e)+'\n' for e in events))
            with patch.object(fs.es,'replay',side_effect=[initial,dict(metrics=dict(net_pnl_per_setup='.1')),dict(metrics=dict(net_pnl_per_setup='.2'))]) as replay:
                result=fs.summarize(root,fs.Quality(1000))
            self.assertTrue(result['comparison_ran'])
            self.assertEqual(set(result['comparison']),{'baseline','net_rr_1_0'})
            self.assertEqual(replay.call_args_list[1].kwargs,dict(filter_enabled=False,slippage_bps=fs.es.D('2')))
            self.assertEqual(replay.call_args_list[2].kwargs,dict(filter_enabled=True,slippage_bps=fs.es.D('2')))
            self.assertEqual(replay.call_count,3)

    def test_elapsed_deadline_closes_runtime_and_writes_final_cursor(self):
        from futures_demo.tests.test_binance_preview import RULES
        info=dict(symbols=[dict(symbol=s,status='TRADING',contractType='PERPETUAL',quoteAsset='USDT',
                 filters=[dict(filterType=k,**v) for k,v in RULES.items()]) for s in fs.SYMBOLS])
        scanner=N(close=AsyncMock(),run_cycle=AsyncMock())
        with tempfile.TemporaryDirectory() as directory:
            target=Path(directory)/'bounded'
            with patch.object(fs,'build_runtime',return_value=(scanner,N())), \
                 patch.object(fs.bp,'_get',return_value=info), \
                 patch.object(fs.aiohttp,'ClientSession') as client,redirect_stdout(io.StringIO()):
                result=fs.asyncio.run(fs.run_session(target,duration_seconds=0))
            client.assert_not_called()
            scanner.run_cycle.assert_not_called()
            scanner.close.assert_awaited_once()
            cursor=json.loads((target/'forward_checkpoint.json').read_text())
            self.assertTrue(cursor['final'])
            self.assertEqual(result['scoreable_closed'],0)
            self.assertFalse(result['comparison_ran'])

    def test_resume_rejects_generic_smoke_or_active_window(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            with self.assertRaises(fs.bp.Reject):fs.validate_forward_resume(root)
            (root/'forward_checkpoint.json').write_text(json.dumps(dict(format='bounded-forward-checkpoint-v1',final=False,contract_hash=fs.CONTRACT_HASH)))
            with self.assertRaises(fs.bp.Reject):fs.validate_forward_resume(root)

    def test_threshold_drift_rejected_before_runtime_or_output(self):
        with patch.object(fs.es,'MIN_NET_RR',fs.es.D('1.1')),patch.object(fs,'Recorder') as recorder:
            with self.assertRaises(fs.bp.Reject):fs.asyncio.run(fs.run_session('unused',duration_seconds=0))
        recorder.assert_not_called()

    def test_real_public_quote_fixture_normalizes_without_invented_timestamp(self):
        fixture=json.loads((Path(__file__).resolve().parents[1]/'examples'/'demo_book_ws_quote.json').read_text())
        q=fixture['quote']
        message=dict(e='bookTicker',s=q['symbol'],E=q['event_ms'],T=q['transaction_ms'],u=q['update_id'],
                     b=q['bid'],a=q['ask'],B=q['bid_qty'],A=q['ask_qty'])
        actual=fs.quote_from_message(message,q['received_ms'])
        for field in ['event_ms','received_ms','bid','ask','bid_qty','ask_qty','update_id']:
            self.assertEqual(actual[field],q[field])
        self.assertEqual(fixture['capture_kind'],'public_demo_feed_fixture_not_exchange_fill')

    def test_default_off_does_not_start_network_or_runtime(self):
        with patch.object(sys,'argv',['forward-session']),patch.object(fs.asyncio,'run') as run, \
             patch.object(fs.tempfile,'gettempdir',side_effect=AssertionError('disabled path must not probe writable tempdirs')), \
             redirect_stdout(io.StringIO()) as out:
            self.assertEqual(fs.main(),0)
        run.assert_not_called()
        self.assertEqual(json.loads(out.getvalue())['status'],'disabled')


if __name__=='__main__':unittest.main()
