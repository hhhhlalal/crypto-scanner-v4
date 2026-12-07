"""Finite opt-in public-statistics publication probe. No orders, keys or fallback.

Exchange timestamps are preserved; first_observed is an upper bound on public
availability in this process, never a replacement for the source timestamp.
"""
import argparse
import asyncio
import json
from pathlib import Path
import time
from futures_demo import demo_market_data as dm, binance_preview as bp
from futures_demo.execution_study import integer

async def sample(client):
    cutoff=integer((await asyncio.to_thread(client.get,'/fapi/v1/time'))['serverTime'])
    semaphore=asyncio.Semaphore(3)
    async def one(path,symbol,period,limit):
        async with semaphore:
            value=await asyncio.to_thread(client.get,path,symbol=symbol,period=period,limit=limit,endTime=cutoff)
        if not isinstance(value,list) or not value:raise dm.MissingInput('Empty public statistics '+path)
        stamps=[integer(r['timestamp']) for r in value]
        if any(t>cutoff or t<=0 for t in stamps):raise dm.MissingInput('Future public statistic')
        item=client.latest[(path,symbol)]
        return dict(path=path,symbol=symbol,source=dm.PUBLIC_STATS_ORIGIN,source_ms=max(stamps),source_age_ms=cutoff-max(stamps),
                    observations=item['row_observations'],sent_ms=item['sent_ms'],received_ms=item['received_ms'],
                    rows=value,response_sha256=item['response_sha256'])
    values=await asyncio.gather(*(one(p,s,*cfg) for p,cfg in dm.PUBLIC_STATS.items() for s in bp.SYMBOLS))
    return dict(cutoff_ms=cutoff,observed_ms=time.time_ns()//1000000,pairs=values)

async def run(output,*,boundary_ms=None,offsets=(-10,5,20,60)):
    root=Path(output);root.mkdir(parents=True,exist_ok=False)
    client=dm.PublicClient(public_stats=True)
    now=time.time_ns()//1000000
    boundary=boundary_ms or (now//300000+1)*300000
    if boundary<now-60000 or boundary>now+300000:raise bp.Reject('Boundary outside bounded probe window')
    report=dict(status='running',boundary_ms=boundary,offsets_seconds=list(offsets),samples=[],public_stats_only=True,
                matching_quotes_and_funding_origin=bp.HOST,submitted_to_matching_engine=False)
    def save():
        (root/'receipt.json').write_text(json.dumps(report,indent=2))
        (root/'requests.json').write_text(json.dumps(client.requests,indent=2))
    save()
    try:
        for offset in offsets:
            target=boundary+offset*1000
            while target>time.time_ns()//1000000:
                await asyncio.sleep(min(30,(target-time.time_ns()//1000000)/1000))
            value=await sample(client);value['target_offset_seconds']=offset;report['samples'].append(value);save()
            print(json.dumps(dict(status='sample',offset_seconds=offset,cutoff_ms=value['cutoff_ms'],pairs=len(value['pairs']),oi_source_ages_ms={r['symbol']:r['source_age_ms'] for r in value['pairs'] if r['path'].endswith('openInterestHist')})),flush=True)
        report['status']='complete'
        report['sample_cutoff_offsets_ms']=[s['cutoff_ms']-boundary for s in report['samples']]
        report['pre_boundary_observed']=any(s['cutoff_ms']<boundary for s in report['samples'])
        report['publication_first_observed_upper_bounds_ms']={symbol:min((r['received_ms']-boundary for s in report['samples'] for r in s['pairs'] if r['symbol']==symbol and r['path'].endswith('openInterestHist') and r['source_ms']==boundary),default=None) for symbol in bp.SYMBOLS}
        report['publication_delay_note']='Upper bounds observed in this process, not an exchange SLA or precise publication latency. Missed pre-boundary sampling is explicit.'
    except Exception as error:
        report['status']='blocked';report['error']=str(error)
    finally:save()
    return report

def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--public-stats',action='store_true');parser.add_argument('--output')
    args=parser.parse_args(argv)
    if not args.public_stats:print(json.dumps(dict(status='disabled')));return 0
    if not args.output:parser.error('Explicit --public-stats and new --output required')
    result=asyncio.run(run(args.output));print(json.dumps(dict(status=result['status'],boundary_ms=result['boundary_ms'],samples=len(result['samples']),error=result.get('error'))));return 0 if result['status']=='complete' else 2

if __name__=='__main__':raise SystemExit(main())
