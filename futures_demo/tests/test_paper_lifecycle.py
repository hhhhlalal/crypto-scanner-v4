"""Synthetic mechanism tests only; these fixtures never enter the training store."""
from copy import deepcopy
from decimal import Decimal as D
from pathlib import Path
import io,json,sys,tempfile,unittest
from contextlib import redirect_stdout
from unittest.mock import patch
import urllib.request

from futures_demo import binance_preview as bp,execution_study as es
from futures_demo import funding_history as fh,paper_lifecycle as pl
from futures_demo.tests.test_execution_study import setup


def manifest():return dict(type='dataset',partition='synthetic_fixture',dataset_id='mechanics_not_training')


def quote(stamp,bid='99.9',ask='100.1',size='10',symbol='ETHUSDT'):
    return dict(type='quote',source=bp.HOST,symbol=symbol,received_ms=stamp,event_ms=stamp,
                update_id=stamp,bid=bid,ask=ask,bid_qty=size,ask_qty=size)


def proof(rows=(),start=2000,end=7000,received=7000,symbol='ETHUSDT'):
    return dict(format=fh.FORMAT,source=fh.SOURCE,fixture=True,nominal_funding_fixture=True,windows=[dict(symbol=symbol,start_ms=start,end_ms=end,
        received_ms=received,pages=[dict(query=dict(symbol=symbol,startTime=start,endTime=end,limit=1000),rows=list(rows))])])


def settlement(stamp,rate='.001',mark='100',symbol='ETHUSDT'):
    return dict(symbol=symbol,fundingTime=stamp,fundingRate=rate,markPrice=mark)


def run(events,funding=None,slip='0'):
    return pl.replay([manifest(),*events],funding=funding,slippage_bps=D(slip))


def partial_be(side='LONG'):
    if side=='LONG':prices=[('101.9','102.1'),('102.6','102.8'),('100.1','100.3'),('100.1','100.3')]
    else:prices=[('97.9','98.1'),('97.2','97.4'),('99.7','99.9'),('99.7','99.9')]
    return [setup(side=side),quote(2100),*[quote(t,*p) for t,p in zip([2300,2400,2500,3100],prices)]]


