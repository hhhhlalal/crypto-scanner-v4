"""Causal quote paper lifecycle; offline only, never creates exchange orders.

Confirmation candles retain the native policy. All entry/exit prices and MFE
come from observable Demo executable quotes. A gap freezes the inventory;
missing settlement evidence leaves net PnL unknown and capital locked.
"""
from __future__ import annotations
from collections import Counter
from copy import deepcopy
from decimal import Decimal as D, ROUND_DOWN, ROUND_UP
from hashlib import sha256
import json
from pathlib import Path
from futures_demo import binance_preview as bp, execution_study as es
from futures_demo import funding_history as fh

ENGINE='demo-quote-paper-lifecycle-v1'
REFERENCE_EQUITY_USDT = D(100)
RECORDER_PROVENANCE = 'scanner_public_market_and_isolated_paper_tracker'
AUDIT={'scanner_cycle','paper_state','paper_event','paper_funding_settlement'}


class Replay:
    def __init__(self,manifest,funding=None,slippage_bps=D('2')):
        if manifest.get('type')!='dataset':raise bp.Reject('Dataset manifest required')
        self.manifest=deepcopy(manifest);self.funding=fh.Evidence(funding) if funding is not None else None
        if funding is not None:
            if funding.get('fixture') and manifest.get('partition')!='synthetic_fixture':raise bp.Reject('Fixture funding cannot label realtime data')
            fh.validate(funding)
        self.slip=bp.dec(slippage_bps,positive=False)
        if not 0<=self.slip<=100:raise bp.Reject('Invalid slippage assumption')
        self.rows=[];self.by_id={};self.active=None;self.quotes={};self.gaps=[]
        self.now=0;self.cash=REFERENCE_EQUITY_USDT;self.peak=REFERENCE_EQUITY_USDT;self.dd=D(0)
        self.mtm_peak=D(100);self.mtm_dd=D(0);self.rejects=Counter()
        self.accounting_unknown=False

    def freeze(self,row,reason):
        row['status']='incomplete_quote_path';row['blockers'].append(reason)
        row['net_usdt']=None
        self.accounting_unknown=True
        # Unknown inventory must retain the sole portfolio slot.

    def register_gap(self, event):
        received = es.integer(event['received_ms'])
        start = es.integer(event.get('start_ms', event.get('expected_ms', received)))
        end = es.integer(event.get('end_ms', event.get('actual_ms', received)))
        symbol = event.get('symbol', 'ALL')
        if symbol not in {*bp.SYMBOLS, 'ALL'} or not 0 <= start <= end <= received:
            raise bp.Reject('Invalid gap time or symbol evidence')
        self.gaps.append((symbol, event.get('setup_id'), start, end))

    def first_gap(self, setup):
        # Final-tape quality veto only. A late report can invalidate an
        # observation, but can never create a signal or release a slot.
        return min((start for symbol, ident, start, end in self.gaps
                    if symbol in {setup['symbol'], 'ALL'} and ident in {None, setup['id']}
                    and end > setup['received_ms']), default=None)

    def step(self,event):
        e=deepcopy(event);now=es.integer(e['received_ms'])
        if now<self.now:raise bp.Reject('Arrival order must not be retrospectively sorted')
        self.now=now;kind=e['type'];row=self.active
        if row and row['status']=='closed_price_path' and row.get('capital_locked_for_funding'):
            known=fh.reconcile(row,self.funding,as_of_ms=now)
            if known['complete']:
                self.cash-=known['cost_usdt'];row['capital_locked_for_funding']=False
                self.active=None;row=None
        if row and row['status'] in {'waiting_confirmation', 'waiting', 'open'}:
            through = now if row['status'] == 'open' else min(now, row['setup']['expires_ms'])
            if self.active_gap_ms is not None and self.active_gap_ms <= through:
                self.freeze(row, 'recorded_quote_or_candle_gap')
        if row and row['status'] in {'waiting','waiting_confirmation'} and now>row['setup']['expires_ms']:
            row['status']='no_quote_expired' if row['status']=='waiting' else 'no_confirmation_expired'
            row['terminal_received_ms']=now;self.active=None;row=None
        if kind=='capture_gap':
            return
        if kind in AUDIT:return
        if kind in {'exit','funding'}:
            raise bp.Reject('Paper lifecycle derives exits itself; funding needs scoped history evidence')
        if kind in {'setup','unmeasured_setup'}:
            if e['id'] in self.by_id:raise bp.Reject('Duplicate setup id')
            if e['symbol'] not in bp.SYMBOLS:raise bp.Reject('Only BTC/ETH')
            r=dict(id=e['id'],setup=e,status='unmeasured_setup',blockers=[],exits=[],fees_usdt=D(0),
                   gross_usdt=D(0),price_net_usdt=D(0),net_usdt=None,eligible_label=False)
            self.rows.append(r);self.by_id[e['id']]=r
            if kind=='unmeasured_setup':return
            confirmation=es.confirmed(e,required=False)
            r['confirmation_ms']=confirmation
            r['status']='busy' if self.active else 'capital_unreconciled' if self.accounting_unknown else 'waiting' if confirmation is not None else 'waiting_confirmation'
            if self.active or self.accounting_unknown:return
            self.active=r
            self.active_gap_ms = self.first_gap(e)
            if confirmation is not None:r['confirmation_received_ms']=now
            return
        if kind=='candle':
            r=self.by_id.get(e['setup_id'])
            if r is None:raise bp.Reject('Unknown candle setup')
            bar=e['bar'];start=es.integer(bar['event_time_ms']);interval=es.integer(r['setup']['interval_ms'])
            if start+interval>now:raise bp.Reject('Unclosed candle')
            if r is not self.active:return
            if r['status']=='waiting_confirmation':
                r['setup']['bars'].append(bar)
                confirmation=es.confirmed(r['setup'],as_of_ms=now,required=False)
                if confirmation is not None:
                    r.update(confirmation_ms=confirmation,confirmation_received_ms=now,status='waiting')
            elif r['status']=='open':
                # Candle OHLC never supplies exits/MFE. Only its closed timestamp
                # proves the native 12-bar time-stop became observable.
                if start<r['next_holding_bar_ms']:return
                if start!=r['next_holding_bar_ms']:
                    self.freeze(r,'noncontiguous_holding_candles');return
                r['next_holding_bar_ms']=start+interval
                holding=max(0,(start+interval-r['entry_bar_ms'])//interval)
                mfe=max((value for stamp,value in r['mfe_updates'] if stamp<=start+interval),default=D(0))
                if r['terminal_intent'] is None and holding>=es.DEFAULT_POLICY['time_stop_bars'] and mfe<D(str(es.DEFAULT_POLICY['time_stop_min_mfe_r'])):
                    r['terminal_intent']='TIME_STOP_AFTER_PARTIAL' if r['partial_filled'] else 'TIME_STOP'
                    r['intent_received_ms']=now;r['intent_not_before_event_ms']=start+interval
            return
        if kind!='quote':raise bp.Reject('Unknown lifecycle input')
        symbol=e['symbol']
        if symbol not in bp.SYMBOLS:raise bp.Reject('Only BTC/ETH quotes')
        previous=self.quotes.get(symbol)
        base=dict(received_ms=0,confirmed_received_ms=0)
        try:q=es.executable(e,base,None if previous is None else previous['order'])
        except bp.Reject as error:
            self.rejects[str(error)]+=1
            if row and row['setup']['symbol']==symbol and row['status'] in {'open','waiting'}:
                self.freeze(row,'unreliable_quote')
            return
        self.quotes[symbol]=dict(received_ms=now,order=q[4])
        if not row or row['setup']['symbol']!=symbol or row['status'] not in {'waiting','open'}:return
        path_start=row['confirmation_received_ms']
        if now-max(path_start,previous['received_ms'] if previous else path_start)>es.MAX_AGE_MS:
            self.freeze(row,'unobserved_quote_interval');return
        if e['event_ms']<path_start:
            self.freeze(row,'pre_confirmation_exchange_quote');return
        if row['status']=='open' and row['terminal_intent'] is None:
            deadline=row['entry_bar_ms']+int(es.DEFAULT_POLICY['time_stop_bars'])*row['setup']['interval_ms']
            mfe=max((value for stamp,value in row['mfe_updates'] if stamp<=deadline),default=D(0))
            if e['event_ms']>=deadline and mfe<D(str(es.DEFAULT_POLICY['time_stop_min_mfe_r'])):
                row['terminal_intent']='TIME_STOP_AFTER_PARTIAL' if row['partial_filled'] else 'TIME_STOP'
                row['intent_received_ms']=now;row['intent_not_before_event_ms']=deadline
        if row['status']=='waiting':
            row['equity_before_entry']=self.cash
            try:fill=es.size_at_open(row['setup'],q,self.cash,self.slip)
            except bp.Reject as error:
                row.update(status='execution_rejected',reject_reason=str(error));self.active=None;return
            if fill['qty']==0:
                row['status']='no_visible_liquidity';self.active=None;return
            row.update(fill)
            interval=es.integer(row['setup']['interval_ms'])
            risk=abs(row['entry']-row['stop']);target_r=abs(row['tp']-row['entry'])/risk
            part=D(str(es.DEFAULT_POLICY['partial_tp_r']));fraction=D(str(es.DEFAULT_POLICY['partial_tp_fraction']))
            step=bp.dec(row['setup']['rules']['LOT_SIZE']['stepSize'])
            partial=bp.quant(row['qty']*fraction,step,ROUND_DOWN) if 0<part<target_r else D(0)
            row.update(status='open',partially_filled=fill['qty']<fill['requested'],fill_ms=now,fill_event_ms=now,fill_quote_event_ms=e['event_ms'],risk=risk,
                active_stop=row['stop'],partial_target=row['entry']+row['direction']*risk*part,
                partial_requested=partial,partial_remaining=partial,partial_filled=D(0),partial_intent=False,
                be_effective_ms=None,break_even_armed=False,terminal_intent=None,
                entry_bar_ms=now//interval*interval,next_holding_bar_ms=now//interval*interval,mfe_updates=[],valuation_marks=[],mfe_r=D(0),
                fill_provenance='observable_Demo_top_of_book_proxy_not_exchange_fill',
                confirmation_to_quote_ms=now-row['confirmation_ms'])
            fee=row['entry']*row['qty']*bp.FEE;row['fees_usdt']+=fee;row['price_net_usdt']-=fee;self.cash-=fee
            # No round-trip/partial/BE can be created on the same entry quote.
            self.mark(row,q);return
        if e['received_ms']<=row['fill_event_ms']:
            self.freeze(row,'ambiguous_entry_exit_quote_time');return
        if row.get('intent_not_before_event_ms',0)>e['event_ms']:
            self.freeze(row,'pre_time_stop_close_quote');return
        self.advance(row,e,q)

    def mark(self,row,q):
        raw=q[0] if row['direction']>0 else q[1]
        px=bp.quant(raw*(1-row['direction']*row['slip']),row['tick'],ROUND_DOWN if row['direction']>0 else ROUND_UP)
        marked=self.cash+row['direction']*(px-row['entry'])*row['remaining']-px*row['remaining']*bp.FEE
        row['valuation_marks'].append(dict(received_ms=self.now,quote_event_ms=self.quotes[row['setup']['symbol']]['order'][0],
            price_cash_usdt=row['price_net_usdt'],remaining=row['remaining'],exit_price=px))
        self.mtm_peak=max(self.mtm_peak,marked)
        self.mtm_dd=max(self.mtm_dd,(self.mtm_peak-marked)/self.mtm_peak*100)

    def exit_fill(self,row,e,raw,quantity,reason):
        price=bp.quant(raw*(1-row['direction']*row['slip']),row['tick'],ROUND_DOWN if row['direction']>0 else ROUND_UP)
        if price<=0:raise bp.Reject('Invalid exit execution')
        gross=row['direction']*(price-row['entry'])*quantity;fee=price*quantity*bp.FEE
        row['gross_usdt']+=gross;row['fees_usdt']+=fee;row['price_net_usdt']+=gross-fee
        row['remaining']-=quantity;self.cash+=gross-fee
        row['exits'].append(dict(reason=reason,price=price,quote_price=raw,qty=quantity,
            event_ms=e['received_ms'],quote_event_ms=e['event_ms'],received_ms=e['received_ms'],quote_update_id=e['update_id'],fee_usdt=fee))

    def advance(self,row,e,q):
        direction=row['direction'];raw=q[0] if direction>0 else q[1]
        step=bp.dec(row['setup']['rules']['LOT_SIZE']['stepSize'])
        liquidity=bp.quant(q[2] if direction>0 else q[3],step,ROUND_DOWN)
        if row['be_effective_ms'] is not None and e['received_ms']>=row['be_effective_ms']:
            row['active_stop']=row['entry'];row['break_even_armed']=True
        favorable=direction*(raw-row['entry'])/row['risk']
        if favorable>row['mfe_r']:
            row['mfe_r']=favorable;row['mfe_updates'].append((e['received_ms'],favorable))
        stop=direction*(raw-row['active_stop'])<=0
        target=direction*(raw-row['tp'])>=0
        if stop and row['terminal_intent'] is None:
            row['terminal_intent']=('BREAKEVEN_AFTER_PARTIAL' if row['partial_filled'] else 'BREAKEVEN') if row['break_even_armed'] else ('SL_AFTER_PARTIAL' if row['partial_filled'] else 'SL')
            row['intent_received_ms']=e['received_ms']
        if row['terminal_intent'] is None and direction*(raw-row['partial_target'])>=0 and row['partial_remaining']>0:
            row['partial_intent']=True
        # One quote's visible liquidity is consumed once, even when jumping over
        # both partial and terminal TP. All slices execute at the observed price.
        if row['terminal_intent'] is None and row['partial_intent'] and row['partial_remaining']>0 and liquidity>0:
            quantity=min(row['partial_remaining'],row['remaining'],liquidity)
            self.exit_fill(row,e,raw,quantity,'PARTIAL_TP')
            row['partial_remaining']-=quantity;row['partial_filled']+=quantity;liquidity-=quantity
        if row['terminal_intent'] is None and target:
            row['terminal_intent']='TP_TERMINAL';row['intent_received_ms']=e['received_ms']
        if row['terminal_intent'] and liquidity>0:
            quantity=min(row['remaining'],liquidity)
            if quantity>0:self.exit_fill(row,e,raw,quantity,row['terminal_intent'])
        trigger=D(str(es.DEFAULT_POLICY['break_even_trigger_r']))
        if trigger>0 and favorable>=trigger and row['be_effective_ms'] is None:
            interval=row['setup']['interval_ms']
            row['be_effective_ms']=(e['received_ms']//interval+1)*interval
        if row['remaining']==0:
            row['status']='closed_price_path';row['terminal_received_ms']=e['received_ms']
            funding=fh.reconcile(row,self.funding,as_of_ms=e['received_ms'])
            if funding['complete']:
                self.cash-=funding['cost_usdt'];self.active=None
            else:
                # Fee/slippage price PnL is known, full equity is not. Keep the
                # allocation slot until settlement evidence is observed, never
                # size another trade against an assumed zero funding charge.
                row['capital_locked_for_funding']=True
        self.mark(row,q)
        self.peak=max(self.peak,self.cash);self.dd=max(self.dd,(self.peak-self.cash)/self.peak*100)

    def finish(self):
        for row in self.rows:
            row['funding']=dict(complete=False,cost_usdt=None,blockers=['position_not_closed'])
            if row['status']=='open':
                last=self.quotes.get(row['setup']['symbol'],{}).get('received_ms',row['fill_ms'])
                if self.now-last>es.MAX_AGE_MS:self.freeze(row,'unobserved_tape_tail')
            if row['status']=='closed_price_path':
                funding=fh.reconcile(row,self.funding);row['funding']=funding
                row['blockers'].extend(funding['blockers'])
                if funding['complete']:
                    row['net_usdt']=row['price_net_usdt']-funding['cost_usdt']
                    row['eligible_label']=True;row['label_available_at_ms']=max(row['terminal_received_ms'],funding['label_available_at_ms'])
            row['blockers']=sorted(set(row['blockers']))
        uncertain=min((r['fill_ms'] for r in self.rows if r.get('qty',0)>0 and r['status']=='incomplete_quote_path'),default=None)
        if uncertain is not None:
            for row in self.rows:
                if row.get('fill_ms',-1)>uncertain:
                    row['eligible_label']=False;row['net_usdt']=None
                    row['blockers']=sorted(set(row['blockers']+['allocation_after_unresolved_gap']))
        filled=[r for r in self.rows if r.get('qty',0)>0]
        eligible=[r for r in filled if r['eligible_label']]
        complete=bool(eligible) and len(eligible)==len(filled) and all(r['status'] not in {'waiting','waiting_confirmation','unmeasured_setup','incomplete_quote_path'} for r in self.rows)
        net=sum((r['net_usdt'] for r in eligible),D(0))
        uncertain_funding_time=any(r['funding'].get('boundary_uncertainty_ms',fh.BOUNDARY_MS)>0 and any(s['cost_usdt']!=0 for s in r['funding']['settlements']) for r in eligible)
        risk_metrics=economic_drawdowns(eligible) if complete and not self.accounting_unknown else dict(realized=None,mark_to_market=None)
        return dict(engine=ENGINE,policy=dict(es.DEFAULT_POLICY),terminal_target_field='take_profit_1',
            source_partition=self.manifest.get('partition','unassigned'),
            fee_bps_per_fill='6',fee_provenance='fixed_conservative_assumption_not_account_tier',
            slippage_bps_per_side=self.slip,fill_time_basis='local_quote_receive_paper_zero_dispatch_latency_assumption',
            funding_boundary_policy='reject_inventory_changes_within_15_seconds_plus_quote_event_receive_uncertainty',
            funding_boundary_uncertainty_ms=self.funding.boundary_ms if self.funding else fh.BOUNDARY_MS,
            drawdown_basis='outcome_reconciled_observed_quotes_not_continuous_exchange_equity',research_only=True,eligible_for_training=False,
            metrics=dict(setups=len(self.rows),entry_proxies=len(filled),closed_price_paths=sum(r['status']=='closed_price_path' for r in filled),
                qualifying_closed=len(eligible),pending_or_incomplete=sum(not r['eligible_label'] for r in filled),
                outcomes=dict(Counter(r['status'] for r in self.rows)),quote_rejections=dict(self.rejects),
                max_planned_risk_usdt=max((r['estimated_stop_loss'] for r in filled),default=D(0)),
                max_entry_notional_usdt=max((r['entry']*r['qty'] for r in filled),default=D(0)),
                net_pnl_usdt=net if complete else None,net_pnl_per_setup=net/len(self.rows) if complete else None,
                realized_drawdown_pct=None if uncertain_funding_time else risk_metrics['realized'],
                nominal_funding_time_realized_drawdown_pct=risk_metrics['realized'],
                mark_to_market_drawdown_pct=None if uncertain_funding_time else risk_metrics['mark_to_market'],
                nominal_funding_time_mark_to_market_drawdown_pct=risk_metrics['mark_to_market'],
                funding_transaction_time_unverified=uncertain_funding_time,
                evaluation_complete=complete and not self.accounting_unknown and not uncertain_funding_time),
            setups=self.rows,submitted_to_matching_engine=False,exchange_fills=0,
            filter_enabled=False,promoted=False)


def economic_drawdowns(rows):
    """Outcome metrics only: never reorder the decision stream or resize entries.

    Merge settled cash costs with already-observed quote valuations. At a tie
    without an inventory change, funding is charged before the valuation.
    Every inventory-change tie was excluded by the settlement boundary gate.
    """
    base=peak=mtm_peak=D(100);drawdown=mtm_drawdown=D(0)
    for row in sorted(rows,key=lambda r:r['fill_ms']):
        timeline=[(m['received_ms'],1,i,m) for i,m in enumerate(row['valuation_marks'])]
        timeline += [(s['event_ms'],0,i,s) for i,s in enumerate(row['funding']['settlements'])]
        funding=D(0);last=None
        for _,kind,_,item in sorted(timeline,key=lambda x:x[:3]):
            if kind==0:funding+=item['cost_usdt']
            else:last=item
            if last is None:continue
            cash=base+last['price_cash_usdt']-funding
            marked=cash+row['direction']*(last['exit_price']-row['entry'])*last['remaining']-last['exit_price']*last['remaining']*bp.FEE
            peak=max(peak,cash);mtm_peak=max(mtm_peak,marked)
            drawdown=max(drawdown,(peak-cash)/peak*100)
            mtm_drawdown=max(mtm_drawdown,(mtm_peak-marked)/mtm_peak*100)
        base+=row['net_usdt']
    return dict(realized=drawdown,mark_to_market=mtm_drawdown)


def replay(events,*,funding=None,slippage_bps=D('2')):
    if not events:raise bp.Reject('Missing tape')
    engine=Replay(events[0],funding,slippage_bps)
    for event in events[1:]:
        if event['type'] == 'capture_gap':
            engine.register_gap(event)
    for event in events[1:]:engine.step(event)
    return engine.finish()


def closed_trade_report(result, manifest):
    """Present one verified replay, without changing lifecycle or label eligibility."""
    rows = result['setups']
    eligible = [row for row in rows if row['status'] == 'closed_price_path'
                and row['eligible_label'] and row['net_usdt'] is not None]
    recent = sorted(eligible, key=lambda row: (row['terminal_received_ms'], row['fill_ms']),
                    reverse=True)[:10]
    trades = []
    for row in recent:
        setup = row['setup']
        plan = setup['plan']
        original = setup.get('original_plan')
        terminal = row['exits'][-1]['reason']
        net = row['net_usdt']
        slip_and_tick_cost = row['direction'] * (
            (row['entry'] - row['entry_quote']) * row['qty']
            + sum((leg['quote_price'] - leg['price']) * leg['qty'] for leg in row['exits'])
        )
        trades.append(dict(setup_id=row['id'], symbol=setup['symbol'], side=plan['side'],
            signal_received_ms=setup['received_ms'], confirmation_ms=row['confirmation_ms'],
            fill_received_ms=row['fill_ms'], fill_quote_event_ms=row['fill_quote_event_ms'],
            planned_entry_price=plan.get('entry_price'), entry_quote_price=row['entry_quote'],
            paper_entry_price=row['entry'], entry_qty=row['qty'], requested_qty=row['requested'],
            planned_initial_stop=plan['stop_loss'], initial_stop=row['stop'],
            break_even_stop=row['entry'] if row['break_even_armed'] else None,
            break_even_effective_ms=row['be_effective_ms'] if row['break_even_armed'] else None,
            partial_tp_target=row['partial_target'] if row['partial_requested'] else None,
            planned_tp1=plan['take_profit_1'], terminal_tp_target=row['tp'],
            tp2_reference=original.get('take_profit_2') if isinstance(original, dict) else None,
            exit_legs=row['exits'], terminal_reason=terminal, closed_received_ms=row['terminal_received_ms'],
            partial_then_break_even=terminal == 'BREAKEVEN_AFTER_PARTIAL',
            slip_and_tick_cost_usdt=slip_and_tick_cost, fees_usdt=row['fees_usdt'],
            funding_cost_usdt=row['funding']['cost_usdt'], net_pnl_usdt=net,
            outcome='win' if net > 0 else 'loss' if net < 0 else 'flat'))

    metrics = result['metrics']
    source = 'unverified_quote_tape'
    if manifest.get('partition') == 'synthetic_fixture':
        source = 'synthetic_fixture'
    elif manifest.get('provenance') == RECORDER_PROVENANCE:
        # The CLI calls this only after read_tape checked the final cursor.
        source = 'finalized_demo_quote_paper'
    portfolio_net = metrics['net_pnl_usdt']
    wins = sum(t['outcome'] == 'win' for t in trades)
    setups, entries = metrics['setups'], metrics['entry_proxies']
    return dict(source_kind=source, starting_equity_usdt=REFERENCE_EQUITY_USDT,
        portfolio_net_pnl_usdt=portfolio_net,
        portfolio_return_pct=portfolio_net / REFERENCE_EQUITY_USDT * 100 if portfolio_net is not None else None,
        funding_transaction_time_unverified=metrics['funding_transaction_time_unverified'],
        fill_rate=dict(observed_paper_entries=entries, recorded_setups=setups,
                       ratio=D(entries) / setups if setups else None),
        terminal_target_field=result['terminal_target_field'],
        evaluable_closed=len(eligible),
        observed_entries_without_evaluable_close=entries-len(eligible),
        latest_ten=dict(count=len(trades), wins=wins,
            win_rate=D(wins) / len(trades) if trades else None,
            net_pnl_usdt=sum(t['net_pnl_usdt'] for t in trades) if trades else None,
            losses=sum(t['outcome']=='loss' for t in trades), flats=sum(t['outcome']=='flat' for t in trades),
            losing_sl=sum(t['outcome']=='loss' and t['terminal_reason'] in {'SL','SL_AFTER_PARTIAL'} for t in trades),
            partial_tp=sum(any(leg['reason']=='PARTIAL_TP' for leg in t['exit_legs']) for t in trades),
            terminal_tp=sum(t['terminal_reason']=='TP_TERMINAL' for t in trades),
            partial_then_be=sum(t['partial_then_break_even'] for t in trades), trades=trades))


def read_tape(path):
    path=Path(path)
    if path.is_symlink() or path.stat().st_size>64*1024*1024:raise bp.Reject('Only bounded local tapes are permitted')
    raw=path.read_bytes();events=[json.loads(line) for line in raw.splitlines() if line.strip()]
    if not events or events[0].get('type')!='dataset':raise bp.Reject('Dataset manifest required')
    # Real recorder tapes must have a finalized, matching cursor/receipt.
    if events[0].get('provenance') == RECORDER_PROVENANCE:
        root=path.parent;cp=json.loads((root/'forward_checkpoint.json').read_text());receipt=json.loads((root/'receipt.json').read_text())
        from futures_demo.scanner_recorder import CONTRACT_HASH
        if (cp.get('format')!='bounded-forward-checkpoint-v1' or cp.get('contract_hash')!=CONTRACT_HASH
                or events[0].get('contract_hash')!=CONTRACT_HASH or cp.get('final') is not True or cp['arrival_bytes']!=len(raw)
                or cp['arrival_sha256']!=sha256(raw).hexdigest() or receipt['input_sha256']!=cp['arrival_sha256']):
            raise bp.Reject('Real forward tape must be finalized and hash-verified')
    return events,sha256(raw).hexdigest()
