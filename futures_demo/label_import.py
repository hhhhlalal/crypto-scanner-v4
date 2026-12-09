"""Offline opt-in import of a separate forward quote-paper cohort.

No network, orders, training or legacy-tape ingestion. Fixture rows are stored
only as mechanism evidence and never count towards realtime training gates.
"""
from __future__ import annotations
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import time

from futures_demo import binance_preview as bp, execution_study as es, paper_lifecycle as pl, funding_history as fh
from futures_demo.demo_market_data import VERSION, PUBLIC_STATS, PUBLIC_STATS_ORIGIN
from futures_demo.forward_session import STREAM, SYMBOLS, covered_path, session_lease
from futures_demo.scanner_recorder import CONTRACT, CONTRACT_HASH, STRATEGY
from learning.feature_schema import MODEL_FEATURE_ORDER, finite_feature, schema_metadata

FORMAT='demo-quote-label-import-v1'
KEY='demo_quote_label_cohort'


def canonical(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False,default=str)


def digest(value):return sha256(canonical(value).encode()).hexdigest()


def safe_path(path):
    p=Path(path).absolute()
    if any(x.is_symlink() for x in [p,*p.parents]):raise bp.Reject('No symlink input or state paths')
    return p.resolve()


def read_json(path,limit=1024*1024):
    p=safe_path(path)
    if p.stat().st_size>limit:raise bp.Reject('Input exceeds bounded size')
    raw=p.read_bytes()
    def invalid(_):raise bp.Reject('Nonfinite JSON is not evidence')
    return json.loads(raw,parse_constant=invalid),sha256(raw).hexdigest()


def require(condition,message):
    if not condition:raise bp.Reject(message)


def read_forward(directory,*,fixture=False):
    root=safe_path(directory)
    cp,_=read_json(root/'forward_checkpoint.json')
    require(cp.get('format')=='bounded-forward-checkpoint-v1' and cp.get('final') is True and cp.get('contract_hash')==CONTRACT_HASH,'Final matching forward checkpoint required')
    name=cp['segment']
    require(isinstance(name,str) and re.fullmatch(r'session-[0-9]+\.json',name),'Invalid segment name')
    reg,_=read_json(root/name)
    require(reg.get('format')=='bounded-forward-demo-v1' and reg.get('source')==STREAM and reg.get('symbols')==list(SYMBOLS)
        and reg.get('contract_hash')==CONTRACT_HASH and reg.get('partition')=='new_forward_observation'
        and reg.get('unused_for_threshold_selection') is True and reg.get('threshold_registered_before_observation')=='1.0'
        and reg.get('resumed') is False,'Only one registered, new forward segment is permitted')
    start,end=es.integer(reg['started_ms']),es.integer(reg['ended_ms'])
    require(start<=end and 0<=es.integer(reg['requested_seconds'])<=7200 and end-start<=reg['requested_seconds']*1000+30000,'Invalid bounded session times')
    require(reg.get('contract')==CONTRACT and reg.get('maximum_quote_gap_ms')==es.MAX_AGE_MS,'Session risk/policy/coverage contract mismatch')
    require(reg.get('statistics_origin')==PUBLIC_STATS_ORIGIN and reg.get('market_data_origin')==bp.HOST and reg.get('market_data_adapter')==VERSION,'New public-statistics source profile required')
    events,tape_hash=pl.read_tape(safe_path(root/'arrival.jsonl'))
    receipt,_=read_json(root/'receipt.json')
    header=events[0]
    require(cp['arrival_bytes']==(root/'arrival.jsonl').stat().st_size and cp['arrival_sha256']==tape_hash and receipt['input_sha256']==tape_hash,'Tape/receipt/checkpoint hash mismatch')
    require(header.get('contract_hash')==CONTRACT_HASH and header.get('market_data_origin')==bp.HOST and header.get('market_data_adapter')==VERSION
        and header.get('statistics_origin')==PUBLIC_STATS_ORIGIN and header.get('strategy_version')==STRATEGY and header.get('lifecycle_policy')=='confirmed-partial-v1'
        and header.get('submitted_to_matching_engine') is False,'Manifest source/policy mismatch')
    require(header.get('partition')==('synthetic_fixture' if fixture else 'unassigned') and header.get('provenance')==('synthetic_fixture' if fixture else 'scanner_public_market_and_isolated_paper_tracker'),'Historical/fixture/forward partitions cannot be mixed')
    require(bool(re.fullmatch(r'[A-Za-z0-9_.-]{1,128}',header.get('dataset_id',''))),'Invalid cohort dataset id')
    previous=start
    for e in events[1:]:
        stamp=es.integer(e['received_ms']);require(previous<=stamp<=end,'Tape arrival outside session or out of order');previous=stamp
        if e['type']=='unmeasured_setup':
            require(all(e.get(k,header[k])==header[k] for k in ['statistics_origin','market_data_origin','market_data_adapter']),'Mixed unmeasured setup profile')
        if e['type'] in {'setup','scanner_cycle'}:
            require(e.get('statistics_origin')==PUBLIC_STATS_ORIGIN and e.get('market_data_origin')==bp.HOST and e.get('market_data_adapter')==VERSION,'Mixed input profile within tape')
        if e['type']=='quote':require(e.get('source')==bp.HOST and e.get('transport')=='demo_public_book_websocket','Only recorded Demo WS quotes are permitted')
    require(es.integer(cp['last_received_ms'])==previous,'Checkpoint arrival cursor mismatch')
    require(cp['counts']['setups']==sum(e['type'] in {'setup','unmeasured_setup'} for e in events) and cp['counts']['demo_quotes']==sum(e['type']=='quote' for e in events),'Checkpoint count mismatch')
    require(cp['counts'].get('cycles')==sum(e['type']=='scanner_cycle' for e in events) and cp['counts']['cycles']>0 and reg.get('counts')==cp['counts'],'Completed scanner cycle/count evidence required')
    return events,reg,tape_hash


