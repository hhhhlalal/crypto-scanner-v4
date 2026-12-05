"""One-shot public USD-M candle/funding download for the frozen baseline window."""
import argparse
import base64
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import urllib.parse
import urllib.request

from futures_demo.binance_preview import NoRedirect, Reject
from futures_demo.history_baseline import START,END,FRAMES,SYMBOLS,load_dataset

ORIGIN='https://fapi.binance.com'


def public_get(path, **params):
    if path not in {'/fapi/v1/klines','/fapi/v1/fundingRate'}:
        raise Reject('Only public kline/funding GET endpoints are permitted')
    allowed={'symbol','interval','startTime','endTime','limit'}
    if set(params)-allowed or params.get('symbol') not in SYMBOLS:
        raise Reject('Unsupported public data parameters')
    if path.endswith('klines') and params.get('interval') not in FRAMES:
        raise Reject('Unsupported timeframe')
    if ORIGIN!='https://fapi.binance.com':
        raise Reject('Public data origin cannot be overridden')
    request=urllib.request.Request(ORIGIN+path+'?'+urllib.parse.urlencode(params),method='GET')
    with urllib.request.build_opener(NoRedirect()).open(request,timeout=30) as response:
        result=json.load(response)
    if not isinstance(result,list):
        raise Reject('Unexpected public market data response')
    return result


def pack_bars(symbol,interval,rows,pages):
    if not rows or symbol not in SYMBOLS or interval not in FRAMES:
        raise Reject('Invalid series')
    scales=[max(max(0,-Decimal(str(row[c])).as_tuple().exponent) for row in rows) for c in range(1,6)]
    if max(scales)>12:
        raise Reject('Unsupported price/volume precision')
    raw=bytearray(); previous=[0]*5
    for index,row in enumerate(rows):
        if row[0]!=rows[0][0]+index*FRAMES[interval]:
            raise Reject('Missing/duplicate/out-of-order candle')
        for c,scale in enumerate(scales):
            value=int(Decimal(str(row[c+1]))*10**scale)
            delta=value-previous[c];previous[c]=value
            encoded=2*delta if delta>=0 else -2*delta-1
            while True:
                byte=encoded&127;encoded>>=7;raw.append(byte|(128 if encoded else 0))
                if not encoded:break
    return dict(format='binance-usdm-delta-varint-v1',symbol=symbol,interval=interval,
                interval_ms=FRAMES[interval],source=ORIGIN+'/fapi/v1/klines',pages=pages,
                start_ms=rows[0][0],row_count=len(rows),scales=scales,
                data_base64=base64.b64encode(raw).decode())


def collect(output, *, getter=public_get):
    root=Path(output);root.mkdir(parents=True,exist_ok=False)
    receipt=dict(status='incomplete',source=ORIGIN,submitted_to_matching_engine=False)
    try:
        for symbol in SYMBOLS:
            for interval,ms in FRAMES.items():
                rows=[];pages=[]
                for cursor in range(START-240*ms,END,1500*ms):
                    args=dict(symbol=symbol,interval=interval,startTime=cursor,
                              endTime=min(END-1,cursor+1500*ms-1),limit=1500)
                    page=getter('/fapi/v1/klines',**args)
                    expected=min(1500,(END-cursor)//ms)
                    if len(page)!=expected:
                        raise Reject('Incomplete kline page; refusing silent gaps')
                    rows.extend(row[:6] for row in page);pages.append(dict(**args,count=len(page)))
                payload=pack_bars(symbol,interval,rows,pages)
                (root/f'{symbol}-{interval}.packed.json').write_text(json.dumps(payload))
            args=dict(symbol=symbol,startTime=START-7*86400000,endTime=END,limit=1000)
            rows=getter('/fapi/v1/fundingRate',**args)
            (root/f'{symbol}.funding.json').write_text(json.dumps(dict(source=ORIGIN+'/fapi/v1/fundingRate',args=args,rows=rows)))
        frames,funding,hashes,manifest=load_dataset(root)
        receipt.update(status='complete',input_sha256=hashes,
            bars={s:{tf:len(series[0]) for tf,series in data.items()} for s,data in frames.items()},
            funding_rows={s:len(rows) for s,rows in funding.items()})
    finally:
        (root/'collection_receipt.json').write_text(json.dumps(receipt,indent=2))
    return receipt


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',required=True)
    args=parser.parse_args()
    try:print(json.dumps(collect(args.output),indent=2))
    except (OSError,ValueError,KeyError) as error:parser.exit(2,f'Collection stopped: {error}\n')


if __name__=='__main__':main()
