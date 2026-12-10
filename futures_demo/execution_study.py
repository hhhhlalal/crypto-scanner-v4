"""Read-only Demo quote capture, causal replay and imported fill audit. No orders."""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
from decimal import Decimal as D, ROUND_DOWN, ROUND_UP
from hashlib import sha256
import json
import time
from pathlib import Path
from types import SimpleNamespace

from futures_demo import binance_preview as bp

# One predeclared ablation, never enabled by default or optimized by this tool.
MIN_NET_RR = D('1.0')
POLICY_ID = 'demo-execution-net-rr-v1'
DEFAULT_POLICY = dict(require_retest_confirmation=True, entry_expiry_bars=8,
                      confirmation_max_bars=2, partial_tp_r=.8, partial_tp_fraction=.5,
                      break_even_trigger_r=1., time_stop_bars=12, time_stop_min_mfe_r=.3)
MAX_AGE_MS = bp.MAX_QUOTE_AGE_MS


def integer(value):
    if isinstance(value, bool) or str(value) != str(int(value)) or int(value) < 0:
        raise bp.Reject('Expected a nonnegative integer timestamp/id')
    return int(value)


def confirmed(event, *, as_of_ms=None, required=True):
    """Reuse the unchanged repository lifecycle, with closed candles only."""
    from learning.trade_lifecycle import simulate_retest_plan
    now = integer(event['received_ms'] if as_of_ms is None else as_of_ms)
    interval = integer(event['interval_ms'])
    if not interval:
        raise bp.Reject('Missing candle interval')
    bars, plan = event['bars'], event['plan']
    created = integer(event['created_ms'])
    previous = None
    for bar in bars:
        start = integer(bar['event_time_ms'])
        if (start < created or (previous is None and start != created) or start + interval > now
                or (previous is not None and start != previous + interval)):
            raise bp.Reject('Confirmation candles must be closed, contiguous and after setup')
        o, h, l, c = (bp.dec(bar[k]) for k in ('open', 'high', 'low', 'close'))
        if not l <= min(o, c) <= max(o, c) <= h:
            raise bp.Reject('Invalid candle geometry')
        previous = start
    if event['symbol'] not in bp.SYMBOLS or plan['side'] not in {'LONG', 'SHORT'}:
        raise bp.Reject('Only BTC/ETH, LONG/SHORT')
    low, high, mid = (bp.dec(plan[k]) for k in ('entry_low', 'entry_high', 'entry_price'))
    if not low < mid < high:
        raise bp.Reject('Invalid retest zone')
    stop, target = bp.dec(plan['stop_loss']), bp.dec(plan['take_profit_1'])
    if not (stop < mid < target if plan['side'] == 'LONG' else target < mid < stop):
        raise bp.Reject('Invalid original SL/TP geometry')
    result = simulate_retest_plan(plan, bars, interval_ms=interval,
                                 policy=SimpleNamespace(**DEFAULT_POLICY), observation_complete=False)
    confirmation = result.get('confirmation_time_ms')
    if (confirmation is None and required) or (confirmation is not None and confirmation > now):
        raise bp.Reject('Directional midpoint retest has not confirmed')
    if integer(event['expires_ms']) <= now:
        raise bp.Reject('Expired setup')
    return confirmation


def executable(event, setup, previous):
    now, exchange = integer(event['received_ms']), integer(event['event_ms'])
    if event.get('source') != bp.HOST:
        raise bp.Reject('Replay requires explicitly sourced Demo quotes')
    if not setup.get('confirmed_received_ms', setup['received_ms']) <= exchange <= now + 250 or not 0 <= now - exchange <= MAX_AGE_MS:
        raise bp.Reject('Stale, future or pre-signal quote')
    update = integer(event['update_id'])
    if previous is not None and (exchange < previous[0] or update <= previous[1]):
        raise bp.Reject('Duplicate/out-of-order quote')
    bid, ask, bq, aq = (bp.dec(event[k], positive=False) for k in ('bid', 'ask', 'bid_qty', 'ask_qty'))
    if not 0 < bid < ask or min(bq, aq) < 0:
        raise bp.Reject('Invalid bid/ask quote')
    return bid, ask, bq, aq, (exchange, update)


