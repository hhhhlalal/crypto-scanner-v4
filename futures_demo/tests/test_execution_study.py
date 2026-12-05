from copy import deepcopy
from decimal import Decimal as D
import json
import io
from contextlib import redirect_stdout
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import urllib.request

from futures_demo import binance_preview as bp
from futures_demo import execution_study as es
from futures_demo.tests.test_binance_preview import RULES


def setup(ident='s1', symbol='ETHUSDT', side='LONG', now=2000):
    long = side == 'LONG'
    return dict(type='setup', id=ident, symbol=symbol, created_ms=now-1000,
                received_ms=now, interval_ms=1000, expires_ms=now+5000,
                funding_reserve_pct='.08', rules=deepcopy(RULES),
                plan=dict(side=side, entry_low=99, entry_high=101, entry_price=100,
                          stop_loss=98 if long else 102, take_profit_1=105 if long else 95),
                bars=[dict(event_time_ms=now-1000, open=99.5 if long else 100.5,
                           high=101, low=99, close=100)])


def quote(now=2100, side='LONG', size='1', update=1):
    return dict(type='quote', source=bp.HOST, symbol='ETHUSDT', received_ms=now,
                event_ms=now, update_id=update, bid='99.9', ask='100.1',
                bid_qty=size, ask_qty=size)


def exit_event(ident='s1', now=3000, price='105', fraction='1', reason='TP1'):
    return dict(type='exit', policy_id='confirmed-partial-v1', setup_id=ident,
                received_ms=now, event_ms=now, fraction=fraction, price=price, reason=reason)


def manifest():
    return dict(type='dataset', dataset_id='synthetic-mechanics-not-performance',
                partition='holdout', unused_for_threshold_selection=True,
                policy_id=es.POLICY_ID, funding_complete=True)


class SafetyTests(unittest.TestCase):
    def test_origin_and_matching_paths_blocked_before_socket(self):
        for url, method in [('https://fapi.binance.com/fapi/v1/order', 'POST'),
                            ('https://demo-fapi.binance.com/fapi/v1/order', 'POST'),
                            ('https://demo-fapi.binance.com/fapi/v1/batchOrders', 'POST'),
                            ('https://demo-fapi.binance.com.evil/fapi/v1/time', 'GET'),
                            ('http://demo-fapi.binance.com/fapi/v1/time', 'GET'),
                            ('https://demo-fapi.binance.com:443/fapi/v1/time', 'GET'),
                            ('https://demo-fapi.binance.com/fapi/v1/order/test', 'GET'),
                            ('https://demo-fapi.binance.com/fapi/v1/order/test', 'POST')]:
            with self.subTest(url=url), patch.object(bp.urllib.request, 'build_opener') as opener:
                with self.assertRaises(bp.Reject):
                    bp._http(urllib.request.Request(url, method=method))
                opener.assert_not_called()

    def test_cli_signed_flag_fails_before_scanner_or_network(self):
        from argparse import Namespace
        with patch.object(bp, 'from_scanner') as scanner, patch.object(bp, '_get') as get:
            with self.assertRaises(bp.Reject):
                bp.run(Namespace(fixture=False, signed_test=True, symbol='ETHUSDT'))
            scanner.assert_not_called()
            get.assert_not_called()

    def test_redirects_are_disabled(self):
        self.assertIsNone(bp.NoRedirect().redirect_request(None, None, 302, '', {},
                                                         'https://fapi.binance.com/fapi/v1/order'))

    @patch.object(bp, '_get', return_value=dict(symbol='ETHUSDT', bidPrice='99', askPrice='101',
                                               bidQty='2', askQty='3', time=1000, lastUpdateId=7))
    def test_quote_records_times_depth_and_rtt(self, get):
        with patch.object(bp.time, 'time_ns', side_effect=[1_000_000_000, 1_020_000_000]), \
             patch.object(bp.time, 'monotonic_ns', side_effect=[0, 20_000_000]):
            q = bp.observe_quote('ETHUSDT')
        self.assertEqual(q['received_ms'], 1020)
        self.assertEqual(q['request_rtt_ms'], 20)
        self.assertEqual(q['event_age_ms'], 20)
        self.assertEqual(q['ask_qty'], '3')


