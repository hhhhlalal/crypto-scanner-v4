"""Bounded foreground Demo market-data session; no POST, orders or services."""
from __future__ import annotations
import argparse
import asyncio
from collections import Counter
from dataclasses import asdict
from hashlib import sha256
import json
import math
import fcntl
import tempfile
from contextlib import contextmanager
import os
from pathlib import Path
import time
import urllib.parse

import aiohttp
from futures_demo import binance_preview as bp
from futures_demo import execution_study as es
from futures_demo.demo_market_data import InputBatchError
from futures_demo.scanner_recorder import Recorder, build_runtime, CONTRACT, CONTRACT_HASH, MARKET_ADAPTER, PUBLIC_STATS_ORIGIN

STREAM='wss://demo-fstream.binance.com/public/stream?streams=btcusdt@bookTicker/ethusdt@bookTicker'
SYMBOLS=tuple(sorted(bp.SYMBOLS))
BASE_COMMIT='8bd11145208b74317c6981dcd37c841279d6ed7d'
MAX_EVENTS=150000
MAX_SECONDS=7200
LEASE_DIRECTORY=None
SCAN_PERIOD = 60
MAX_CONSECUTIVE_TIMEOUTS = 3


def validate_stream(url):
    if url!=STREAM:
        raise bp.Reject('Only the fixed public Demo BTC/ETH book stream is permitted')
    return url


def quote_from_message(payload, received_ms):
    row=payload.get('data',payload)
    if row.get('e')!='bookTicker' or row.get('s') not in SYMBOLS:
        raise bp.Reject('Not a scoped Demo book quote')
    bid,ask,bq,aq=(bp.dec(row[k],positive=False) for k in ('b','a','B','A'))
    if not 0<bid<ask or min(bq,aq)<0:
        raise bp.Reject('Invalid Demo book geometry')
    event,update=es.integer(row['E']),es.integer(row['u'])
    return dict(type='quote',source=bp.HOST,transport='demo_public_book_websocket',
        symbol=row['s'],received_ms=received_ms,event_ms=event,update_id=update,
        transaction_ms=es.integer(row['T']) if 'T' in row else None,
        bid=bp.fmt(bid),ask=bp.fmt(ask),bid_qty=bp.fmt(bq),ask_qty=bp.fmt(aq),
        event_age_ms=received_ms-event)


def covered_path(symbol,start_ms,end_ms,quotes,gaps):
    """A missing quote path cannot become an accepted closed trade."""
    if end_ms<=start_ms:
        return False
    points=[q for q in quotes if q['symbol']==symbol and start_ms<=q['received_ms']<=end_ms]
    if not points or points[0]['received_ms']-start_ms>es.MAX_AGE_MS or end_ms-points[-1]['received_ms']>es.MAX_AGE_MS:
        return False
    if any(g['symbol'] in {symbol,'ALL'} and g['start_ms']<end_ms and g['end_ms']>start_ms for g in gaps):
        return False
    previous=None
    for q in points:
        if not 0<=q['received_ms']-q['event_ms']<=es.MAX_AGE_MS:
            return False
        if previous and (q['received_ms']-previous['received_ms']>es.MAX_AGE_MS
                         or q['event_ms']<previous['event_ms'] or q['update_id']<=previous['update_id']):
            return False
        previous=q
    return True


class Quality:
    def __init__(self,start_ms):
        self.start_ms=start_ms;self.last={};self.gaps=[];self.bad=Counter();self.quotes=0
    def gap(self,symbol,start,end,reason):
        value=dict(symbol=symbol,start_ms=start,end_ms=end,reason=reason)
        self.gaps.append(value)
        return value
    def observe(self,q):
        old=self.last.get(q['symbol']);gaps=[]
        previous=old['received_ms'] if old else self.start_ms
        if q['received_ms']-previous>es.MAX_AGE_MS:
            gaps.append(self.gap(q['symbol'],previous,q['received_ms'],'no_observed_book_update'))
        if not 0<=q['event_age_ms']<=es.MAX_AGE_MS:
            self.bad['stale_or_future']+=1
        if old and (q['update_id']<=old['update_id'] or q['event_ms']<old['event_ms']):
            self.bad['duplicate_or_out_of_order']+=1
            gaps.append(self.gap(q['symbol'],old['received_ms'],q['received_ms'],'unreliable_update_order'))
        self.last[q['symbol']]=q;self.quotes+=1
        return gaps