def feature_snapshot(s,*,fixture=False):
    stamp=es.integer(s['received_ms']);created=es.integer(s['created_ms'])
    require(created<=stamp and s.get('features_as_of_ms')==created and s.get('features_available_ms')==stamp,'Point-in-time feature availability mismatch')
    require(s.get('feature_contract')==schema_metadata() and s.get('sample_source')==('synthetic_fixture' if fixture else 'forward_demo_scanner') and s.get('research_only') is fixture,'Feature source/schema mismatch')
    require(isinstance(s.get('features'),dict) and any(finite_feature(s['features'].get(k)) is not None for k in MODEL_FEATURE_ORDER),'Missing decision features')
    require(fixture or s.get('interval_ms')==900000,'Realtime confirmation must retain 15m policy')
    cohort=s['market_data_inputs'];cutoff=es.integer(cohort['input_cutoff_ms']);decision=es.integer(s['scanner_as_of_ms'])
    require(cohort.get('ready') is True and cohort.get('statistics_origin')==PUBLIC_STATS_ORIGIN and cutoff<=decision<=stamp,'Invalid frozen cohort decision cutoff')
    pairs=set()
    for item in cohort['inputs']:
        key=(item['symbol'],item['path']);require(key not in pairs and key[0] in bp.SYMBOLS and key[1] in PUBLIC_STATS,'Duplicate/unscoped statistics provenance');pairs.add(key)
        received=es.integer(item['response_received_ms'])
        require(item.get('source')==PUBLIC_STATS_ORIGIN and item.get('request_cutoff_ms')==cutoff and cutoff<=received<=stamp,'Late or wrong-origin input')
        times=[]
        for row in item['selected_rows']:
            source,first=es.integer(row['source_ms']),es.integer(row['first_observed_ms'])
            close=source+(900000 if key[1].endswith('takerlongshortRatio') else 0)
            require(0<source and close<=cutoff and close<=first<=received and bool(re.fullmatch('[0-9a-f]{64}',row['row_sha256'])),'Invalid source/first-observed row provenance')
            times.append(source)
        require(times==sorted(set(times)) and bool(times),'Unordered or missing input observations')
        if key[1].endswith('openInterestHist'):
            require(len(times)==6 and all(b-a==300000 for a,b in zip(times,times[1:])) and decision-times[-1]<=360000,'OI age/window gate failed')
        elif key[1].endswith('takerlongshortRatio'):
            require(4<=len(times)<=5 and all(b-a==900000 for a,b in zip(times,times[1:])) and cutoff-(times[-1]+900000)<=960000,'Closed taker window gate failed')
        else:require(len(times)==1 and cutoff-times[-1]<=7200000,'Long-short source age gate failed')
    require(pairs=={(symbol,path) for symbol in bp.SYMBOLS for path in PUBLIC_STATS},'Six source pairs required')
    keys=['id','symbol','created_ms','received_ms','plan','original_plan','rules','features','feature_contract','features_available_ms','features_as_of_ms','sample_source','research_only','market_data_inputs','scanner_as_of_ms','funding_reserve_pct']
    return {k:s.get(k) for k in keys}