class ReplayTests(unittest.TestCase):
    def replay(self, events, **kw):
        return es.replay([manifest(), *events], **kw)

    def test_confirm_uses_original_midpoint_not_relaxed_zone(self):
        s = setup()
        self.assertEqual(es.confirmed(s), 2000)
        s['bars'][0]['close'] = 99.9
        with self.assertRaises(bp.Reject):
            es.confirmed(s)
        s = setup(side='SHORT')
        self.assertEqual(es.confirmed(s), 2000)
        s['bars'][0]['close'] = 100.1
        with self.assertRaises(bp.Reject):
            es.confirmed(s)

    def test_future_candle_cannot_confirm(self):
        s = setup()
        s['bars'][0]['event_time_ms'] += 1
        with self.assertRaises(bp.Reject):
            es.confirmed(s)

    def test_both_sides_use_opening_executable_quote_and_all_costs(self):
        for side, target in [('LONG', '105'), ('SHORT', '95')]:
            events = [setup(side=side), quote(), exit_event(price=target)]
            r = self.replay(events)
            p = r['setups'][0]
            self.assertEqual(p['entry'], D('100.2') if side == 'LONG' else D('99.8'))
            self.assertEqual(p['entry_quote'], D('100.1') if side == 'LONG' else D('99.9'))
            self.assertEqual(p['confirmation_to_quote_ms'], 100)
            self.assertLessEqual(p['estimated_stop_loss'], 1)
            self.assertLessEqual(p['qty'] * p['entry'], 100)
            gross = p['direction'] * (p['exits'][0]['price'] - p['entry']) * p['qty']
            fees = (p['entry'] + p['exits'][0]['price']) * p['qty'] * bp.FEE
            self.assertEqual(p['net'], gross-fees)
            self.assertEqual(r['metrics']['closed'], 1)

    def test_first_quote_outside_zone_cannot_choose_better_future_quote(self):
        q = quote()
        q.update(bid='101.9', ask='102.1')
        r = self.replay([setup(), q, quote(2200, update=2)])
        self.assertEqual(r['setups'][0]['status'], 'execution_rejected')
        self.assertEqual(r['metrics']['fills'], 0)

    def test_stale_future_and_pre_signal_quotes_cannot_fill(self):
        for event_ms, received in [(1999, 2100), (2101, 2100), (2001, 5000)]:
            q = quote(received)
            q['event_ms'] = event_ms
            r = self.replay([setup(), q])
            self.assertEqual(r['metrics']['fills'], 0)
            self.assertTrue(r['metrics']['quote_rejections'])

    def test_duplicate_quotes_rejected_and_no_dca(self):
        r = self.replay([setup(), quote(size='.01'), quote(2200, size='50'), exit_event()])
        p = r['setups'][0]
        self.assertEqual(p['qty'], D('.01'))
        self.assertTrue(p['partially_filled'])
        self.assertIn('Duplicate/out-of-order quote', r['metrics']['quote_rejections'])

    def test_visible_partial_cancel_remainder_and_fractional_exits(self):
        r = self.replay([setup(), quote(size='.011'), exit_event(fraction='.5'),
                         exit_event(now=4000, price='98', fraction='.5', reason='SL_AFTER_PARTIAL')])
        p = r['setups'][0]
        self.assertEqual(p['remaining'], 0)
        self.assertEqual(len(p['exits']), 2)
        self.assertEqual(r['metrics']['closed'], 1)

    def test_unconfirmed_setup_remains_in_denominator_and_cannot_fill(self):
        s = setup()
        s['bars'][0]['close'] = 99.9
        r = self.replay([s, quote(), setup('btc', 'BTCUSDT', now=8000)])
        self.assertEqual(r['metrics']['setups'], 2)
        self.assertEqual(r['metrics']['fills'], 0)
        self.assertEqual(r['setups'][0]['status'], 'no_confirmation_expired')

    def test_incremental_confirmation_requires_a_new_observable_quote(self):
        s = setup()
        s['bars'] = []
        candle = dict(type='candle', setup_id='s1', received_ms=3000,
                      bar=dict(event_time_ms=2000, open=99.5, high=101, low=99, close=100))
        # First candle must be contiguous from setup creation.
        s['created_ms'] = 2000
        q1, q2 = quote(2500), quote(3100, update=2)
        r = self.replay([s, q1, candle, q2, exit_event(now=4000)])
        self.assertEqual(r['setups'][0]['fill_ms'], 3100)
        self.assertEqual(r['setups'][0]['confirmation_ms'], 3000)
        self.assertEqual(r['metrics']['closed'], 1)

    def test_minimum_notional_must_not_round_up(self):
        s = setup()
        s['rules']['MIN_NOTIONAL']['notional'] = '100.01'
        r = self.replay([s, quote()])
        self.assertEqual(r['setups'][0]['status'], 'execution_rejected')

    def test_one_pending_or_open_across_btc_eth(self):
        r = self.replay([setup(), setup('btc', 'BTCUSDT'), quote(),
                         setup('btc2', 'BTCUSDT', now=2300), exit_event()])
        self.assertEqual([r['status'] for r in r['setups']], ['closed', 'busy', 'busy'])
        self.assertEqual(r['metrics']['fill_rate'], D(1)/3)

    def test_funding_signed_both_directions_and_remaining_partial(self):
        for side, sign in [('LONG', 1), ('SHORT', -1)]:
            funding = dict(type='funding', symbol='ETHUSDT', event_ms=2600, received_ms=2600,
                           mark_price='100', rate='.001')
            base = [setup(side=side), quote(), exit_event(now=2500, fraction='.5')]
            a = self.replay([*base, funding, exit_event(now=3000, fraction='.5')])
            b = self.replay([*base, exit_event(now=3000, fraction='.5')])
            qty = a['setups'][0]['qty']
            self.assertEqual(b['metrics']['net_pnl_usdt'] - a['metrics']['net_pnl_usdt'],
                             D(sign) * qty * D('.5') * D(100) * D('.001'))

    def test_compare_single_filter_default_off_same_input_and_slip_stress(self):
        s = setup()
        s['plan']['take_profit_1'] = '101'
        events = [manifest(), s, quote(), exit_event(price='101')]
        before = deepcopy(events)
        report = es.compare(events)
        self.assertEqual(events, before)
        self.assertFalse(es.replay(events)['filter_enabled'])
        self.assertEqual(report['comparisons']['2']['baseline']['metrics']['fills'], 1)
        self.assertEqual(report['comparisons']['2']['net_rr_filter']['metrics']['fills'], 0)
        self.assertLessEqual(report['comparisons']['5']['baseline']['metrics']['net_pnl_usdt'],
                             report['comparisons']['2']['baseline']['metrics']['net_pnl_usdt'])
        events[0]['unused_for_threshold_selection'] = False
        with self.assertRaises(bp.Reject):
            es.compare(events)

    def test_delayed_funding_across_partial_or_close_requires_reconciliation(self):
        f = dict(type='funding', symbol='ETHUSDT', event_ms=2400, received_ms=4000,
                 mark_price='100', rate='.001')
        for fraction in ('.5', '1'):
            with self.assertRaises(bp.Reject):
                self.replay([setup(), quote(), exit_event(fraction=fraction), f])

    def test_pending_expiry_releases_cross_symbol_slot(self):
        r = self.replay([setup(), setup('btc', 'BTCUSDT', now=8000)])
        self.assertEqual([x['status'] for x in r['setups']], ['no_quote_expired', 'waiting'])

    def test_arrival_order_duplicate_ids_and_overclose_fail(self):
        for events in ([setup(), quote(1900)], [setup(), setup()],
                       [setup(), quote(), exit_event(fraction='.75'), exit_event(now=4000, fraction='.5')]):
            with self.assertRaises(bp.Reject):
                self.replay(events)

    def test_drawdown_includes_open_mark_to_market_and_costs(self):
        q = quote(2200, update=2)
        q.update(bid='98', ask='98.1')
        r = self.replay([setup(), quote(), q])
        self.assertGreater(r['metrics']['mark_to_market_max_drawdown_pct'],
                           r['metrics']['realized_max_drawdown_pct'])
        self.assertEqual(r['metrics']['open_positions'], 1)
        self.assertEqual(r['metrics']['evaluation'], 'insufficient_closed_sample')

    def test_measure_entry_point_validates_confirmation_then_records_without_orders(self):
        with tempfile.TemporaryDirectory() as folder:
            source, target = Path(folder)/'setup.json', Path(folder)/'recording.jsonl'
            source.write_text(json.dumps(setup()))
            args = ['study', 'measure', '--setup', str(source), '--output', str(target)]
            with patch.object(sys, 'argv', args), patch.object(es.time, 'time_ns', return_value=2_000_000_000), \
                 patch.object(bp, '_get', return_value={}) as get, patch.object(bp, 'rules_for', return_value=RULES), \
                 patch.object(bp, 'observe_quote', return_value=quote()) as observe, redirect_stdout(io.StringIO()) as output:
                es.main()
            recording = [json.loads(x) for x in target.read_text().splitlines()]
            self.assertEqual([x['type'] for x in recording], ['dataset', 'setup', 'quote'])
            self.assertEqual(json.loads(output.getvalue())['metrics']['fills'], 1)
            get.assert_called_once_with('/fapi/v1/exchangeInfo')
            observe.assert_called_once_with('ETHUSDT')

    def test_cli_replay_and_compare_real_entry_point_offline(self):
        events = [manifest(), setup(), quote(), exit_event()]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'events.jsonl'
            path.write_text(''.join(json.dumps(x)+'\n' for x in events))
            for command in ('replay', 'compare'):
                run = subprocess.run([sys.executable, '-m', 'futures_demo.execution_study', command,
                                      '--events', str(path)], capture_output=True, text=True)
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertIn('input_sha256', json.loads(run.stdout))