def coverage_statistics(quality,end_ms):
    """Conservative observed coverage under the registered 2s silence rule."""
    start=quality.start_ms;duration=max(0,end_ms-start);result={}
    for symbol in SYMBOLS:
        intervals=[(max(start,g['start_ms']),min(end_ms,g['end_ms'])) for g in quality.gaps if g['symbol'] in {symbol,'ALL'}]
        last=quality.last.get(symbol,{}).get('received_ms',start)
        if end_ms-last>es.MAX_AGE_MS:intervals.append((max(start,last),end_ms))
        merged=[]
        for left,right in sorted((a,b) for a,b in intervals if b>a):
            if merged and left<=merged[-1][1]:merged[-1]=(merged[-1][0],max(right,merged[-1][1]))
            else:merged.append((left,right))
        missing=sum(right-left for left,right in merged)
        result[symbol]=dict(window_ms=duration,unobserved_ms=missing,
            observed_fraction=(duration-missing)/duration if duration else None,
            last_quote_received_ms=quality.last.get(symbol,{}).get('received_ms'))
    return dict(scope='current_segment_only',maximum_quote_gap_ms=es.MAX_AGE_MS,by_symbol=result)


def atomic_json(path,value):
    temporary=path.with_suffix(path.suffix+'.tmp')
    temporary.write_text(json.dumps(value,indent=2,default=str,allow_nan=False),encoding='utf-8')
    temporary.replace(path)


def summarize(directory,quality):
    raw=(directory/'arrival.jsonl').read_bytes()
    events=[json.loads(line) for line in raw.splitlines() if line.strip()]
    if any(e.get('reason') == es.SCAN_INPUT_GAP for e in events):
        from futures_demo.paper_lifecycle import replay
        metrics = replay(events)['metrics']
        return dict(input_sha256=sha256(raw).hexdigest(), setups=metrics['setups'],
                    observed_entry_proxies=metrics['entry_proxies'], scoreable_closed=0,
                    comparison_ran=False, comparison=None, net_pnl_per_setup=None,
                    comparison_blockers=['Scanner input gap; use paper-replay with funding evidence'],
                    submitted_to_matching_engine=False)
    replay=es.replay(events)
    closed=[r for r in replay['setups'] if r['status']=='closed']
    gaps=[dict(symbol=e.get('symbol','ALL'),start_ms=e.get('start_ms',e.get('expected_ms',e['received_ms'])),
               end_ms=e.get('end_ms',e.get('actual_ms',e['received_ms'])),reason=e.get('reason','recorded_gap'))
          for e in events if e['type']=='capture_gap']
    quotes=[e for e in events if e['type']=='quote']
    scoreable=[]
    for row in closed:
        end=row['exits'][-1]['received_ms']
        if covered_path(row['setup']['symbol'],row['confirmation_ms'],end,quotes,gaps):scoreable.append(row)
    # Native paper states are deliberately not exits for another Demo entry.
    # No settlement coverage or quote-derived exits is inferred from silence.
    ready=(bool(scoreable) and len(scoreable)==len(closed)==replay['metrics']['fills']
           and not replay['metrics']['unmeasured_setups']
           and not replay['metrics'].get('pending_setups',0)
           and events[0].get('funding_complete') is True and not quality.bad)
    comparison=None
    if ready:
        comparison={name:es.replay(events,filter_enabled=enabled,slippage_bps=es.D('2'))
                    for name,enabled in [('baseline',False),('net_rr_1_0',True)]}
    return dict(input_sha256=sha256(raw).hexdigest(),setups=replay['metrics']['setups'],
        observed_entry_proxies=replay['metrics']['fills'],closed_quote_proxy_records=len(closed),
        scoreable_closed=len(scoreable) if ready else 0,exchange_fills=0,
        gaps=len(gaps),bad_quotes=dict(quality.bad),comparison_ran=ready,comparison=comparison,
        minimum_net_rr='1.0',filter_default_enabled=False,net_pnl_per_setup=None if not ready else comparison['baseline']['metrics']['net_pnl_per_setup'],
        comparison_blockers=[] if ready else ['No complete eligible Demo quote-exit/funding lifecycle; gaps never counted as closed trades'],
        native_paper_states=sum(e['type']=='paper_state' for e in events),submitted_to_matching_engine=False)