class LifecycleTests(unittest.TestCase):
    def test_long_short_partial_then_be_effective_next_bar_all_costs(self):
        for side in ['LONG','SHORT']:
            events=partial_be(side);result=run(events,proof());row=result['setups'][0]
            self.assertTrue(row['eligible_label'],row)
            self.assertEqual([e['reason'] for e in row['exits']],['PARTIAL_TP','BREAKEVEN_AFTER_PARTIAL'])
            self.assertEqual(row['exits'][-1]['event_ms'],3100)
            self.assertEqual(row['be_effective_ms'],3000)
            self.assertEqual(row['active_stop'],row['entry'])
            self.assertEqual(row['remaining'],0)
            self.assertEqual(sum(e['qty'] for e in row['exits']),row['qty'])
            self.assertLessEqual(row['estimated_stop_loss'],1)
            self.assertLessEqual(row['entry']*row['qty'],100)
            self.assertGreater(row['net_usdt'],0)
            gross=sum(row['direction']*(e['price']-row['entry'])*e['qty'] for e in row['exits'])
            fees=row['entry']*row['qty']*bp.FEE+sum(e['price']*e['qty']*bp.FEE for e in row['exits'])
            self.assertEqual(row['net_usdt'],gross-fees)
            self.assertEqual(row['label_available_at_ms'],7000)
            self.assertFalse(result['eligible_for_training']);self.assertFalse(result['promoted'])

    def test_partial_does_not_move_sl_before_native_one_r_trigger(self):
        events=[setup(),quote(2100),quote(2300,'101.9','102.1'),quote(2500,'97.8','98')]
        row=run(events,proof())['setups'][0]
        self.assertEqual([e['reason'] for e in row['exits']],['PARTIAL_TP','SL_AFTER_PARTIAL'])
        self.assertFalse(row['break_even_armed'])

    def test_stop_uses_exit_side_and_first_observed_price_not_stop_threshold(self):
        for side,bid,ask,expected in [('LONG','97.3','106','97.3'),('SHORT','94','102.7','102.7')]:
            row=run([setup(side=side),quote(2100),quote(2300,bid,ask)],proof())['setups'][0]
            self.assertEqual(len(row['exits']),1)
            self.assertEqual(row['exits'][0]['reason'],'SL')
            self.assertEqual(row['exits'][0]['price'],D(expected))

    def test_terminal_tp_and_partial_share_liquidity_and_do_not_wait_for_better_price(self):
        events=[setup(),quote(2100),quote(2300,'106','106.2',size='.1'),quote(2400,'101','101.2')]
        row=run(events,proof())['setups'][0]
        self.assertEqual(row['exits'][0]['qty'],D('.1'))
        self.assertEqual(row['exits'][0]['reason'],'PARTIAL_TP')
        self.assertEqual(row['exits'][1]['reason'],'TP_TERMINAL')
        self.assertEqual(row['exits'][1]['price'],D('101'))
        self.assertEqual(row['remaining'],0)
        self.assertEqual(row['tp'],D('105'))

    def test_short_terminal_uses_ask_and_no_double_consumption(self):
        row=run([setup(side='SHORT'),quote(2100),quote(2300,'94.8','95')],proof())['setups'][0]
        self.assertEqual([e['reason'] for e in row['exits']],['PARTIAL_TP','TP_TERMINAL'])
        self.assertTrue(all(e['price']==D(95) for e in row['exits']))
        self.assertEqual(sum(e['qty'] for e in row['exits']),row['qty'])

    def test_thin_book_exit_remains_open_and_no_dca(self):
        row=run([setup(),quote(2100,size='.15'),quote(2300,'97','97.2',size='.05')],proof())['setups'][0]
        self.assertEqual(row['qty'],D('.15'));self.assertTrue(row['partially_filled'])
        self.assertEqual(row['remaining'],D('.10'));self.assertEqual(row['status'],'open')
        self.assertIsNone(row['net_usdt']);self.assertFalse(row['eligible_label'])

    def test_gap_freezes_inventory_and_keeps_portfolio_slot(self):
        gap=dict(type='capture_gap',symbol='ETHUSDT',received_ms=2400,start_ms=2200,end_ms=2400)
        events=[setup(),quote(2100),gap,quote(2500,'106','106.2'),setup('other',now=2600)]
        report=run(events,proof());row=report['setups'][0]
        self.assertEqual(row['status'],'incomplete_quote_path');self.assertEqual(row['exits'],[])
        self.assertEqual(report['setups'][1]['status'],'busy')
        self.assertIsNone(report['metrics']['net_pnl_usdt'])

    def test_implicit_silence_stale_future_and_out_of_order_block(self):
        for q in [quote(5000,'106','106.2'),dict(quote(2300),event_ms=9000),dict(quote(2300),update_id=1)]:
            row=run([setup(),quote(2100),q],proof())['setups'][0]
            self.assertEqual(row['status'],'incomplete_quote_path')
            self.assertFalse(row['eligible_label'])

    def test_late_gap_cannot_retroactively_label_a_close(self):
        events=partial_be()+[dict(type='capture_gap',symbol='ETHUSDT',received_ms=4000,start_ms=2200,end_ms=2400)]
        row=run(events,proof())['setups'][0]
        self.assertFalse(row['eligible_label']);self.assertIsNone(row['net_usdt'])

    def test_time_stop_waits_for_closed_bar_and_next_quote_not_candle_price(self):
        events=[setup(),quote(2100)]
        for start in range(2000,14000,1000):
            end=start+1000
            events.extend([dict(type='candle',setup_id='s1',received_ms=end,bar=dict(event_time_ms=start,open=100,high=110,low=90,close=108,volume=1)),
                           quote(end+1,'100.1','100.3')])
        row=run(events,proof(start=2000,end=15000,received=15000))['setups'][0]
        self.assertEqual(row['exits'][0]['reason'],'TIME_STOP')
        self.assertEqual(row['exits'][0]['received_ms'],14001)
        self.assertEqual(row['exits'][0]['price'],D('100.1'))
        self.assertLess(row['mfe_r'],D('.3'))
        self.assertEqual(len(row['exits']),1)

    def test_time_stop_can_use_quote_clock_proof_without_candle_price(self):
        events=[setup(),quote(2100),*[quote(t,'100.1','100.3') for t in range(3000,14001,1000)]]
        row=run(events,proof(start=2000,end=15000,received=15000))['setups'][0]
        self.assertEqual(row['exits'][-1]['event_ms'],14000)
        self.assertEqual(row['exits'][-1]['reason'],'TIME_STOP')

    def test_arrival_order_is_not_sorted_to_create_a_fill(self):
        with self.assertRaises(bp.Reject):run([setup(),quote(2300),quote(2200)])

    def test_future_candle_rejected_and_missing_holding_bar_not_backfilled(self):
        candle=dict(type='candle',setup_id='s1',received_ms=3000,bar=dict(event_time_ms=3000))
        with self.assertRaises(bp.Reject):run([setup(),quote(2100),candle])
        candle.update(received_ms=4000)
        row=run([setup(),quote(2100),quote(3000),candle])['setups'][0]
        self.assertEqual(row['status'],'incomplete_quote_path')

    def test_manual_exit_and_production_quote_cannot_supply_fake_labels(self):
        with self.assertRaises(bp.Reject):run([setup(),dict(type='exit',received_ms=2200)])
        q=quote(2200);q['source']='https://fapi.binance.com'
        row=run([setup(),quote(2100),q])['setups'][0]
        self.assertEqual(row['status'],'incomplete_quote_path')

    def test_actual_entry_slippage_and_exit_tick_rounding(self):
        row=run([setup(),quote(2100),quote(2300,'97.3','97.5')],proof(),slip='2')['setups'][0]
        self.assertEqual(row['entry'],D('100.2'));self.assertEqual(row['exits'][0]['price'],D('97.2'))
        self.assertLess(row['net_usdt'],row['gross_usdt'])


