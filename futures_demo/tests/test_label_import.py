"""Isolated synthetic evidence only. Nothing here is a realtime sample."""
from copy import deepcopy
from hashlib import sha256
import io,json,sqlite3,subprocess,sys,tempfile,unittest
from pathlib import Path
from contextlib import redirect_stdout
from unittest.mock import patch
from futures_demo import label_import as li, paper_lifecycle as pl, realtime_learning as rl
from futures_demo.tests.test_paper_lifecycle import partial_be,quote,proof,settlement
from futures_demo.tests.test_execution_study import setup
from futures_demo.scanner_recorder import CONTRACT,CONTRACT_HASH,STRATEGY
from learning.feature_schema import MODEL_FEATURE_ORDER,schema_metadata

BASE=1796000400000
NOW=BASE+100000


def provenance(stamp):
    cutoff=stamp-100;items=[]
    for symbol in li.bp.SYMBOLS:
        for path in li.PUBLIC_STATS:
            if path.endswith('openInterestHist'):times=[cutoff//300000*300000-i*300000 for i in reversed(range(6))]
            elif path.endswith('takerlongshortRatio'):times=[cutoff//900000*900000-i*900000 for i in reversed(range(1,5))]
            else:times=[cutoff//3600000*3600000]
            items.append(dict(symbol=symbol,path=path,source=li.PUBLIC_STATS_ORIGIN,request_cutoff_ms=cutoff,response_received_ms=stamp-5,
                selected_rows=[dict(source_ms=t,first_observed_ms=stamp-10,row_sha256='a'*64) for t in times]))
    return dict(ready=True,statistics_origin=li.PUBLIC_STATS_ORIGIN,input_cutoff_ms=cutoff,inputs=items)


def write_fixture(root,events=None,*,side='LONG',dataset='fixture-a',offset=BASE):
    root.mkdir(parents=True)
    events=deepcopy(partial_be(side) if events is None else events)
    profile=dict(market_data_origin=li.bp.HOST,statistics_origin=li.PUBLIC_STATS_ORIGIN,market_data_adapter=li.VERSION)
    header=dict(type='dataset',dataset_id=dataset,partition='synthetic_fixture',provenance='synthetic_fixture',contract_hash=CONTRACT_HASH,
                strategy_version=STRATEGY,lifecycle_policy='confirmed-partial-v1',submitted_to_matching_engine=False,**profile)
    for e in events:
        for key in ['received_ms','event_ms','created_ms','expires_ms']:
            if key in e:e[key]+=offset
        if e['type']=='setup':
            for bar in e['bars']:bar['event_time_ms']+=offset
            e.update(profile,features={k:1. for k in MODEL_FEATURE_ORDER},feature_contract=schema_metadata(),features_available_ms=e['received_ms'],
              features_as_of_ms=e['created_ms'],sample_source='synthetic_fixture',research_only=True,market_data_inputs=provenance(e['received_ms']),scanner_as_of_ms=e['received_ms']-50)
        if e['type']=='quote':e['transport']='demo_public_book_websocket'
        if e['type']=='candle':e['bar']['event_time_ms']+=offset
        if e['type']=='capture_gap':
            for k in ['start_ms','end_ms','expected_ms','actual_ms']:
                if k in e:e[k]+=offset
    events=[header,dict(type='scanner_cycle',received_ms=offset+1900,**profile),*events]
    raw=''.join(json.dumps(e)+'\n' for e in events).encode();(root/'arrival.jsonl').write_bytes(raw)
    counts=dict(setups=sum(e['type'] in {'setup','unmeasured_setup'} for e in events),demo_quotes=sum(e['type']=='quote' for e in events),cycles=1)
    end=events[-1]['received_ms']
    (root/'forward_checkpoint.json').write_text(json.dumps(dict(format='bounded-forward-checkpoint-v1',final=True,contract_hash=CONTRACT_HASH,
      segment='session-1.json',arrival_bytes=len(raw),arrival_sha256=sha256(raw).hexdigest(),last_received_ms=end,counts=counts)))
    (root/'receipt.json').write_text(json.dumps(dict(input_sha256=sha256(raw).hexdigest())))
    (root/'session-1.json').write_text(json.dumps(dict(format='bounded-forward-demo-v1',source=li.STREAM,symbols=list(li.SYMBOLS),contract_hash=CONTRACT_HASH,
      partition='new_forward_observation',unused_for_threshold_selection=True,threshold_registered_before_observation='1.0',resumed=False,
      started_ms=offset+1800,ended_ms=end,requested_seconds=120,contract=CONTRACT,maximum_quote_gap_ms=2000,counts=counts,**profile)))
    funding=proof(start=offset-20000,end=offset+30000,received=offset+50000)
    funding['nominal_funding_fixture']=False
    (root/'funding.json').write_text(json.dumps(funding))
    return root


def edit(root,name,change,rehash=False):
    path=root/name
    if name=='arrival.jsonl':
        value=[json.loads(x) for x in path.read_text().splitlines()];change(value);path.write_text(''.join(json.dumps(e)+'\n' for e in value))
        if rehash:
            raw=path.read_bytes();h=sha256(raw).hexdigest()
            edit(root,'forward_checkpoint.json',lambda x:x.update(arrival_bytes=len(raw),arrival_sha256=h))
            edit(root,'receipt.json',lambda x:x.update(input_sha256=h))
    else:
        value=json.loads(path.read_text());change(value);path.write_text(json.dumps(value))


def records(state):
    with sqlite3.connect(state/'realtime.db') as c:return [json.loads(r[0]) for r in c.execute('SELECT payload FROM demo_realtime_samples ORDER BY id')]


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name);self.session=write_fixture(self.root/'session');self.state=self.root/'cohort'
    def tearDown(self):self.temp.cleanup()
    def run_import(self,session=None,funding=True,**kw):
        session=session or self.session
        return li.import_cohort(session,self.state,'new-study',session/'funding.json' if funding else None,fixture=True,now_ms=kw.pop('now_ms',NOW),**kw)
    def test_long_short_partial_be_funding_and_idempotent_availability(self):
        for side in ['LONG','SHORT']:
            with self.subTest(side=side),tempfile.TemporaryDirectory() as d:
                s=write_fixture(Path(d)/'s',side=side);state=Path(d)/'state'
                a=li.import_cohort(s,state,'new-study',s/'funding.json',fixture=True,now_ms=NOW)
                b=li.import_cohort(s,state,'new-study',s/'funding.json',fixture=True,now_ms=NOW+1000)
                self.assertEqual((a['inserted'],b['inserted']),(1,0));r=records(state)[0]
                self.assertTrue(r['valid_terminal']);self.assertFalse(r['eligible']);self.assertFalse(r['exchange_fill_verified'])
                self.assertEqual([x['reason'] for x in r['lifecycle']['exits']],['PARTIAL_TP','BREAKEVEN_AFTER_PARTIAL'])
                self.assertEqual(r['label_available_at_ms'],NOW)
                self.assertLess(r['outcome_time_ms'],r['source_label_available_at_ms'])
                from decimal import Decimal as D
                self.assertEqual(D(r['net_usdt']),D(r['lifecycle']['gross_usdt'])-D(r['lifecycle']['fees_usdt'])-D(r['lifecycle']['funding']['cost_usdt']))
    def test_terminal_sl_tp_and_time_stop_use_original_engine(self):
        variants=[[partial_be()[0],quote(2100),quote(2300,'97.8','98')],
                  [partial_be()[0],quote(2100),quote(2300,'105.1','105.3')],
                  [partial_be()[0],quote(2100),*[quote(t,'100.1','100.3') for t in range(3000,14001,1000)]]]
        for index,events in enumerate(variants):
            with tempfile.TemporaryDirectory() as d:
                s=write_fixture(Path(d)/'s',events);state=Path(d)/'state'
                li.import_cohort(s,state,'study',s/'funding.json',fixture=True,now_ms=NOW)
                r=records(state)[0];self.assertTrue(r['valid_terminal'])
                self.assertEqual(r['lifecycle']['exits'][-1]['reason'],['SL','TP_TERMINAL','TIME_STOP'][index])
    def test_gap_missing_funding_or_coverage_never_labels(self):
        for kind in ['gap','missing','range','unknown_pnl']:
            with self.subTest(kind=kind),tempfile.TemporaryDirectory() as d:
                events=partial_be()
                if kind=='gap':events.append(dict(type='capture_gap',symbol='ETHUSDT',received_ms=4000,start_ms=2200,end_ms=2400))
                if kind=='unknown_pnl':events=events[:2]
                s=write_fixture(Path(d)/'s',events);state=Path(d)/'state'
                if kind=='range':edit(s,'funding.json',lambda f:f['windows'][0].update(start_ms=BASE+2000,pages=[dict(query=dict(symbol='ETHUSDT',startTime=BASE+2000,endTime=BASE+30000,limit=1000),rows=[])]))
                li.import_cohort(s,state,'study',s/'funding.json' if kind!='missing' else None,fixture=True,now_ms=NOW)
                r=records(state)[0];self.assertFalse(r['valid_terminal']);self.assertIsNone(r['net_usdt']);self.assertIsNone(r['label_available_at_ms'])
    def test_expired_unfilled_kept_only_with_complete_quotes_candles_funding(self):
        s=partial_be()[0];s['bars'][0]['close']=99.9
        events=[s,quote(2100),dict(type='candle',setup_id='s1',received_ms=3000,bar=dict(event_time_ms=2000,open=99.5,high=101,low=99,close=99.9,volume=1)),*[quote(t) for t in [3100,4100,5100,6100,7100]]]
        for missing in [False,True]:
            with tempfile.TemporaryDirectory() as d:
                session=write_fixture(Path(d)/'s',events if not missing else [e for e in events if e['type']!='candle']);state=Path(d)/'state'
                li.import_cohort(session,state,'study',session/'funding.json',fixture=True,now_ms=NOW)
                r=records(state)[0];self.assertFalse(r['filled']);self.assertEqual(r['valid_terminal'],not missing)
                self.assertEqual(r['net_usdt'],'0' if not missing else None)
                if not missing:
                    self.assertTrue(r['lifecycle']['funding']['complete']);self.assertTrue(r['lifecycle']['funding']['position_never_opened'])
    def test_missing_funding_can_complete_pending_once_without_recounting(self):
        a=self.run_import(funding=False);self.assertEqual(a['valid_terminal'],0)
        b=self.run_import(now_ms=NOW+1000);self.assertEqual((b['inserted'],b['updated'],b['valid_terminal']),(0,1,1))
        self.assertEqual(records(self.state)[0]['label_available_at_ms'],NOW+1000)
        c=self.run_import(now_ms=NOW+2000);self.assertEqual((c['inserted'],c['updated']),(0,0))
        with sqlite3.connect(self.state/'realtime.db') as conn:self.assertEqual(conn.execute('SELECT COUNT(*) FROM demo_quote_import_revisions').fetchone()[0],2)
    def test_nonzero_funding_sign_and_partial_inventory_survive_import(self):
        from decimal import Decimal as D
        for side in ['LONG','SHORT']:
            s=setup(side=side);events=[s,quote(2100)]
            for stamp in range(3100,83100,1000):
                if side=='LONG':prices=('100.1','100.3') if stamp==82100 else ('102.6','102.8') if stamp==43100 else ('102.1','102.3') if stamp==42100 else ('101','101.2')
                else:prices=('99.7','99.9') if stamp==82100 else ('97.3','97.5') if stamp==43100 else ('97.8','98') if stamp==42100 else ('98.8','99')
                events.append(quote(stamp,*prices))
            with tempfile.TemporaryDirectory() as directory:
                session=write_fixture(Path(directory)/'s',events);state=Path(directory)/'state'
                f=proof([settlement(BASE+22500),settlement(BASE+62500)],start=BASE-20000,end=BASE+100000,received=BASE+150000);f['nominal_funding_fixture']=False
                (session/'funding.json').write_text(json.dumps(f))
                li.import_cohort(session,state,'study',session/'funding.json',fixture=True,now_ms=BASE+200000)
                r=records(state)[0];self.assertTrue(r['valid_terminal'],r['reasons'])
                charges=r['lifecycle']['funding']['settlements'];self.assertEqual(len(charges),2)
                self.assertGreater(D(charges[0]['qty']),D(charges[1]['qty']))
                self.assertEqual(D(r['lifecycle']['funding']['cost_usdt'])>0,side=='LONG')
                self.assertEqual(D(r['net_usdt']),D(r['lifecycle']['gross_usdt'])-D(r['lifecycle']['fees_usdt'])-D(r['lifecycle']['funding']['cost_usdt']))
    def test_unfilled_invalid_book_or_missing_funding_cannot_get_zero_label(self):
        s=partial_be()[0];s['bars'][0]['close']=99.9
        events=[s,quote(2100),dict(type='candle',setup_id='s1',received_ms=3000,bar=dict(event_time_ms=2000,open=99.5,high=101,low=99,close=99.9,volume=1)),*[quote(t) for t in [3100,4100,5100,6100,7100]]]
        for bad_book in [False,True]:
            with tempfile.TemporaryDirectory() as directory:
                session=write_fixture(Path(directory)/'s',events);state=Path(directory)/'state'
                if bad_book:edit(session,'arrival.jsonl',lambda e:e[-3].update(bid='102',ask='99'),True)
                li.import_cohort(session,state,'study',session/'funding.json' if bad_book else None,fixture=True,now_ms=NOW)
                self.assertFalse(records(state)[0]['valid_terminal']);self.assertIsNone(records(state)[0]['net_usdt'])
    def test_terminal_payload_tamper_is_conflict(self):
        self.run_import()
        with sqlite3.connect(self.state/'realtime.db') as c:
            row=records(self.state)[0];row['net_usdt']='999';c.execute('UPDATE demo_realtime_samples SET payload=?',(li.canonical(row),))
        with self.assertRaisesRegex(li.bp.Reject,'Conflicting'):self.run_import()
    def test_label_available_later_than_validation_signal_is_purged(self):
        from futures_demo.tests.test_realtime_learning import sample,START,DAY
        from config import LEARNING
        rows=[sample(i) for i in range(600)];rows[0]['label_available_at_ms']=START+59*DAY
        report,parts=rl.readiness(rows,{},LEARNING,START+60*DAY)
        self.assertTrue(report['ready']);self.assertNotIn('0',parts[0].sample_id.tolist())
    def test_unmeasured_setup_is_retained_in_denominator_without_label(self):
        with tempfile.TemporaryDirectory() as directory:
            events=partial_be()+[dict(type='unmeasured_setup',id='unmeasured',symbol='ETHUSDT',created_ms=3000,received_ms=4000,reason='already_expired')]
            session=write_fixture(Path(directory)/'s',events);state=Path(directory)/'state'
            result=li.import_cohort(session,state,'study',session/'funding.json',fixture=True,now_ms=NOW)
            self.assertEqual(result['rows'],2);self.assertEqual(result['valid_terminal'],1)
            r=records(state)[1];self.assertEqual(r['status'],'unmeasured_setup');self.assertIsNone(r['net_usdt'])
    def test_forward_contract_acceptance_with_synthetic_15m_evidence_in_temp_db(self):
        # Exercise production validation branches, NOT authentic forward data.
        # The generated artifacts and DB exist only in this TemporaryDirectory.
        with tempfile.TemporaryDirectory(prefix='synthetic-forward-contract-') as directory:
            item=setup(now=1800000);item.update(created_ms=900000,interval_ms=900000,expires_ms=8102000)
            item['bars'][0]['event_time_ms']=900000
            session=write_fixture(Path(directory)/'s',[item,quote(1800100),quote(1800300,'97.8','98')],dataset='synthetic-forward-contract-not-real')
            def forward(events):
                events[0].update(partition='unassigned',provenance='scanner_public_market_and_isolated_paper_tracker')
                events[1]['received_ms']=BASE+1799990
                events[2].update(sample_source='forward_demo_scanner',research_only=False)
            edit(session,'arrival.jsonl',forward,True)
            edit(session,'session-1.json',lambda r:r.update(started_ms=BASE+1799900))
            f=proof(start=BASE+1780000,end=BASE+1820000,received=BASE+1850000)
            f.pop('fixture');f['nominal_funding_fixture']=False;f['server_time_ms']=BASE+1830000
            (session/'funding.json').write_text(json.dumps(f))
            state=Path(directory)/'temporary-state'
            result=li.import_cohort(session,state,'synthetic-unit-contract',session/'funding.json',now_ms=BASE+1900000)
            self.assertEqual(result['eligible_terminal'],1)
            r=records(state)[0];self.assertEqual(r['label_available_at_ms'],BASE+1900000)
            self.assertFalse(r['exchange_fill_verified']);self.assertEqual(r['lifecycle']['exits'][-1]['reason'],'SL')
    def test_strict_final_hash_manifest_and_provenance_before_db_creation(self):
        changes=[('forward_checkpoint.json',lambda c:c.update(final=False),False),
                 ('receipt.json',lambda c:c.update(input_sha256='x'),False),
                 ('session-1.json',lambda c:c.update(source='wss://fstream.binance.com'),False),
                 ('session-1.json',lambda c:c.update(resumed=True),False),
                 ('arrival.jsonl',lambda e:e[0].update(statistics_origin=li.bp.HOST),True),
                 ('arrival.jsonl',lambda e:e[2]['market_data_inputs']['inputs'][0].update(response_received_ms=BASE+99999),True),
                 ('arrival.jsonl',lambda e:e[2]['market_data_inputs']['inputs'][0]['selected_rows'][0].update(first_observed_ms=BASE+99999),True),
                 ('arrival.jsonl',lambda e:e[2]['market_data_inputs']['inputs'][-1]['selected_rows'][-1].update(source_ms=BASE+900000),True)]
        for index,(name,change,rehash) in enumerate(changes):
            with self.subTest(index=index),tempfile.TemporaryDirectory() as d:
                s=write_fixture(Path(d)/'s');state=Path(d)/'state';edit(s,name,change,rehash)
                with self.assertRaises((li.bp.Reject,KeyError)):li.import_cohort(s,state,'study',s/'funding.json',fixture=True,now_ms=NOW)
                self.assertFalse((state/'realtime.db').exists())
    def test_missing_tape_and_symlink_fail_before_mutation(self):
        (self.session/'arrival.jsonl').unlink()
        with self.assertRaises(OSError):self.run_import()
        self.assertFalse(self.state.exists())
        (self.root/'link').symlink_to(self.session,target_is_directory=True)
        with self.assertRaises(li.bp.Reject):self.run_import(self.root/'link')
    def test_conflicts_and_existing_legacy_database_unchanged(self):
        from learning.store import LearningStore
        self.run_import();before=records(self.state)
        edit(self.session,'funding.json',lambda f:f.update(note='different evidence'))
        with self.assertRaises(li.bp.Reject):self.run_import()
        self.assertEqual(records(self.state),before)
        legacy=self.root/'legacy';LearningStore(str(legacy/'realtime.db'))
        with self.assertRaises(li.bp.Reject):li.import_cohort(self.session,legacy,'study',self.session/'funding.json',fixture=True,now_ms=NOW)
        with sqlite3.connect(legacy/'realtime.db') as c:self.assertEqual(c.execute('SELECT COUNT(*) FROM learning_metadata').fetchone()[0],0)
    def test_new_segments_nonoverlap_and_transaction_rolls_back_on_late_failure(self):
        self.run_import()
        second=write_fixture(self.root/'second',partial_be()+[setup('s3',now=4000),quote(4100)],dataset='fixture-b',offset=BASE+200000)
        edit(second,'arrival.jsonl',lambda e:e[2].update(id='s2'),True)
        with sqlite3.connect(self.state/'realtime.db') as c:
            c.execute("CREATE TRIGGER fail_insert BEFORE INSERT ON demo_realtime_samples WHEN NEW.id='s3' BEGIN SELECT RAISE(ABORT,'fixture rollback'); END")
        with self.assertRaises(sqlite3.IntegrityError):self.run_import(second,now_ms=NOW+200000)
        with sqlite3.connect(self.state/'realtime.db') as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM demo_quote_imports').fetchone()[0],1);c.execute('DROP TRIGGER fail_insert')
        a=self.run_import(second,now_ms=NOW+200000);self.assertEqual(a['inserted'],2)
        self.assertEqual(len(records(self.state)),3)
        third=write_fixture(self.root/'third',dataset='fixture-c',offset=BASE+200100)
        with self.assertRaisesRegex(li.bp.Reject,'nonoverlapping'):self.run_import(third,now_ms=NOW+300000)
    def test_fixture_cannot_enter_forward_mode_or_train_or_mix_legacy(self):
        with self.assertRaises(li.bp.Reject):li.import_cohort(self.session,self.state,'study',self.session/'funding.json',now_ms=NOW)
        self.run_import()
        report=rl.daily_check(self.state,[],allow_train=True,now_ms=NOW)
        self.assertFalse(report['ready']);self.assertIn('fixture_cohort_not_training',report['blockers']);self.assertNotIn('training',report)
        with self.assertRaisesRegex(li.bp.Reject,'legacy'):rl.daily_check(self.state,[self.session],now_ms=NOW)
    def test_import_and_readiness_share_one_cohort_lock(self):
        with li.session_lease(scope='learning:'+str(self.state.resolve())):
            with self.assertRaises(li.bp.Reject):self.run_import()
        self.assertFalse(self.state.exists())
        self.run_import()
    def test_fixture_gate_overrides_even_a_ready_result(self):
        self.run_import()
        with patch.object(rl,'readiness',return_value=({'ready':True,'blockers':[]},None)),patch.object(rl,'missing_dependencies',return_value=[]),patch.object(rl,'train_candidate') as train:
            result=rl.daily_check(self.state,[],allow_train=True,now_ms=NOW)
            self.assertFalse(result['ready']);train.assert_not_called()
    def test_delayed_label_availability_controls_readiness_and_split_frame(self):
        from futures_demo.tests.test_realtime_learning import sample,START
        from config import LEARNING
        r=sample(0);r['label_available_at_ms']=START+10000
        report,_=rl.readiness([r],{},LEARNING,START+5000)
        self.assertEqual(report['sample_counts']['eligible_terminal'],0)
        self.assertEqual(rl.frame_for([r]).label_available_at_ms.iloc[0],START+10000)
    def test_actual_cli_fixture_end_to_end_default_off_idempotent_and_no_network(self):
        command=[sys.executable,'learning_cli.py','demo-import-labels','--import-labels','--session',str(self.session),'--funding',str(self.session/'funding.json'),'--cohort-dir',str(self.state),'--cohort-id','new-study','--mechanism-fixture']
        a=subprocess.run(command,capture_output=True,text=True,timeout=30)
        self.assertEqual(a.returncode,0,a.stderr);self.assertEqual(json.loads(a.stdout)['valid_terminal'],1)
        b=subprocess.run(command,capture_output=True,text=True,timeout=30)
        self.assertEqual(json.loads(b.stdout)['status'],'idempotent')
        invalid=subprocess.run(command[:-1],capture_output=True,text=True,timeout=30)
        self.assertEqual(invalid.returncode,2);self.assertIn('cannot be mixed',invalid.stderr)
        import learning_cli
        with patch.object(sys,'argv',['learning_cli','demo-import-labels']),patch('socket.socket',side_effect=AssertionError('offline only')),redirect_stdout(io.StringIO()) as out:
            learning_cli.main()
        self.assertEqual(json.loads(out.getvalue())['status'],'disabled')
        with patch.object(sys,'argv',command[1:]),patch('socket.socket',side_effect=AssertionError('offline only')),redirect_stdout(io.StringIO()):learning_cli.main()

if __name__=='__main__':unittest.main()
