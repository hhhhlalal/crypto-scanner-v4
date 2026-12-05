"""Fixed historical OHLCV proxy baseline. No exchange I/O, orders or filter adoption."""
from __future__ import annotations
import argparse
import base64
from collections import Counter
from dataclasses import asdict
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import time
from types import SimpleNamespace

from futures_demo.binance_preview import Reject
from futures_demo.execution_study import DEFAULT_POLICY

FRAMES = {'15m':900000, '1h':3600000, '4h':14400000, '1d':86400000}
START = int(datetime(2026,4,17,tzinfo=timezone.utc).timestamp()*1000)
END = int(datetime(2026,12,5,tzinfo=timezone.utc).timestamp()*1000)
SYMBOLS = {'BTCUSDT':'BTC/USDT:USDT', 'ETHUSDT':'ETH/USDT:USDT'}


def unpack_bars(payload):
    """Lossless numeric delta transport for public connector kline exports."""
    if (payload['format'] != 'binance-usdm-delta-varint-v1' or payload['symbol'] not in SYMBOLS
            or payload['interval'] not in FRAMES or payload['interval_ms'] != FRAMES[payload['interval']]
            or not 1 <= payload['row_count'] <= 100000
            or len(payload['scales']) != 5
            or any(type(x) is not int or not 0 <= x <= 12 for x in payload['scales'])):
        raise Reject('Invalid public kline bundle')
    raw = base64.b64decode(payload['data_base64'], validate=True)
    if len(raw) > 20_000_000:
        raise Reject('Bundle too large')
    pos, previous, rows = 0, [0]*5, []
    for index in range(payload['row_count']):
        values = []
        for column, scale in enumerate(payload['scales']):
            encoded = shift = 0
            while True:
                if pos >= len(raw) or shift > 70:
                    raise Reject('Truncated/oversized numeric delta')
                byte = raw[pos]
                pos += 1
                encoded |= (byte & 127) << shift
                if byte < 128:
                    break
                shift += 7
            delta = -(encoded//2)-1 if encoded & 1 else encoded//2
            previous[column] += delta
            values.append(Decimal(previous[column]) / 10**scale)
        o,h,l,c,v = values
        if not 0 < l <= min(o,c) <= max(o,c) <= h <= Decimal('1e12') or v < 0:
            raise Reject('Invalid OHLCV geometry')
        rows.append([payload['start_ms']+index*payload['interval_ms'], *values])
    if pos != len(raw):
        raise Reject('Trailing delta data')
    return rows


def load_dataset(directory):
    import numpy as np
    import pandas as pd
    directory = Path(directory)
    frames, funding, hashes, manifest = {}, {}, {}, {}
    for symbol in SYMBOLS:
        frames[symbol] = {}
        for interval, ms in FRAMES.items():
            path = directory/f'{symbol}-{interval}.packed.json'
            raw = path.read_bytes()
            payload = json.loads(raw)
            if payload['symbol'] != symbol or payload['interval'] != interval:
                raise Reject('Bundle path/symbol mismatch')
            rows = unpack_bars(payload)
            times = np.array([r[0] for r in rows], dtype='int64')
            if times[-1]+ms != END or times[0] > START-210*ms:
                raise Reject('Missing warmup or end-of-window candle coverage')
            frame = pd.DataFrame([[float(v) for v in r[1:]] for r in rows],
                                 index=pd.to_datetime(times,unit='ms',utc=True),
                                 columns=['open','high','low','close','volume'])
            frames[symbol][interval] = (frame,times)
            hashes[path.name] = sha256(raw).hexdigest()
            manifest[path.name] = {k:v for k,v in payload.items() if k!='data_base64'}
        path = directory/f'{symbol}.funding.json'
        raw = path.read_bytes()
        payload = json.loads(raw)
        rows = payload['rows']
        previous = None
        for row in rows:
            stamp = int(row['fundingTime'])
            if (row['symbol'] != symbol or previous is not None and not 0 < stamp-previous <= 12*3600000
                    or not Decimal(row['markPrice']).is_finite() or Decimal(row['markPrice']) <= 0
                    or not Decimal(row['fundingRate']).is_finite() or abs(Decimal(row['fundingRate'])) > Decimal('.01')):
                raise Reject('Invalid/gapped funding settlement data')
            previous = stamp
        if not rows or rows[0]['fundingTime'] > START-8*3600000 or rows[-1]['fundingTime'] < END-8*3600000:
            raise Reject('Funding settlement coverage incomplete')
        funding[symbol] = rows
        hashes[path.name] = sha256(raw).hexdigest()
        manifest[path.name] = dict(source=payload['source'], args=payload['args'], rows=len(rows),
                                   first_ms=rows[0]['fundingTime'],last_ms=rows[-1]['fundingTime'])
    return frames,funding,hashes,manifest


def simulation(plan, bars, funding, equity, *, slippage_bps=2):
    """Entry uses the next observable bar OPEN proxy, never the confirmation close."""
    from learning.trade_lifecycle import simulate_retest_plan
    policy = SimpleNamespace(**DEFAULT_POLICY)
    row = dict(side=plan.side, entry_low=plan.entry_low, entry_high=plan.entry_high,
               entry_price=plan.entry, stop_loss=plan.stop_loss, take_profit_1=plan.take_profit_1)
    result = simulate_retest_plan(row,bars,interval_ms=FRAMES['15m'],policy=policy,
        observation_complete=len(bars)>=48, execution=dict(latency_bars=0,entry_slippage_bps=slippage_bps))
    out = dict(result=result, filled=result.get('actual_entry_price') is not None and result.get('fill_time_ms') is not None,
               net_usdt=0., budget_usdt=min(1.,equity*.01), entry_provenance='next_bar_open_ohlcv_proxy_no_bid_ask',
               historical_exchange_filters_verified=False)
    terminal = result.get('outcome_time_ms')
    out['release_ms'] = int(terminal)+FRAMES['15m'] if terminal is not None else END+1
    if not out['filled']:
        return out
    entry, stop, direction = result['actual_entry_price'],plan.stop_loss,1 if plan.side=='LONG' else -1
    slip, fee = slippage_bps/10000., .0006
    reserve = max(0.,plan.funding_cost_pct)/100.
    stop_fill = stop*(1-direction*slip)
    unit_risk = direction*(entry-stop_fill) + (entry+stop_fill)*fee + entry*reserve
    if unit_risk <= 0 or out['budget_usdt'] <= 0:
        out.update(filled=False, release_ms=result['fill_time_ms'], reason='risk_budget_exhausted')
        return out
    # Accounting precision only, not a historical exchange LOT_SIZE claim.
    quantity = float((Decimal(str(min(out['budget_usdt']/unit_risk,100./entry)))*Decimal('1e8')).to_integral_value(rounding='ROUND_DOWN')/Decimal('1e8'))
    out.update(quantity=quantity, entry=entry, notional=quantity*entry,
               estimated_stop_loss_usdt=quantity*unit_risk, partial_fraction=.5 if result.get('partial_time_ms') is not None else 0.)
    if terminal is None:
        out['censored_open'] = True
        return out
    partial = out['partial_fraction']
    partial_price = entry+direction*abs(entry-stop)*.8 if partial else None
    exit_price = result['exit_price']
    legs = [(partial_price,quantity*partial)] if partial else []
    legs.append((exit_price,quantity*(1-partial)))
    actual_gross = sum(direction*(price-entry)*qty for price,qty in legs)
    opening = next(b['open'] for b in bars if b['event_time_ms']==result['fill_time_ms'])
    entry_slip = abs(entry-opening)*quantity
    fees = quantity*entry*fee + sum(price*qty*fee for price,qty in legs)
    exit_slip = sum(price*qty*slip for price,qty in legs)
    funding_cost = 0.
    settlements = []
    for event in funding:
        stamp = event['fundingTime']
        if not result['fill_time_ms'] < stamp <= out['release_ms']:
            continue
        rate = float(event['fundingRate'])
        weight = 1.
        if partial and stamp >= result['partial_time_ms']:
            weight = 1-partial if stamp > result['partial_time_ms']+FRAMES['15m'] or direction*rate < 0 else 1.
        # Intrabar exit ordering is unavailable. Charge costs through closing-bar
        # end; do not award uncertain funding credits in the final exit candle.
        if stamp > terminal and direction*rate < 0:
            weight = 0.
        cost = direction*rate*float(event['markPrice'])*quantity*weight
        funding_cost += cost
        settlements.append(dict(time_ms=stamp,rate=rate,mark_price=float(event['markPrice']),position_weight=weight,cost_usdt=cost))
    out.update(gross_usdt=actual_gross+entry_slip, trading_cost_usdt=entry_slip+fees+exit_slip,
               funding_usdt=funding_cost, funding_basis='settlement_mark_with_conservative_intrabar_quantity_proxy',
               funding_settlements=settlements, net_usdt=actual_gross-fees-exit_slip-funding_cost,
               raw_opening_price=opening, partial_exit_price=partial_price,
               partial_remaining_exit_price=exit_price if partial else None,
               partial_then_be=result['plan_status']=='BREAKEVEN_AFTER_PARTIAL')
    return out


def run(directory, output, *, budget_seconds=600, resume=False):
    import numpy as np
    from config import INDICATORS, TIMEFRAMES
    from learning.historical import _RuleOnlyPredictor
    from predictor_model import MultiFactorScorer, DerivativesSignal, finalize_setup_score
    from ta_engine import analyze_symbol
    frames,funding,hashes,manifest = load_dataset(directory)
    protocol = dict(version='history-baseline-proxy-v1', strategy='volume-first-retest-v2',
        policy='confirmed-partial-v1', policy_values=DEFAULT_POLICY, start_ms=START,end_ms_exclusive=END,
        scan_stride_ms=3600000,initial_equity=100,risk_cap_usdt=1,risk_pct=1,notional_cap=100,
        fees_bps_per_side=6,slippage_bps_per_side=2,one_active_setup=True,no_dca=True,
        filter_enabled=False,ohlcv_limit=TIMEFRAMES.ohlcv_limit,warmup=max(INDICATORS.ema_slow+5,210),
        signal_funding='last_settled_rate_known_at_signal; no future rates',
        missing_signal_inputs=['historical_order_book','taker_flow','sentiment','open_interest','historical_exchange_filters'],
        provenance='retrospective_ohlcv_proxy_used_reference_window_not_forward_or_holdout')
    engine_paths = ['ta_engine.py','volume_profile.py','price_projection.py','learning/trade_lifecycle.py',
                    'futures_demo/history_baseline.py'] + [str(p) for p in sorted(Path('scoring').glob('*.py'))]
    engine_hashes = {p:sha256(Path(p).read_bytes()).hexdigest() for p in engine_paths}
    fingerprint = sha256(json.dumps([protocol,hashes,engine_hashes],sort_keys=True).encode()).hexdigest()
    out = Path(output)
    if resume:
        state = json.loads((out/'checkpoint.json').read_text())
        if state['fingerprint'] != fingerprint:
            raise Reject('Resume cannot change data, engine or protocol')
    else:
        out.mkdir(parents=True,exist_ok=False)
        state = dict(fingerprint=fingerprint,next_ms=START,equity=100.,peak=100.,drawdown_pct=0.,
                     scans=0,setups=[],pending=None,complete=False)
        (out/'dataset_manifest.json').write_text(json.dumps(dict(protocol=protocol,input_hashes=hashes,
            sources=manifest,engine_hashes=engine_hashes),indent=2))
    scorer = MultiFactorScorer(_RuleOnlyPredictor())
    deadline = time.monotonic()+budget_seconds

    def settle(cutoff):
        pending = state['pending']
        if pending and pending['release_ms'] <= cutoff:
            if pending['filled']:
                state['equity'] += pending['net_usdt']
                state['peak'] = max(state['peak'],state['equity'])
                state['drawdown_pct'] = max(state['drawdown_pct'],(state['peak']-state['equity'])/state['peak']*100)
            state['setups'][pending['setup_index']]['accounted'] = True
            state['pending'] = None

    def save():
        temporary = out/'checkpoint.tmp'
        temporary.write_text(json.dumps(state,indent=2,allow_nan=False))
        temporary.replace(out/'checkpoint.json')

    while state['next_ms'] < END and time.monotonic() < deadline:
        stamp = state['next_ms']
        settle(stamp)
        candidates = []
        for symbol,canonical in SYMBOLS.items():
            point = {}
            for interval,ms in FRAMES.items():
                frame,times = frames[symbol][interval]
                right = int(np.searchsorted(times,stamp-ms,side='right'))
                sliced = frame.iloc[max(0,right-TIMEFRAMES.ohlcv_limit):right]
                if len(sliced)<protocol['warmup']:
                    raise Reject('Insufficient warmup at declared signal time')
                point[interval] = sliced
            ta = analyze_symbol(canonical,point)
            known = [r for r in funding[symbol] if r['fundingTime']<=stamp]
            last = known[-1]
            derivative = DerivativesSignal(funding_rate=float(last['fundingRate']),
                funding_rate_previous=float(known[-2]['fundingRate']),
                funding_rate_mean=sum(float(r['fundingRate']) for r in known[-21:])/len(known[-21:]),
                funding_interval_hours=8.,next_funding_time_ms=(last['fundingTime']//28800000+1)*28800000)
            score = finalize_setup_score(scorer.score_symbol(canonical,ta,derivative,50.,current_price=ta.last_close),None,None)
            state['scans'] += 1
            if score.actionable and score.trade_plan is not None and score.setup_grade in {'A','B'} and score.trade_plan.entry_basis!='immediate':
                candidates.append((symbol,score))
        # Frozen tie-breaking; no future outcome enters ranking or admission.
        candidates.sort(key=lambda item:(item[1].setup_grade!='A',-item[1].setup_score,item[0]))
        for symbol,score in candidates:
            plan = score.trade_plan
            record = dict(symbol=symbol,side=plan.side,signal_ms=stamp,setup_grade=score.setup_grade,
                setup_score=score.setup_score,original_plan=asdict(plan),accounted=False)
            if state['pending']:
                record.update(status='busy',net_usdt=0.,filled=False,accounted=True)
            else:
                frame,times = frames[symbol]['15m']
                left = int(np.searchsorted(times,stamp,side='left'))
                future = [dict(event_time_ms=int(times[j]),**frame.iloc[j].to_dict())
                          for j in range(left,min(left+48,len(frame)))]
                record.update(simulation(plan,future,funding[symbol],state['equity']))
                record['status'] = record['result']['plan_status']
                state['pending'] = {**record, 'setup_index':len(state['setups'])}
            state['setups'].append(record)
        state['next_ms'] += 3600000
        if (state['next_ms']-START) % (24*3600000)==0:
            save()
            print(json.dumps(dict(progress_ms=state['next_ms'],scans=state['scans'],setups=len(state['setups']))),flush=True)
    state['complete'] = state['next_ms']>=END
    if state['complete']:
        settle(END)
    save()
    rows = state['setups']
    closed = sorted([r for r in rows if r.get('filled') and r['accounted']],key=lambda r:r['release_ms'])
    latest = closed[-10:]
    net = state['equity']-100
    report = dict(protocol=protocol,fingerprint=fingerprint,complete=state['complete'],
        evaluated_until_ms=state['next_ms'],scans=state['scans'],setups=len(rows),
        fills=sum(bool(r.get('filled')) for r in rows),closed=len(closed),
        unfilled=sum(not r.get('filled') for r in rows),pending_or_open=bool(state['pending']),
        net_usdt=net,ending_equity=state['equity'],net_pnl_per_setup=net/len(rows) if rows else None,
        fill_rate=sum(bool(r.get('filled')) for r in rows)/len(rows) if rows else None,
        max_realized_drawdown_pct=state['drawdown_pct'],status_counts=dict(Counter(r['status'] for r in rows)),
        max_estimated_stop_loss_usdt=max((r.get('estimated_stop_loss_usdt',0) for r in rows),default=0),
        latest_ten=dict(count=len(latest),wins=sum(bool(r['net_usdt']>0) for r in latest),
            losing_sl=sum(bool(r['net_usdt']<0) and r['status'].startswith('SL') for r in latest),
            terminal_tp1=sum(r['status']=='TP1' for r in latest),
            partial_then_be=sum(r.get('partial_then_be',False) for r in latest),trades=latest),
        actual_exchange_fills=0,independent_validation_closed=0,filter_adopted=False,
        acceptance_status='not_eligible_used_reference_window_and_no_bid_ask',
        preliminary_sample_only=len(closed)<30,
        limitations=['OHLCV open entry proxy; no historical bid/ask or measured partial entry fill',
            'quantity accounting precision, not historical tick/lot/min-notional verification',
            'funding settlement marks observed; intrabar partial/exit ordering conservatively modeled',
            'realized drawdown only; no historical executable quote drawdown',
            'neutral book/taker/sentiment/OI; exact original 227-setup run not guaranteed'])
    (out/'report.json').write_text(json.dumps(report,indent=2,allow_nan=False))
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data',required=True)
    parser.add_argument('--output',required=True)
    parser.add_argument('--budget-seconds',type=int,default=600)
    parser.add_argument('--resume',action='store_true')
    args = parser.parse_args(argv)
    if not 1 <= args.budget_seconds <= 900:
        parser.error('Budget must be 1..900 seconds')
    try:
        result = run(args.data,args.output,budget_seconds=args.budget_seconds,resume=args.resume)
        print(json.dumps({k:v for k,v in result.items() if k not in {'protocol','latest_ten'}},indent=2))
        return 0 if result['complete'] else 3
    except (OSError,ValueError,KeyError) as error:
        parser.exit(2,f'Historical baseline rejected: {error}\n')


if __name__ == '__main__':
    raise SystemExit(main())