def zero_funding_coverage(funding,symbol,start,end):
    if funding is None:return False,None
    _,ranges,_=fh.validate(funding);cursor=max(0,start-fh.BOUNDARY_MS)-1;available=end
    for w in sorted((r for r in ranges if r['symbol']==symbol),key=lambda r:r['start_ms']):
        if w['start_ms']<=cursor+1 and cursor<=w['end_ms']:cursor=max(cursor,w['end_ms']);available=max(available,w['received_ms'])
    return cursor>=end+fh.BOUNDARY_MS,available


def prepare(directory,funding_path=None,*,fixture=False,now_ms=None):
    now_ms=now_ms or time.time_ns()//1000000
    events,reg,tape_hash=read_forward(directory,fixture=fixture);require(reg['ended_ms']<=now_ms,'Forward tape has not ended yet')
    funding=None;funding_hash=None
    if funding_path:
        funding,funding_hash=read_json(funding_path,8*1024*1024)
        require(bool(funding.get('fixture')) is fixture and (fixture or not funding.get('nominal_funding_fixture')),'Fixture funding cannot enter forward cohort')
        _,ranges,_=fh.validate(funding)
        require(all(w['received_ms']<=now_ms for w in ranges),'Funding evidence is not yet available')
        if not fixture:require(es.integer(funding['server_time_ms'])<=now_ms,'Future funding server clock')
    result=pl.replay(events,funding=funding)  # Original TP/SL/partial/BE/time-stop, 6 bps + 2 bps.
    quotes=[];orders={};invalid=[]
    for e in events:
        if e['type']!='quote':continue
        try:q=es.executable(e,dict(received_ms=0,confirmed_received_ms=0),orders.get(e['symbol']))
        except bp.Reject:
            invalid.append(dict(symbol=e['symbol'],start_ms=e['received_ms']-1,end_ms=e['received_ms']+1));continue
        orders[e['symbol']]=q[4];quotes.append(e)
    gaps=[dict(setup_id=e.get('setup_id'),symbol=e.get('symbol','ALL'),start_ms=e.get('start_ms',e.get('expected_ms',e['received_ms'])),end_ms=e.get('end_ms',e.get('actual_ms',e['received_ms']))) for e in events if e['type']=='capture_gap']
    gaps+=invalid
    rows=[]
    unresolved=min((r['setup']['received_ms'] for r in result['setups'] if r['status']=='incomplete_quote_path'),default=None)
    for r in result['setups']:
        s=r['setup'];status=r['status'];filled=r.get('qty',0)>0
        snapshot={k:s.get(k) for k in ['id','symbol','created_ms','received_ms','plan','features','feature_contract','sample_source']} if status=='unmeasured_setup' else feature_snapshot(s,fixture=fixture)
        reasons=list(r['blockers']);terminal=None;source_available=None;net=None;funding_for_row=r['funding']
        if filled:
            terminal=r.get('terminal_received_ms')
            if r['eligible_label'] and r['net_usdt'] is not None:
                net=str(r['net_usdt']);source_available=r['label_available_at_ms']
            else:reasons.append('unknown_or_incomplete_paper_pnl')
        elif status in {'waiting','waiting_confirmation','no_quote_expired','no_confirmation_expired','busy','execution_rejected','no_visible_liquidity','capital_unreconciled'}:
            expiry=es.integer(s['expires_ms']);observed=next((e['received_ms'] for e in events[1:] if e['received_ms']>expiry),None)
            if observed is not None:
                terminal=expiry;status=status.removesuffix('_expired')+'_expired' if not status.endswith('_expired') else status
                if r['status'] in {'waiting_confirmation','no_confirmation_expired'}:
                    bars={b['event_time_ms'] for b in s['bars']}
                    needed={s['created_ms']+i*s['interval_ms'] for i in range(es.DEFAULT_POLICY['confirmation_max_bars'])}
                    if not needed<=bars:reasons.append('missing_confirmation_candles')
                proof,available=zero_funding_coverage(funding,s['symbol'],s['received_ms'],expiry)
                if not proof:reasons.append('funding_coverage_missing')
                else:
                    net='0';source_available=max(observed,available)
                    funding_for_row=dict(complete=True,cost_usdt='0',settlements=[],blockers=[],source=fh.SOURCE,position_never_opened=True,label_available_at_ms=available,coverage_start_ms=max(0,s['received_ms']-fh.BOUNDARY_MS),coverage_end_ms=expiry+fh.BOUNDARY_MS)
            else:reasons.append('not_terminal')
        else:reasons.append('not_terminal_or_unmeasured')
        setup_gaps = [g for g in gaps if g.get('setup_id') in {None, s['id']}]
        if terminal is None or not covered_path(s['symbol'],s['received_ms'],terminal,quotes,setup_gaps):reasons.append('incomplete_quote_path')
        if unresolved is not None and s['received_ms']>unresolved:reasons.append('allocation_after_unresolved_gap')
        if status.startswith('capital_unreconciled'):reasons.append('capital_unreconciled')
        if net is not None:bp.dec(net,positive=False)
        valid=net is not None and not reasons
        if not valid:net=None;source_available=None
        rows.append(dict(id=r['id'],snapshot=snapshot,snapshot_hash=digest(snapshot),source='synthetic_fixture' if fixture else 'forward_demo_quote_paper',
            event_time_ms=s['received_ms'],outcome_time_ms=terminal,source_label_available_at_ms=source_available,status=status,filled=filled,
            net_usdt=net,valid_terminal=valid,eligible=valid and not fixture,reasons=sorted(set(reasons+(['fixture_not_training'] if fixture else []))),
            engine=pl.ENGINE,fill_provenance='Demo_quote_paper_proxy_not_exchange_fill',exchange_fill_verified=False,
            label_target='paper_net_usdt_after_assumed_costs_and_public_funding',
            tape_sha256=tape_hash,funding_sha256=funding_hash,lifecycle=dict(entry={k:r.get(k) for k in ['entry','qty','requested','fill_ms','fill_quote_event_ms','confirmation_received_ms','partially_filled','estimated_stop_loss','equity_before_entry','stop','tp']},partial_filled=r.get('partial_filled'),be_effective_ms=r.get('be_effective_ms'),exits=r['exits'],funding=funding_for_row,fees_usdt=r['fees_usdt'],gross_usdt=r['gross_usdt'])))
    binding=dict(format=FORMAT,dataset_id=events[0]['dataset_id'],session_start_ms=reg['started_ms'],session_end_ms=reg['ended_ms'],manifest_sha256=digest(events[0]),registration_sha256=digest(reg),fixture=fixture,statistics_origin=PUBLIC_STATS_ORIGIN,contract_hash=CONTRACT_HASH,
        tape_sha256=tape_hash,funding_sha256=funding_hash,engine=pl.ENGINE,engine_sha256=sha256(Path(pl.__file__).read_bytes()).hexdigest(),
        feature_contract=schema_metadata(),fee_bps=6,slippage_bps=2,importer_sha256=sha256(Path(__file__).read_bytes()).hexdigest())
    return binding,json.loads(canonical(rows))