def validate_forward_resume(directory, *, public_stats=False):
    root=Path(directory)
    try:
        cp=json.loads((root/'forward_checkpoint.json').read_text())
        if (cp.get('format')!='bounded-forward-checkpoint-v1' or cp.get('final') is not True
                or cp.get('contract_hash')!=CONTRACT_HASH):
            raise bp.Reject('Only a stopped, matching forward window may resume')
        name=cp['segment']
        if not isinstance(name,str) or Path(name).name!=name or not name.startswith('session-') or not name.endswith('.json'):
            raise bp.Reject('Invalid forward segment name')
        path=root/name
        if path.is_symlink():raise bp.Reject('Forward segment cannot be a symlink')
        session=json.loads(path.read_text())
        if (session.get('format')!='bounded-forward-demo-v1' or session.get('contract_hash')!=CONTRACT_HASH
                or session.get('source')!=STREAM or session.get('symbols')!=list(SYMBOLS)
                or session.get('threshold_registered_before_observation')!='1.0'
                or session.get('unused_for_threshold_selection') is not True):
            raise bp.Reject('Resume cannot mix another dataset or threshold')
        raw=(root/'arrival.jsonl').read_bytes()
        header=json.loads(raw.splitlines()[0])
        if header.get('market_data_origin')!=bp.HOST or header.get('market_data_adapter')!=MARKET_ADAPTER or header.get('statistics_origin')!=(PUBLIC_STATS_ORIGIN if public_stats else bp.HOST):
            raise bp.Reject('Resume cannot mix production or unassigned scanner inputs with Demo-only inputs')
        receipt=json.loads((root/'receipt.json').read_text())
        if (len(raw)!=cp['arrival_bytes'] or sha256(raw).hexdigest()!=cp['arrival_sha256']
                or receipt['input_sha256']!=cp['arrival_sha256']):
            raise bp.Reject('Forward cursor/tape mismatch; reconcile before resume')
    except (OSError,KeyError,json.JSONDecodeError):
        raise bp.Reject('An existing bounded forward checkpoint is required; do not mix prior smoke/research data') from None