def size_at_open(setup, quote, equity, slippage_bps):
    plan, rules = setup['plan'], setup['rules']
    long = plan['side'] == 'LONG'
    direction = D(1 if long else -1)
    bid, ask, bq, aq = quote[:4]
    raw = ask if long else bid
    if not bp.dec(plan['entry_low']) <= raw <= bp.dec(plan['entry_high']):
        raise bp.Reject('Opening quote outside original retest zone')
    slip = slippage_bps / 10000
    tick = bp.dec(rules['PRICE_FILTER']['tickSize'])
    entry = bp.quant(raw * (1 + direction * slip), tick, ROUND_UP if long else ROUND_DOWN)
    stop, tp = (bp.quant(bp.dec(plan[k]), tick, ROUND_DOWN if long else ROUND_UP)
                for k in ('stop_loss', 'take_profit_1'))
    if not (stop < entry < tp if long else tp < entry < stop):
        raise bp.Reject('Opening execution invalidates original SL/TP geometry')
    if not all(bp.dec(rules['PRICE_FILTER']['minPrice']) <= p <= bp.dec(rules['PRICE_FILTER']['maxPrice'])
               for p in (entry, stop, tp)):
        raise bp.Reject('Price filter')
    reserve = max(D(0), bp.dec(setup['funding_reserve_pct'], positive=False)) / 100
    if reserve > D('.01'):
        raise bp.Reject('Funding reserve above 1%')
    stop_fill = stop * (1 - direction * slip)
    tp_fill = tp * (1 - direction * slip)
    risk = direction * (entry - stop_fill) + (entry + stop_fill) * bp.FEE + entry * reserve
    reward = direction * (tp_fill - entry) - (entry + tp_fill) * bp.FEE - entry * reserve
    budget = min(D(1), max(D(0), equity) * D('.01'))
    lot = rules['LOT_SIZE']
    step = bp.dec(lot['stepSize'])
    requested = bp.quant(min(budget / risk, bp.NOTIONAL_CAP / entry, bp.dec(lot['maxQty'])), step, ROUND_DOWN)
    minimum = bp.dec(rules['MIN_NOTIONAL']['notional'])
    if requested < bp.dec(lot['minQty']) or requested * entry < minimum:
        raise bp.Reject('Minimum size would exceed risk/notional budget')
    # At most the visible top level, once. Cancel remainder, never scale in.
    filled = bp.quant(min(requested, aq if long else bq), step, ROUND_DOWN)
    return dict(entry=entry, requested=requested, qty=filled, remaining=filled,
                net_rr=reward / risk, estimated_stop_loss=requested * risk,
                direction=direction, slip=slip, tick=tick, side=plan['side'],
                entry_quote=raw, stop=stop, tp=tp)


def metrics(rows, equity, peak_drawdown, mtm_drawdown, rejected, funding_complete):
    filled = [r for r in rows if r.get('qty', 0) > 0]
    closed = [r for r in filled if r['status'] == 'closed']
    net = sum((r['net'] for r in rows), D(0))
    return dict(setups=len(rows), fills=len(filled), closed=len(closed),
                open_positions=sum(r['status'] == 'open' for r in filled),
                pending_setups=sum(r['status'] in {'waiting', 'waiting_confirmation'} for r in rows),
                max_planned_risk_usdt=max((r['estimated_stop_loss'] for r in filled), default=D(0)),
                max_entry_notional_usdt=max((r['entry'] * r['qty'] for r in filled), default=D(0)),
                fill_rate=D(len(filled)) / len(rows) if rows else None,
                net_pnl_usdt=net, net_pnl_per_setup=net / len(rows) if rows else None,
                closed_net_pnl_usdt=sum((r['net'] for r in closed), D(0)),
                ending_cash_equity=equity, realized_max_drawdown_pct=peak_drawdown,
                mark_to_market_max_drawdown_pct=mtm_drawdown,
                funding_complete=funding_complete,
                unmeasured_setups=sum(r['status'] == 'unmeasured_setup' for r in rows),
                evaluation='preliminary_30_plus' if len(closed) >= 30 else 'insufficient_closed_sample',
                outcomes=dict(Counter(r['status'] for r in rows)), quote_rejections=dict(rejected),
                submitted_to_matching_engine=False)