def import_cohort(directory,state_directory,cohort_id,funding_path=None,*,fixture=False,now_ms=None):
    from config import LEARNING
    now_ms=now_ms or time.time_ns()//1000000
    binding,rows=prepare(directory,funding_path,fixture=fixture,now_ms=now_ms)
    require(bool(re.fullmatch(r'[A-Za-z0-9_.-]{1,128}',cohort_id)),'Invalid explicit cohort id')
    per_session={'dataset_id','session_start_ms','session_end_ms','manifest_sha256','registration_sha256','tape_sha256','funding_sha256'}
    profile=dict(cohort_id=cohort_id,**{k:v for k,v in binding.items() if k not in per_session})
    state=safe_path(state_directory);database=state/'realtime.db'
    require(state!=safe_path(directory),'Keep input tape separate from cohort state')
    require(not state.exists() or database.exists() or not any(state.iterdir()),'New cohort directory must be empty')
    require(database.resolve()!=Path(LEARNING.database_path).resolve() and state!=Path(LEARNING.database_path).resolve().parent,'Use a new dedicated cohort state directory')
    safe_path(database)
    with session_lease(scope='learning:'+str(state)):
        state.mkdir(parents=True,exist_ok=True);existed=database.exists();conn=sqlite3.connect(database)
        try:
            conn.execute('BEGIN IMMEDIATE')
            if existed:
                try:meta=conn.execute('SELECT value FROM learning_metadata WHERE key=?',(KEY,)).fetchone()
                except sqlite3.DatabaseError:raise bp.Reject('Existing database is not this isolated cohort') from None
                require(meta is not None,'Never import into an unbound/legacy learning database')
                prior=json.loads(meta[0]);require(prior['profile']==profile,'Conflicting profile/cohort fingerprint')
            else:
                conn.execute('CREATE TABLE learning_metadata (key TEXT PRIMARY KEY,value TEXT NOT NULL,updated_at_ms INTEGER NOT NULL)')
                conn.execute('CREATE TABLE demo_realtime_samples (id TEXT PRIMARY KEY,snapshot_hash TEXT NOT NULL,payload TEXT NOT NULL)')
                conn.execute('CREATE TABLE demo_quote_imports (tape_sha256 TEXT PRIMARY KEY,dataset_id TEXT NOT NULL UNIQUE,input_json TEXT NOT NULL,start_ms INTEGER NOT NULL,end_ms INTEGER NOT NULL,imported_ms INTEGER NOT NULL,record_count INTEGER NOT NULL)')
                conn.execute('CREATE TABLE demo_quote_import_revisions (tape_sha256 TEXT NOT NULL,input_sha256 TEXT NOT NULL,input_json TEXT NOT NULL,observed_ms INTEGER NOT NULL,PRIMARY KEY(tape_sha256,input_sha256))')
                conn.execute('INSERT INTO learning_metadata VALUES (?,?,?)',(KEY,canonical(dict(profile=profile)),now_ms))
            prior_import=conn.execute('SELECT input_json,imported_ms FROM demo_quote_imports WHERE tape_sha256=?',(binding['tape_sha256'],)).fetchone()
            upgrade=False
            if prior_import:
                previous_binding=json.loads(prior_import[0])
                upgrade=prior_import[0]!=canonical(binding)
                if upgrade:
                    require(previous_binding['funding_sha256'] is None and binding['funding_sha256'] is not None
                        and {k:v for k,v in previous_binding.items() if k!='funding_sha256'}=={k:v for k,v in binding.items() if k!='funding_sha256'},'Conflicting tape/funding/manifest fingerprint')
                    first_import=now_ms
                    conn.execute('UPDATE demo_quote_imports SET input_json=?,imported_ms=? WHERE tape_sha256=?',(canonical(binding),now_ms,binding['tape_sha256']))
                else:first_import=prior_import[1]
            else:
                require(conn.execute('SELECT 1 FROM demo_quote_imports WHERE dataset_id=?',(binding['dataset_id'],)).fetchone() is None,'Conflicting dataset identity')
                last=conn.execute('SELECT MAX(end_ms) FROM demo_quote_imports').fetchone()[0]
                require(last is None or binding['session_start_ms']>last,'New cohort segments must be chronological and nonoverlapping')
                first_import=now_ms
                conn.execute('INSERT INTO demo_quote_imports VALUES (?,?,?,?,?,?,?)',(binding['tape_sha256'],binding['dataset_id'],canonical(binding),binding['session_start_ms'],binding['session_end_ms'],now_ms,len(rows)))
            if not prior_import or upgrade:
                conn.execute('INSERT INTO demo_quote_import_revisions VALUES (?,?,?,?)',(binding['tape_sha256'],digest(binding),canonical(binding),now_ms))
            inserted=0;updated=0
            for row in rows:
                row['cohort_id']=cohort_id
                row['label_available_at_ms']=max(first_import,row['source_label_available_at_ms']) if row['valid_terminal'] else None
                payload=canonical(row)
                old=conn.execute('SELECT snapshot_hash,payload FROM demo_realtime_samples WHERE id=?',(row['id'],)).fetchone()
                if old:
                    if upgrade:
                        old_row=json.loads(old[1])
                        require(not old_row['valid_terminal'] and old[0]==row['snapshot_hash'],'Cannot revise a terminal label or snapshot')
                        conn.execute('UPDATE demo_realtime_samples SET payload=? WHERE id=?',(payload,row['id']));updated+=1
                    else:require(old==(row['snapshot_hash'],payload),'Conflicting snapshot/terminal label')
                    continue
                conn.execute('INSERT INTO demo_realtime_samples VALUES (?,?,?)',(row['id'],row['snapshot_hash'],payload));inserted+=1
            require(conn.execute('SELECT COUNT(*) FROM demo_realtime_samples').fetchone()[0]==conn.execute('SELECT COALESCE(SUM(record_count),0) FROM demo_quote_imports').fetchone()[0],'Unexpected cohort rows')
            conn.commit()
        except BaseException:
            conn.rollback();conn.close()
            if not existed:database.unlink(missing_ok=True)
            raise
        else:conn.close()
    return dict(format=FORMAT,status='funding_completed' if upgrade else 'idempotent' if prior_import else 'imported',cohort_id=cohort_id,fixture=fixture,inserted=inserted,updated=updated,rows=len(rows),
        valid_terminal=sum(r['valid_terminal'] for r in rows),eligible_terminal=sum(r['eligible'] for r in rows),pending_or_ineligible=sum(not r['eligible'] for r in rows),
        reasons=dict(Counter(reason for r in rows for reason in r['reasons'])),first_import_ms=first_import,database=str(database),
        tape_sha256=binding['tape_sha256'],funding_sha256=binding['funding_sha256'],training_attempted=False,promoted=False,submitted_to_matching_engine=False)
