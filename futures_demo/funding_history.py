"""Bounded public Demo settlement evidence, kept outside the quote path."""
from __future__ import annotations
from decimal import Decimal as D
import time
from futures_demo import binance_preview as bp
from futures_demo.execution_study import integer

SOURCE=bp.HOST+'/fapi/v1/fundingRate'
FORMAT='demo-public-funding-history-v1'
BOUNDARY_MS=15000  # Official FAQ: funding processing may deviate by ~15 seconds.


def validate(bundle):
    if bundle.get('format')!=FORMAT or bundle.get('source')!=SOURCE:
        raise bp.Reject('Funding must have explicit public Demo history provenance')
    result={};ranges=[];available=0;seen_windows=[]
    for window in bundle.get('windows',[]):
        symbol=window['symbol'];start=integer(window['start_ms']);end=integer(window['end_ms'])
        received=integer(window['received_ms'])
        if symbol not in bp.SYMBOLS or not start<=end<=received or end-start>7*86400000:
            raise bp.Reject('Invalid bounded funding window')
        cursor=start;complete=False
        pages=window['pages']
        if not 1<=len(pages)<=4:raise bp.Reject('Funding evidence needs 1..4 response pages')
        for index,page in enumerate(pages):
            if page['query']!=dict(symbol=symbol,startTime=cursor,endTime=end,limit=1000):
                raise bp.Reject('Funding query/pagination evidence mismatch')
            rows=page['rows']
            if not isinstance(rows,list) or len(rows)>1000 or complete:
                raise bp.Reject('Invalid funding response page')
            previous=cursor-1
            for row in rows:
                stamp=integer(row['fundingTime'])
                if row['symbol']!=symbol or not previous<stamp<=end:
                    raise bp.Reject('Funding rows must be scoped, unique and ascending')
                rate=bp.dec(row['fundingRate'],positive=False)
                if abs(rate)>D('.01'):raise bp.Reject('Unsupported settlement rate')
                # A missing mark is retained as a blocker; never substitute entry price.
                mark=None if row.get('markPrice') in (None,'') else bp.dec(row['markPrice'])
                key=(symbol,stamp,str(row.get('rateType','Regular')))
                value=dict(event_ms=stamp,rate=rate,mark_price=mark,received_ms=received,source=SOURCE)
                if key in result and any(result[key][k]!=value[k] for k in ('rate','mark_price')):
                    raise bp.Reject('Conflicting funding settlement')
                if key not in result or received<result[key]['received_ms']:result[key]=value
                previous=stamp
            complete=len(rows)<1000 or (rows and previous==end)
            if rows:cursor=previous+1
            if not complete and index==len(pages)-1:
                raise bp.Reject('Funding pagination incomplete; cannot assume zero settlements')
        if not complete:raise bp.Reject('Funding window is not exhausted')
        stamps={(integer(row['fundingTime']),str(row.get('rateType','Regular'))) for page in pages for row in page['rows']}
        for prior in seen_windows:
            if prior['symbol']!=symbol:continue
            low=max(start,prior['start']);high=min(end,prior['end'])
            if low<=high and {k for k in stamps if low<=k[0]<=high}!={k for k in prior['stamps'] if low<=k[0]<=high}:
                raise bp.Reject('Overlapping funding histories disagree; reconcile public evidence')
        seen_windows.append(dict(symbol=symbol,start=start,end=end,stamps=stamps))
        ranges.append(dict(symbol=symbol,start_ms=start,end_ms=end,received_ms=received))
        available=max(available,received)
    return result,ranges,available