class FundingTests(unittest.TestCase):
    def test_sign_long_short_positive_negative_and_partial_inventory(self):
        for side in ['LONG','SHORT']:
            for rate in ['.001','-.001']:
                f=proof([settlement(2250,rate),settlement(2350,rate),settlement(3200,rate)])
                row=run(partial_be(side),f)['setups'][0]
                records=row['funding']['settlements']
                self.assertEqual([r['qty'] for r in records],[row['qty'],row['qty']-row['partial_filled']])
                expected=row['direction']*sum((r['qty']*D(100)*D(rate) for r in records),D(0))
                self.assertEqual(row['funding']['cost_usdt'],expected)
                self.assertEqual(row['net_usdt'],row['price_net_usdt']-expected)

    def test_funding_between_book_event_and_observable_execution_is_ambiguous(self):
        events=partial_be();events[1]['event_ms']=2090
        row=run(events,proof([settlement(2095)]))['setups'][0]
        self.assertEqual(row['fill_event_ms'],2100)
        self.assertEqual(row['fill_quote_event_ms'],2090)
        self.assertFalse(row['eligible_label']);self.assertIsNone(row['net_usdt'])
        self.assertIn('ambiguous_settlement_inventory_boundary',row['blockers'])

    def test_net_drawdown_includes_funding_as_outcome_not_decision_feature(self):
        events=[setup(),quote(2100),quote(2300,'99.8','100'),quote(2500,'97.8','98')]
        row_without=run(events,proof())
        row_with=run(events,proof([settlement(2200)]))
        self.assertGreater(row_with['metrics']['realized_drawdown_pct'],row_without['metrics']['realized_drawdown_pct'])
        self.assertGreater(row_with['metrics']['mark_to_market_drawdown_pct'],row_without['metrics']['mark_to_market_drawdown_pct'])
        self.assertEqual(row_with['setups'][0]['qty'],row_without['setups'][0]['qty'])

    def test_fixture_funding_cannot_label_forward_tape(self):
        with self.assertRaises(bp.Reject):pl.replay([dict(type='dataset',partition='forward'),*partial_be()],funding=proof())

    def test_real_processing_margin_and_outside_nominal_holding_window(self):
        s=setup(now=120000);s.update(created_ms=60000,interval_ms=60000,expires_ms=600000)
        s['bars'][0]['event_time_ms']=60000
        events=[s,quote(120100),*[quote(t) for t in range(121100,160000,1000)],quote(160100,'97.8','98')]
        for stamp,eligible in [(140000,True),(115000,False),(125000,False),(165000,False)]:
            f=proof([settlement(stamp)],start=100000,end=180000,received=180000)
            f['nominal_funding_fixture']=False
            result=run(events,f);row=result['setups'][0]
            self.assertEqual(result['funding_boundary_uncertainty_ms'],15000)
            self.assertEqual(row['eligible_label'],eligible,row['blockers'])
            if eligible:
                self.assertEqual(row['funding']['cost_usdt'],row['qty']*D(100)*D('.001'))
                self.assertIsNone(result['metrics']['realized_drawdown_pct'])
                self.assertTrue(result['metrics']['funding_transaction_time_unverified'])
            else:self.assertIn('ambiguous_settlement_inventory_boundary',row['blockers'])

    def test_unpadded_history_does_not_prove_no_nearby_funding(self):
        f=proof();f['nominal_funding_fixture']=False
        row=run(partial_be(),f)['setups'][0]
        self.assertFalse(row['eligible_label']);self.assertIn('funding_coverage_missing',row['blockers'])

    def test_same_ms_entry_partial_or_close_is_unknown_not_arbitrary_order(self):
        for stamp in [2100,2300,3100]:
            row=run(partial_be(),proof([settlement(stamp)]))['setups'][0]
            self.assertFalse(row['eligible_label']);self.assertIsNone(row['net_usdt'])
            self.assertIn('ambiguous_settlement_inventory_boundary',row['blockers'])

    def test_missing_funding_or_mark_not_assumed_zero(self):
        for f,reason in [(None,'funding_coverage_missing'),(proof([settlement(2250,mark=None)]),'funding_mark_price_missing')]:
            row=run(partial_be(),f)['setups'][0]
            self.assertEqual(row['status'],'closed_price_path');self.assertFalse(row['eligible_label'])
            self.assertIsNone(row['funding']['cost_usdt']);self.assertIn(reason,row['blockers'])

    def test_empty_exhausted_public_response_is_proof_of_no_settlement(self):
        row=run(partial_be(),proof())['setups'][0]
        self.assertTrue(row['funding']['complete']);self.assertEqual(row['funding']['cost_usdt'],0)

    def test_funding_after_trade_close_does_not_charge(self):
        row=run(partial_be(),proof([settlement(4000)]))['setups'][0]
        self.assertEqual(row['funding']['cost_usdt'],0)

    def test_missing_coverage_gap_not_bridged_by_zero_rate(self):
        f=proof([settlement(2250,rate='0')],end=2500)
        row=run(partial_be(),f)['setups'][0]
        self.assertIsNone(row['net_usdt']);self.assertIn('funding_coverage_missing',row['blockers'])

    def test_adjacent_windows_cover_but_overlapping_inconsistent_histories_reject(self):
        f=proof(start=2000,end=2500);f['windows']+=proof(start=2501,end=7000)['windows']
        self.assertTrue(run(partial_be(),f)['setups'][0]['eligible_label'])
        bad=proof();bad['windows']+=proof([settlement(2250)])['windows']
        with self.assertRaises(bp.Reject):fh.validate(bad)

    def test_no_reentry_using_funding_that_was_only_observed_later(self):
        events=partial_be()+[setup('blocked',now=4000),quote(7100),setup('later',now=7200),quote(7300)]
        result=run(events,proof())
        self.assertEqual(result['setups'][1]['status'],'busy')
        later=result['setups'][2]
        self.assertEqual(later['status'],'open')
        self.assertLessEqual(later['estimated_stop_loss'],min(D(1),later['equity_before_entry']*D('.01')))

    def test_public_funding_query_does_not_allow_production_post_or_signature(self):
        for url,method in [('https://fapi.binance.com/fapi/v1/fundingRate?symbol=ETHUSDT&startTime=1&endTime=2&limit=1000','GET'),
            (fh.SOURCE+'?symbol=ETHUSDT&startTime=1&endTime=2&limit=1000','POST'),
            (fh.SOURCE+'?symbol=ETHUSDT&startTime=1&endTime=2&limit=1000&signature=x','GET'),
            (fh.SOURCE+'?symbol=SOLUSDT&startTime=1&endTime=2&limit=1000','GET')]:
            with patch.object(bp.urllib.request,'build_opener') as socket:
                with self.assertRaises((bp.Reject,ValueError)):bp._http(urllib.request.Request(url,method=method))
                socket.assert_not_called()

    def test_credential_headers_and_payload_rejected_before_network(self):
        url=fh.SOURCE+'?symbol=ETHUSDT&startTime=1&endTime=2&limit=1000'
        for headers,data in [({'X-MBX-APIKEY':'dummy-not-a-key'},None),({'Authorization':'dummy'},None),({},b'x')]:
            with patch.object(bp.urllib.request,'build_opener') as socket:
                with self.assertRaises(bp.Reject):bp._http(urllib.request.Request(url,headers=headers,data=data,method='GET'))
                socket.assert_not_called()

    def test_collector_validates_clock_pagination_and_never_overrides_origin(self):
        with patch.object(bp,'_get',side_effect=[dict(serverTime=50000),[],[]]) as get,patch.object(fh.time,'time_ns',return_value=50000*1000000):
            f=fh.collect(2000,7000);fh.validate(f)
        self.assertEqual(get.call_count,3)
        self.assertTrue(all(call.args[0] in ['/fapi/v1/time','/fapi/v1/fundingRate'] for call in get.call_args_list))
        with patch.object(bp,'_get',return_value=dict(serverTime=1)) as get:
            with self.assertRaises(bp.Reject):fh.collect(2000,7000)
        self.assertEqual(get.call_count,1)

    def test_full_page_without_exhaustion_duplicates_and_bad_source_reject(self):
        rows=[settlement(t) for t in range(2000,3000)]
        for f in [proof(rows),proof([settlement(2250),settlement(2250)]),dict(proof(),source='https://fapi.binance.com/fapi/v1/fundingRate')]:
            with self.assertRaises(bp.Reject):fh.validate(f)


class CliTests(unittest.TestCase):
    def test_paper_replay_entrypoint_fixture_is_research_only(self):
        with tempfile.TemporaryDirectory() as directory:
            events=Path(directory)/'fixture.jsonl';funding=Path(directory)/'funding.json'
            events.write_text(''.join(json.dumps(e)+'\n' for e in [manifest(),*partial_be()]))
            funding.write_text(json.dumps(proof()))
            with patch.object(sys,'argv',['execution_study','paper-replay','--events',str(events),'--funding',str(funding)]),redirect_stdout(io.StringIO()) as out:
                es.main()
            result=json.loads(out.getvalue())
            self.assertEqual(result['metrics']['qualifying_closed'],1)
            self.assertTrue(result['research_only']);self.assertFalse(result['eligible_for_training'])
            self.assertFalse(result['submitted_to_matching_engine'])


if __name__=='__main__':unittest.main()