@contextmanager
def session_lease(scope=None):
    """One foreground Demo collector per checkout, even across output paths.

    Kernel releases the advisory lock on crash; never unlink a live lock inode.
    """
    identity=sha256((str(Path(__file__).resolve().parents[1])+str(scope or '')).encode()).hexdigest()[:20]
    path=(LEASE_DIRECTORY or Path(tempfile.gettempdir()))/f'binance-demo-forward-{identity}.lock'
    fd=os.open(path,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise bp.Reject('Another Demo forward session holds this checkout lease') from None
        os.ftruncate(fd,0);os.write(fd,json.dumps(dict(pid=os.getpid(),started_ms=time.time_ns()//1_000_000)).encode())
        yield
    finally:
        os.close(fd)


async def run_session(output,*,duration_seconds=1620,resume=False,public_stats=False,recover_timeouts=False,refill_inputs=False,metadata_first=False):
    if metadata_first and not recover_timeouts:
        raise bp.Reject('Metadata staging requires explicit timeout recovery')
    if (recover_timeouts or refill_inputs) and resume:
        raise bp.Reject("Timeout recovery requires a fresh segment")
    if not 0<=duration_seconds<=MAX_SECONDS:
        raise bp.Reject('Foreground session must be bounded to at most 120 minutes')
    with session_lease():
        return await _run_session(output,duration_seconds=duration_seconds,resume=resume,public_stats=public_stats,recover_timeouts=recover_timeouts,refill_inputs=refill_inputs,metadata_first=metadata_first)


async def _run_session(output,*,duration_seconds=1620,resume=False,public_stats=False,recover_timeouts=False,refill_inputs=False,metadata_first=False):
    if es.MIN_NET_RR!=es.D('1.0'):raise bp.Reject('This forward protocol locks net RR at 1.0')
    if resume:validate_forward_resume(output,public_stats=public_stats)
    recorder=Recorder(output,resume=resume,public_stats=public_stats)
    root=recorder.directory
    began=time.monotonic();start=time.time_ns()//1_000_000;deadline=began+duration_seconds
    quality=Quality(start);scanner=None;stop=asyncio.Event();tasks=[]
    registration=dict(format='bounded-forward-demo-v1',base_commit=BASE_COMMIT,
        tool_source_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
        contract_hash=CONTRACT_HASH,contract=CONTRACT,source=STREAM,symbols=SYMBOLS,
        market_data_origin=bp.HOST,market_data_adapter=MARKET_ADAPTER,statistics_origin=PUBLIC_STATS_ORIGIN if public_stats else bp.HOST,
        refill_inputs=refill_inputs,recover_timeouts=recover_timeouts,metadata_first=metadata_first,requested_seconds=duration_seconds,started_ms=start,ended_ms=None,
        monotonic_elapsed_seconds=0,maximum_quote_gap_ms=es.MAX_AGE_MS,max_quote_events=MAX_EVENTS,
        threshold_registered_before_observation='1.0',unused_for_threshold_selection=True,
        partition='new_forward_observation',resumed=resume,submitted_to_matching_engine=False)
    segment=root/f'session-{start}.json'
    atomic_json(segment,registration)
    if resume:
        previous_end=recorder.last_ms
        recorder.append(dict(type='capture_gap',symbol='ALL',start_ms=previous_end,end_ms=start,
                             reason='between_bounded_sessions'))
        quality.gap('ALL',previous_end,start,'between_bounded_sessions')

    def remaining():return max(0.,deadline-time.monotonic())
    def record_gap(gap,received=None):
        recorder.append(dict(type='capture_gap',received_ms=received or time.time_ns()//1_000_000,**gap))
    def checkpoint(final=False):
        receipt=recorder.receipt()
        atomic_json(root/'receipt.json',receipt)
        atomic_json(root/'forward_checkpoint.json',dict(format='bounded-forward-checkpoint-v1',
            segment=segment.name,contract_hash=CONTRACT_HASH,last_received_ms=recorder.last_ms,
            arrival_bytes=(root/'arrival.jsonl').stat().st_size,arrival_sha256=receipt['input_sha256'],
            scan_failures=list(failures),pending_scan_gap_ms=pending_gap,counts=recorder.counts,last_quote=quality.last,gaps=quality.gaps,bad_quotes=dict(quality.bad),
            coverage=coverage_statistics(quality,time.time_ns()//1_000_000),
            segment_elapsed_seconds=time.monotonic()-began,final=final))
        print(json.dumps(dict(elapsed_seconds=round(time.monotonic()-began),**recorder.counts,
                              gap_count=len(quality.gaps),bad_quotes=dict(quality.bad))),flush=True)

    async def feed():
        reconnects=0
        while remaining()>0 and not stop.is_set():
            connection_started=time.time_ns()//1_000_000
            try:
                async with aiohttp.ClientSession(trust_env=True,timeout=aiohttp.ClientTimeout(total=None,sock_connect=10)) as client:
                    async with client.ws_connect(validate_stream(STREAM),method='GET',proxy=os.environ.get('HTTPS_PROXY'),heartbeat=20,max_msg_size=65536) as socket:
                        while remaining()>0 and not stop.is_set():
                            try:message=await socket.receive(timeout=min(5.,remaining()))
                            except asyncio.TimeoutError:continue
                            if message.type==aiohttp.WSMsgType.TEXT:
                                received=time.time_ns()//1_000_000
                                try:q=quote_from_message(json.loads(message.data),received)
                                except (ValueError,KeyError,TypeError):
                                    quality.bad['invalid_message']+=1;continue
                                for gap in quality.observe(q):record_gap(gap,received)
                                recorder.append(q);recorder.counts['demo_quotes']+=1
                                if quality.quotes>=MAX_EVENTS or recorder.stream.tell()>48*1024*1024:
                                    record_gap(quality.gap('ALL',received,received+1,'fixed_event_or_byte_budget_exhausted'),received)
                                    stop.set();return
                            elif message.type in {aiohttp.WSMsgType.CLOSED,aiohttp.WSMsgType.CLOSE,aiohttp.WSMsgType.ERROR}:
                                raise ConnectionError('Demo market stream disconnected')
            except asyncio.CancelledError:raise
            except Exception as error:
                ended=time.time_ns()//1_000_000
                last_observed=min((q['received_ms'] for q in quality.last.values()),default=connection_started)
                record_gap(quality.gap('ALL',last_observed,ended,'stream_failure:'+type(error).__name__),ended)
                reconnects+=1
                await asyncio.sleep(min(remaining(),min(10,2**min(reconnects,3))))

    pending_gap = None
    failures = []

    def extend_gap(end):
        nonlocal pending_gap
        if pending_gap is not None and end > pending_gap:
            record_gap(quality.gap('ALL', pending_gap, end, es.SCAN_INPUT_GAP), end)
            pending_gap = end

    async def scan(rules):
        nonlocal pending_gap
        next_scan = time.monotonic()
        consecutive = 0
        while remaining() > 0 and not stop.is_set():
            scan_start = time.time_ns() // 1_000_000
            try:
                cycle = await asyncio.wait_for(scanner.run_cycle(
                    symbols=[bp.SYMBOLS[s] for s in SYMBOLS], record_learning=False),
                    timeout=min(120, remaining()))
                if recover_timeouts and (cycle.symbols_scanned != len(SYMBOLS) or cycle.symbols_failed):
                    raise bp.Reject('Incomplete BTC/ETH cycle')
                if not cycle.symbols_scanned:
                    recorder.issues.append('scanner_no_symbols')
                cycle_rules = scanner.collector.capture_rules(as_of_ms=cycle.as_of_ms) if metadata_first else rules
                extend_gap(time.time_ns() // 1_000_000)
                pending_gap = None
                recorder.capture_cycle(cycle, scanner, tracker, cycle_rules, capture_quotes=False)
                consecutive = 0
            except asyncio.CancelledError:
                if recover_timeouts and pending_gap is None:
                    pending_gap = scan_start
                raise
            except Exception as error:
                recorder.issues.append('forward_scan:' + (str(error) if isinstance(error, bp.Reject) else type(error).__name__))
                if recover_timeouts:
                    pending_gap = scan_start if pending_gap is None else pending_gap
                    end = time.time_ns() // 1_000_000
                    extend_gap(end)
                    consecutive += 1
                    typed = isinstance(error, InputBatchError)
                    failures.append(dict(start_ms=scan_start, end_ms=end, consecutive=consecutive,
                        inputs=[asdict(f) for f in error.failures] if typed else [],
                        unchecked_responses=error.unchecked_responses if typed else None,
                        checked_responses=error.checked_responses if typed else None,
                        error_type=type(error).__name__))
                    checkpoint()
                    if not typed or not error.only_transport_timeouts or consecutive >= MAX_CONSECUTIVE_TIMEOUTS:
                        stop.set()
                        return
                else:
                    stop.set()
                    return
            next_scan += SCAN_PERIOD
            if recover_timeouts:
                # Skip missed slots. A timeout never triggers an immediate catch-up.
                earliest = time.monotonic() + (min(consecutive * 5, SCAN_PERIOD) if consecutive else 0)
                if next_scan < earliest:
                    next_scan += math.ceil((earliest - next_scan) / SCAN_PERIOD) * SCAN_PERIOD
            await asyncio.sleep(min(remaining(), max(0., next_scan - time.monotonic())))

    try:
        options = dict(public_stats=True) if public_stats else {}
        if refill_inputs:
            options["refill_inputs"] = True
        if recover_timeouts:
            options["verify_premium_timeout"] = True
        if metadata_first:
            options["metadata_first"] = True
        scanner,tracker=build_runtime(root, **options)
        tasks.append(asyncio.create_task(feed()))
        rules={}
        if not metadata_first:
            try:
                info=await asyncio.to_thread(bp._get,'/fapi/v1/exchangeInfo')
                rules={s:bp.rules_for(info,s) for s in SYMBOLS}
            except bp.Reject:
                recorder.issues.append('demo_rules_unavailable')
                if recover_timeouts:
                    stop.set()
        tasks.append(asyncio.create_task(scan(rules)))
        checkpoint()
        while remaining()>0 and not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=min(30,remaining()))
            except asyncio.TimeoutError:
                pass
            checkpoint()
            for task in tasks:
                if task.done() and not task.cancelled() and task.exception() is not None:
                    recorder.issues.append('worker_failed:'+type(task.exception()).__name__)
                    stop.set()
    finally:
        for task in tasks:task.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)
        end=time.time_ns()//1_000_000
        extend_gap(end)
        pending_gap = None
        for symbol in SYMBOLS:
            previous=quality.last.get(symbol,{}).get('received_ms',start)
            if end-previous>es.MAX_AGE_MS:record_gap(quality.gap(symbol,previous,end,'unobserved_session_tail'),end)
        if scanner is not None:
            try:await asyncio.wait_for(scanner.close(),timeout=15)
            except Exception as error:recorder.issues.append('close:'+type(error).__name__)
        if quality.gaps or quality.bad:
            recorder.issues.append('forward_quote_path_quality_incomplete')
        checkpoint(final=True)
        recorder.close()
        registration.update(ended_ms=end,monotonic_elapsed_seconds=time.monotonic()-began,
                            counts=recorder.counts,gaps=len(quality.gaps),bad_quotes=dict(quality.bad))
        atomic_json(segment,registration)
    summary=summarize(root,quality)
    audit=getattr(getattr(scanner,'collector',None),'audit',None)
    if audit is not None:summary['market_data']=audit()
    summary['session']=registration
    summary['coverage']=coverage_statistics(quality,registration['ended_ms'])
    atomic_json(root/'forward_summary.json',summary)
    return summary


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--record',action='store_true')
    parser.add_argument('--output')
    parser.add_argument('--refill-inputs', action='store_true', help='Complete timed-out preprocessing GETs once per cycle')
    parser.add_argument('--recover-timeouts', action='store_true', help='Skip only certified transport timeout cycles; stop on the third consecutive failure')
    parser.add_argument('--metadata-first', action='store_true', help='Complete both metadata reads before the rest of each fresh scan')
    parser.add_argument('--minutes',type=int,default=27)
    parser.add_argument('--public-stats',action='store_true')
    parser.add_argument('--resume',action='store_true')
    args=parser.parse_args()
    if not args.record:
        print(json.dumps(dict(status='disabled',submitted_to_matching_engine=False)));return 0
    if not args.output or not 25<=args.minutes<=120:parser.error('Explicit --record, --output and duration 25..120 minutes required')
    print(json.dumps(asyncio.run(run_session(args.output,duration_seconds=args.minutes*60,resume=args.resume,public_stats=args.public_stats,recover_timeouts=args.recover_timeouts,refill_inputs=args.refill_inputs,metadata_first=args.metadata_first)),default=str,indent=2))
    return 0


if __name__=='__main__':raise SystemExit(main())