def collect(start_ms,end_ms):
    start_ms,end_ms=integer(start_ms),integer(end_ms)
    requested=(start_ms,end_ms)
    start_ms=max(0,start_ms-BOUNDARY_MS);end_ms+=BOUNDARY_MS
    if not requested[0]<=requested[1] or end_ms-start_ms>7*86400000:
        raise bp.Reject('Funding collection supports an explicit range of at most seven days')
    server=integer(bp._get('/fapi/v1/time')['serverTime'])
    if end_ms>server:raise bp.Reject('Funding range has not settled yet on Demo server clock')
    bundle=dict(format=FORMAT,source=SOURCE,server_time_ms=server,requested_start_ms=requested[0],
                requested_end_ms=requested[1],boundary_uncertainty_ms=BOUNDARY_MS,windows=[],submitted_to_matching_engine=False)
    for symbol in sorted(bp.SYMBOLS):
        cursor=start_ms;pages=[]
        for _ in range(4):
            query=dict(symbol=symbol,startTime=cursor,endTime=end_ms,limit=1000)
            rows=bp._get('/fapi/v1/fundingRate',**query)
            pages.append(dict(query=query,rows=rows))
            if not isinstance(rows,list):raise bp.Reject('Funding endpoint did not return an array')
            if len(rows)<1000 or (rows and integer(rows[-1]['fundingTime'])==end_ms):break
            cursor=integer(rows[-1]['fundingTime'])+1
        bundle['windows'].append(dict(symbol=symbol,start_ms=start_ms,end_ms=end_ms,
            received_ms=time.time_ns()//1000000,pages=pages))
    validate(bundle)
    return bundle


class Evidence:
    """Validated immutable-by-convention outcome evidence, parsed once per replay."""
    def __init__(self,bundle):
        self.data=validate(bundle)
        self.boundary_ms=0 if bundle.get('fixture') and bundle.get('nominal_funding_fixture') is True else BOUNDARY_MS


def reconcile(position,bundle,*,as_of_ms=None):
    """Outcome-only cost. Equal-ms inventory changes have unknown venue ordering."""
    if bundle is None:return dict(complete=False,blockers=['funding_coverage_missing'],cost_usdt=None,settlements=[])
    evidence=bundle if isinstance(bundle,Evidence) else Evidence(bundle)
    settlements,ranges,_=evidence.data
    margin=evidence.boundary_ms
    start=position.get('fill_quote_event_ms',position['fill_event_ms']);end=position['exits'][-1]['event_ms']
    symbol=position['setup']['symbol'];limit=as_of_ms if as_of_ms is not None else 10**18
    windows=sorted([w for w in ranges if w['symbol']==symbol and w['received_ms']<=limit],key=lambda w:w['start_ms'])
    lower=max(0,start-margin);upper=end+margin
    cursor=lower-1;available=end
    for w in windows:
        if w['start_ms']<=cursor+1 and cursor<=w['end_ms']:
            cursor=max(cursor,w['end_ms']);available=max(available,w['received_ms'])
    if cursor<upper:return dict(complete=False,blockers=['funding_coverage_missing'],cost_usdt=None,settlements=[])
    inventory=[dict(event_ms=position['fill_event_ms'],delta=position['qty'])]+[
        dict(event_ms=e['event_ms'],delta=-e['qty']) for e in position['exits']]
    uncertain=[(position.get('fill_quote_event_ms',position['fill_event_ms']),position['fill_event_ms'])]+[(e.get('quote_event_ms',e['event_ms']),e['event_ms']) for e in position['exits']]
    charges=[];blockers=[]
    for (sym,stamp,rate_type),s in sorted(settlements.items()):
        if sym!=symbol or not lower<=stamp<=upper:continue
        if any(left-margin<=stamp<=right+margin for left,right in uncertain):
            blockers.append('ambiguous_settlement_inventory_boundary');continue
        if not position['fill_event_ms']<stamp<end:continue
        if s['mark_price'] is None:
            blockers.append('funding_mark_price_missing');continue
        quantity=sum((change['delta'] for change in inventory if change['event_ms']<stamp),D(0))
        cost=position['direction']*quantity*s['mark_price']*s['rate']
        charges.append(dict(**s,rate_type=rate_type,qty=quantity,cost_usdt=cost))
        available=max(available,s['received_ms'])
    return dict(complete=not blockers,blockers=sorted(set(blockers)),boundary_uncertainty_ms=margin,
        cost_usdt=None if blockers else sum((s['cost_usdt'] for s in charges),D(0)),
        settlements=charges,label_available_at_ms=available)