SCAN_INPUT_GAP = 'scanner_inputs_unavailable'


def replay(events, *, filter_enabled=False, slippage_bps=D('2')):
    slippage_bps = bp.dec(slippage_bps, positive=False)
    if not 0 <= slippage_bps <= 100:
        raise bp.Reject('Invalid slippage stress')
    if not events or events[0]['type'] != 'dataset':
        raise bp.Reject('Dataset manifest required')
    if any(e.get("reason") == SCAN_INPUT_GAP for e in events):
        raise bp.Reject("Scanner input gaps require paper-replay")
    manifest = events[0]
    rows, ids, last_quotes, rejected = [], set(), {}, Counter()
    active = None
    now, equity, peak, dd, mtm_peak, mtm_dd = 0, D(100), D(100), D(0), D(100), D(0)
    funding_ids = set()
    for e in events[1:]:
        received = integer(e['received_ms'])
        if received < now:
            raise bp.Reject('Input must remain in arrival order; do not sort retrospectively')
        now = received
        if active and active['status'] in {'waiting', 'waiting_confirmation'} and now > active['setup']['expires_ms']:
            active['status'] = 'no_quote_expired' if active['status'] == 'waiting' else 'no_confirmation_expired'
            active = None
        kind = e['type']
        if kind in {'scanner_cycle', 'paper_state', 'paper_event', 'paper_funding_settlement', 'capture_gap'}:
            continue  # Native paper observations are never exits for a different entry.
        if kind == 'unmeasured_setup':
            if e['id'] in ids:
                raise bp.Reject('Duplicate setup id')
            ids.add(e['id'])
            rows.append(dict(id=e['id'], setup=deepcopy(e), status='unmeasured_setup', net=D(0)))
            continue
        if kind == 'setup':
            if e['id'] in ids:
                raise bp.Reject('Duplicate setup id')
            ids.add(e['id'])
            snapshot = deepcopy(e)
            confirmation = confirmed(snapshot, required=False)
            if confirmation is not None:
                snapshot['confirmed_received_ms'] = now
            r = dict(id=e['id'], setup=snapshot, confirmation_ms=confirmation,
                     status='waiting' if confirmation is not None else 'waiting_confirmation', net=D(0))
            rows.append(r)
            if active:
                r['status'] = 'busy'
            else:
                active = r
        elif kind == 'candle':
            r = next((row for row in rows if row['id'] == e['setup_id']), None)
            if r is None:
                raise bp.Reject('Candle references unknown setup')
            if r is not active or r['status'] != 'waiting_confirmation':
                continue
            r['setup']['bars'].append(deepcopy(e['bar']))
            confirmation = confirmed(r['setup'], as_of_ms=now, required=False)
            if confirmation is not None:
                r['confirmation_ms'] = confirmation
                r['setup']['confirmed_received_ms'] = now
                r['status'] = 'waiting'
        elif kind == 'quote':
            if not active or e['symbol'] != active['setup']['symbol']:
                continue
            symbol = e['symbol']
            try:
                q = executable(e, active['setup'], last_quotes.get(symbol))
            except bp.Reject as error:
                rejected[str(error)] += 1
                continue
            last_quotes[symbol] = q[4]
            if active['status'] == 'waiting_confirmation':
                continue
            if active['status'] == 'waiting':
                try:
                    fill = size_at_open(active['setup'], q, equity, slippage_bps)
                except bp.Reject as error:
                    active['status'], active['reject_reason'] = 'execution_rejected', str(error)
                    active = None
                    continue
                if filter_enabled and fill['net_rr'] < MIN_NET_RR:
                    active.update(status='filtered_net_rr', net_rr=fill['net_rr'])
                    active = None
                    continue
                if fill['qty'] == 0:
                    active['status'] = 'no_visible_liquidity'
                    active = None
                    continue
                active.update(fill)
                active.update(status='open', fill_ms=now, last_change_ms=now, last_event_ms=e['event_ms'],
                              confirmation_to_quote_ms=now - active['confirmation_ms'],
                              signal_to_quote_ms=now - active['setup']['received_ms'],
                              fill_provenance='visible_top_of_book_proxy_cancel_remainder',
                              partially_filled=fill['qty'] < fill['requested'])
                cost = fill['entry'] * fill['qty'] * bp.FEE
                equity -= cost
                active['net'] -= cost
            raw_exit = q[0] if active['direction'] > 0 else q[1]
            mark_exit = raw_exit * (1 - active['direction'] * active['slip'])
            mark = equity + active['direction'] * (mark_exit - active['entry']) * active['remaining']
            mark -= mark_exit * active['remaining'] * bp.FEE
            mtm_peak = max(mtm_peak, mark)
            mtm_dd = max(mtm_dd, (mtm_peak - mark) / mtm_peak * 100)
        elif kind == 'funding':
            ident = (e['symbol'], integer(e['event_ms']))
            if ident in funding_ids:
                raise bp.Reject('Duplicate funding settlement')
            funding_ids.add(ident)
            if ident[1] > now:
                raise bp.Reject('Future funding settlement')
            if active and active['status'] == 'open' and e['symbol'] == active['setup']['symbol']:
                if ident[1] <= active['last_change_ms']:
                    raise bp.Reject('Funding delayed across a fill/partial-exit boundary; reconcile before scoring')
                if abs(bp.dec(e['rate'], positive=False)) > D('.01'):
                    raise bp.Reject('Funding rate out of supported range')
                cost = active['direction'] * active['remaining'] * bp.dec(e['mark_price']) * bp.dec(e['rate'], positive=False)
                active['net'] -= cost
                equity -= cost
            elif any(r.get('fill_ms', now) < ident[1] <= r.get('last_change_ms', 0)
                     and r['setup']['symbol'] == e['symbol'] for r in rows):
                raise bp.Reject('Delayed funding crosses a closed position; reconcile before scoring')
        elif kind == 'exit':
            # Frozen upstream lifecycle exits, not a new exit/time-stop strategy.
            # Require explicit original-plan provenance; no deriving exits from future prices here.
            if e.get('policy_id') != 'confirmed-partial-v1':
                raise bp.Reject('Exit must come from unchanged lifecycle policy')
            r = next((r for r in rows if r['id'] == e['setup_id']), None)
            if r is None:
                raise bp.Reject('Exit references unknown setup')
            if r is not active or r['status'] != 'open':
                continue
            when = integer(e['event_ms'])
            if not r['fill_ms'] < when <= now:
                raise bp.Reject('Exit is not observable after entry')
            fraction = bp.dec(e['fraction'])
            if fraction > 1:
                raise bp.Reject('Exit fraction > 1')
            qty = r['qty'] * fraction
            if qty > r['remaining']:
                raise bp.Reject('Exit exceeds remaining position')
            # Fraction is of the original entry quantity. Exact accounting supports
            # the original 50% partial and remaining close without lot-up rounding.
            price = bp.dec(e['price']) * (1 - r['direction'] * r['slip'])
            price = bp.quant(price, r['tick'], ROUND_DOWN if r['direction'] > 0 else ROUND_UP)
            pnl = r['direction'] * (price - r['entry']) * qty - price * qty * bp.FEE
            r['net'] += pnl
            equity += pnl
            r['remaining'] -= qty
            r['last_change_ms'] = when
            r.setdefault('exits', []).append(dict(price=price, qty=qty, reason=e['reason'], received_ms=now))
            if r['remaining'] == 0:
                r['status'] = 'closed'
                active = None
        else:
            raise bp.Reject('Unknown event type')
        peak = max(peak, equity)
        dd = max(dd, (peak - equity) / peak * 100)
        mtm_peak = max(mtm_peak, equity)
        mtm_dd = max(mtm_dd, (mtm_peak - equity) / mtm_peak * 100)
    return dict(policy_id=POLICY_ID, filter_enabled=filter_enabled, minimum_net_rr=MIN_NET_RR,
                slippage_bps_per_side=slippage_bps,
                metrics=metrics(rows, equity, dd, mtm_dd, rejected, manifest.get('funding_complete') is True),
                setups=rows)