def execution(trade=1, last='.01', total='.01', now=1000):
    return dict(e='ORDER_TRADE_UPDATE', source=bp.HOST, received_ms=now+10,
                o=dict(s='ETHUSDT', i=7, t=trade, x='TRADE', S='BUY', T=now,
                       l=last, L='100', q='.03', z=total, n='.001', N='USDT'))


class FillAuditTests(unittest.TestCase):
    def test_partial_full_and_reconnect_duplicate(self):
        e = execution()
        report = es.audit_demo_fills([e, deepcopy(e), execution(2, '.02', '.03', 2000)])
        order = report['orders'][0]
        self.assertEqual(order['filled_qty'], D('.03'))
        self.assertEqual(order['status'], 'FILLED')
        self.assertEqual(order['commission_usdt'], D('.002'))
        self.assertEqual(len(order['fills']), 2)
        self.assertEqual(es.audit_demo_fills([e])['orders'][0]['status'], 'PARTIALLY_FILLED')

    def test_conflicting_duplicate_cannot_hide_report_change(self):
        changed = execution()
        changed['o']['L'] = '101'
        with self.assertRaises(bp.Reject):
            es.audit_demo_fills([execution(), changed])

    def test_missing_fills_and_unconverted_commissions_fail_closed(self):
        for event in (execution(total='.02'), execution()):
            if event['o']['z'] == '.01':
                event['o']['N'] = 'BNB'
            with self.assertRaises(bp.Reject):
                es.audit_demo_fills([event])


if __name__ == '__main__':
    unittest.main()
