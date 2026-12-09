"""Final-tape coverage tests. All input and temporary stores are fixtures."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from futures_demo import paper_lifecycle as pl
from futures_demo.tests.test_paper_lifecycle import manifest, quote, setup, proof
from futures_demo.tests.test_label_import import write_fixture, records


def delayed_confirmation():
    signal = setup()
    signal['bars'][0]['close'] = 99.9
    candle = dict(type='candle', setup_id=signal['id'], received_ms=3000,
                  bar=dict(event_time_ms=2000, open=99.5, high=101, low=99,
                           close=100, volume=1))
    return [signal, quote(2100), candle, quote(3100), quote(3200, '106', '106.2')]


def gap(symbol, start, end, reported):
    return dict(type='capture_gap', symbol=symbol, start_ms=start, end_ms=end,
                received_ms=reported, reason='scanner_rest_timeout')


class SetupGapTests(unittest.TestCase):
    def test_gaps_at_three_stages_and_late_reports_hold_sole_slot(self):
        for symbol in ('ETHUSDT', 'ALL'):
            for start, end, fills in [(2150, 2600, 0), (3020, 3080, 0), (3130, 3170, 1)]:
                for reported in (end, 4500):
                    with self.subTest(symbol=symbol, start=start, reported=reported):
                        events = delayed_confirmation()
                        events.extend([gap(symbol, start, end, reported), setup('later', 'BTCUSDT', now=3700)])
                        events.sort(key=lambda e: e['received_ms'])  # construct fixture arrival order
                        result = pl.replay([manifest(), *events], funding=proof())
                        self.assertEqual([r['status'] for r in result['setups']], ['incomplete_quote_path', 'busy'])
                        metrics = result['metrics']
                        self.assertEqual((metrics['entry_proxies'], metrics['qualifying_closed']), (fills, 0))
                        self.assertIsNone(metrics['net_pnl_usdt'])

    def test_unrelated_and_subsequent_gap_preserve_baseline(self):
        events = delayed_confirmation()
        control = pl.replay([manifest(), *events], funding=proof())['metrics']
        self.assertEqual(control['qualifying_closed'], 1)
        for unrelated in [gap('BTCUSDT', 2150, 2600, 4000), gap('ALL', 3300, 3400, 4000),
                          dict(gap('ALL', 2150, 2600, 4000), setup_id='other')]:
            result = pl.replay([manifest(), *events, unrelated], funding=proof())
            self.assertEqual(result['metrics'], control)

    def test_invalid_report_and_out_of_order_arrival_rejected(self):
        for invalid in [gap('ALL', 2150, 2600, 2500), gap('ALL', 2600, 2150, 3300),
                        gap('BTCUSDT', 2150, 2600, 3000), gap('UNKNOWN', 2150, 2600, 3300)]:
            with self.assertRaises(pl.bp.Reject):
                pl.replay([manifest(), *delayed_confirmation(), invalid])

    def test_cli_replay_and_fixture_import_have_same_terminal_decision(self):
        for broken in [False, True]:
            with self.subTest(broken=broken), tempfile.TemporaryDirectory() as tmp:
                events = delayed_confirmation()
                if broken:
                    events.append(gap('ALL', 2150, 2600, 4000))
                session = write_fixture(Path(tmp) / 'session', events)
                state = Path(tmp) / 'fixture-store'
                funding = ['--funding', str(session / 'funding.json')]
                replay = subprocess.check_output([sys.executable, '-m', 'futures_demo.execution_study',
                    'paper-replay', '--events', str(session / 'arrival.jsonl'), *funding], text=True)
                metrics = json.loads(replay)['metrics']
                subprocess.run([sys.executable, 'learning_cli.py', 'demo-import-labels', '--import-labels',
                    '--mechanism-fixture', '--session', str(session), *funding, '--cohort-dir', str(state),
                    '--cohort-id', 'gap-fixture'], check=True, capture_output=True)
                row, = records(state)
                self.assertFalse(row['eligible'])
                self.assertEqual(row['valid_terminal'], not broken)
                self.assertEqual(metrics['entry_proxies'], int(not broken))
                self.assertEqual(metrics['closed_price_paths'], int(not broken))
                self.assertEqual(metrics['net_pnl_usdt'], None if broken else '2.30302842')
                self.assertEqual(row['net_usdt'], metrics['net_pnl_usdt'])