def compare(events):
    if not events or events[0].get('type') != 'dataset':
        raise bp.Reject('Dataset manifest required')
    manifest = events[0]
    if (manifest.get('partition') != 'holdout' or manifest.get('unused_for_threshold_selection') is not True
            or manifest.get('policy_id') != POLICY_ID):
        raise bp.Reject('Comparison requires explicit unused-holdout manifest for this frozen policy')
    reports = {}
    for slip in ('2', '5'):
        reports[slip] = {name: replay(events, filter_enabled=enabled, slippage_bps=D(slip))
                         for name, enabled in (('baseline', False), ('net_rr_filter', True))}
    return dict(dataset_id=manifest['dataset_id'], holdout_status='input_attestation_not_independently_verified',
                filter_default_enabled=False, comparisons=reports)


def audit_demo_fills(events):
    """Normalize imported ORDER_TRADE_UPDATE TRADE events; never fetch/sign."""
    orders, seen = {}, {}
    previous = 0
    for e in events:
        if e.get('source') != bp.HOST or e.get('e') != 'ORDER_TRADE_UPDATE':
            raise bp.Reject('Expected explicitly sourced Demo execution report')
        received = integer(e['received_ms'])
        if received < previous:
            raise bp.Reject('Execution reports must remain in arrival order')
        previous = received
        o = e['o']
        if o['x'] != 'TRADE':
            continue
        symbol, order_id, trade_id = o['s'], integer(o['i']), integer(o['t'])
        if symbol not in bp.SYMBOLS or o['S'] not in {'BUY', 'SELL'}:
            raise bp.Reject('Unsupported execution symbol/side')
        key = (symbol, order_id)
        unique = (*key, trade_id)
        if unique in seen:
            if seen[unique] != o:
                raise bp.Reject('Conflicting duplicate fill; reconcile before scoring')
            continue  # Reconnect delivery: do not count the fill twice.
        when = integer(o['T'])
        if when > received:
            raise bp.Reject('Future execution report')
        qty, price, original, cumulative = (bp.dec(o[k]) for k in ('l', 'L', 'q', 'z'))
        commission = bp.dec(o.get('n', '0'), positive=False)
        if o.get('N') != 'USDT' and commission != 0:
            raise bp.Reject('Non-USDT commission needs a point-in-time conversion')
        r = orders.setdefault(key, dict(symbol=symbol, order_id=order_id, side=o['S'],
                              original_qty=original, filled_qty=D(0), notional=D(0), commission_usdt=D(0), fills=[]))
        if original != r['original_qty'] or o['S'] != r['side'] or r['filled_qty'] + qty != cumulative or cumulative > original:
            raise bp.Reject('Execution gap/inconsistent cumulative fill; reconcile before scoring')
        r['filled_qty'] += qty
        r['notional'] += price * qty
        r['commission_usdt'] += commission
        r['average_fill_price'] = r['notional'] / r['filled_qty']
        r['status'] = 'FILLED' if cumulative == original else 'PARTIALLY_FILLED'
        r['fills'].append(dict(trade_id=trade_id, price=price, qty=qty, event_ms=when,
                               received_ms=received, observed_report_age_ms=received - when))
        seen[unique] = dict(o)
    return dict(orders=list(orders.values()), source='imported_demo_reports_unverified_origin',
                submitted_to_matching_engine=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    capture = commands.add_parser('capture')
    capture.add_argument('--symbol', choices=sorted(bp.SYMBOLS), default='BTCUSDT')
    capture.add_argument('--output', required=True, help='New JSONL file, never overwrite')
    capture.add_argument('--samples', type=int, default=1)
    measure = commands.add_parser('measure')
    measure.add_argument('--setup', required=True, help='Plan + closed candle evidence JSON')
    measure.add_argument('--output', required=True, help='New recording; never overwrite')
    paper=commands.add_parser('paper-replay',help='Offline complete quote lifecycle; never sends orders or trains')
    paper.add_argument('--events',required=True)
    paper.add_argument('--funding',help='Separate public Demo funding evidence JSON; missing evidence means unknown net PnL')
    settlement=commands.add_parser('capture-funding',help='Bounded unsigned public Demo history only')
    settlement.add_argument('--start-ms',required=True,type=int)
    settlement.add_argument('--end-ms',required=True,type=int)
    settlement.add_argument('--output',required=True)
    for name in ('replay', 'compare', 'audit-fills'):
        cmd = commands.add_parser(name)
        cmd.add_argument('--events', required=True)
    args = parser.parse_args()
    try:
        if args.command == 'paper-replay':
            from futures_demo.paper_lifecycle import closed_trade_report, read_tape, replay as paper_replay
            events,input_hash=read_tape(args.events)
            funding_raw=None
            if args.funding:
                path=Path(args.funding)
                if path.is_symlink() or path.stat().st_size>8*1024*1024:raise bp.Reject('Funding evidence must be bounded and not a symlink')
                funding_raw=path.read_bytes()
            funding=json.loads(funding_raw) if funding_raw is not None else None
            result=paper_replay(events,funding=funding)
            result['trade_report'] = closed_trade_report(result, events[0])
            result['input_sha256']=input_hash
            result['funding_input_sha256']=sha256(funding_raw).hexdigest() if funding_raw is not None else None
        elif args.command == 'capture-funding':
            from futures_demo.funding_history import collect
            if Path(args.output).exists():raise bp.Reject('Funding output must be a new file')
            result=collect(args.start_ms,args.end_ms)
            with Path(args.output).open('x',encoding='utf-8') as out:
                json.dump(result,out,indent=2)
            result=dict(status='captured_public_Demo_settlement_evidence',output=args.output,
                        windows=len(result['windows']),submitted_to_matching_engine=False)
        elif args.command == 'capture':
            if not 1 <= args.samples <= 10:
                raise bp.Reject('One-shot capture supports 1..10 samples')
            # Exclusive creation before any request prevents overwriting recordings.
            with Path(args.output).open('x', encoding='utf-8') as out:
                manifest = dict(type='dataset', dataset_id=Path(args.output).stem,
                                partition='unassigned', policy_id=POLICY_ID,
                                unused_for_threshold_selection=False, funding_complete=False)
                out.write(json.dumps(manifest) + '\n')
                for _ in range(args.samples):
                    out.write(json.dumps(bp.observe_quote(args.symbol)) + '\n')
                    out.flush()
            result = dict(status='captured_public_demo_quotes_only', samples=args.samples,
                          output=args.output, submitted_to_matching_engine=False)
        elif args.command == 'measure':
            setup = json.loads(Path(args.setup).read_text(encoding='utf-8'))
            setup['upstream_received_ms'] = setup['received_ms']
            setup['received_ms'] = time.time_ns() // 1_000_000
            confirmed(setup)
            setup['rules'] = bp.rules_for(bp._get('/fapi/v1/exchangeInfo'), setup['symbol'])
            with Path(args.output).open('x', encoding='utf-8') as out:
                manifest = dict(type='dataset', dataset_id=Path(args.output).stem, partition='unassigned',
                                policy_id=POLICY_ID, unused_for_threshold_selection=False, funding_complete=False)
                for event in (manifest, setup):
                    out.write(json.dumps(event) + '\n')
                out.flush()
                quote = bp.observe_quote(setup['symbol'])
                out.write(json.dumps(quote) + '\n')
                out.flush()
            result = replay([manifest, setup, quote])
            result['status'] = 'measured_confirmed_setup_quote_only_no_exchange_order'
            result['output'] = args.output
        else:
            raw = Path(args.events).read_bytes()
            events = [json.loads(line) for line in raw.splitlines() if line.strip()]
            result = (audit_demo_fills(events) if args.command == 'audit-fills' else
                      compare(events) if args.command == 'compare' else replay(events))
            result['input_sha256'] = sha256(raw).hexdigest()
        print(json.dumps(result, default=str, indent=2))
    except (bp.Reject, KeyError, TypeError, ValueError, OSError) as error:
        parser.exit(2, f'Study rejected: {error}\n')


if __name__ == '__main__':
    main()
