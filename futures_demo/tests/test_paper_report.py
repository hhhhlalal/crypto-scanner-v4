"""Offline report fixtures. No market samples or store mutations."""
from contextlib import redirect_stderr, redirect_stdout
from decimal import Decimal as D
from hashlib import sha256
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from futures_demo import execution_study as es, paper_lifecycle as pl
from futures_demo.scanner_recorder import CONTRACT_HASH
from futures_demo.tests.test_paper_lifecycle import manifest, partial_be, proof, quote, run, settlement


def offset_events(events, offset, ident):
    for event in events:
        for field in ('received_ms','event_ms','created_ms','expires_ms','update_id'):
            if field in event:
                event[field] += offset
        if event['type'] == 'setup':
            event['id'] = ident
            event['original_plan'] = {'take_profit_2': 110}
            for bar in event['bars']:
                bar['event_time_ms'] += offset
    return events


class PaperReportTests(unittest.TestCase):
    def cli(self, path, evidence=None):
        arguments = ['execution_study','paper-replay','--events',str(path)]
        if evidence is not None:
            funding = path.parent/'funding.json'
            funding.write_text(json.dumps(evidence))
            arguments += ['--funding', str(funding)]
        with patch.object(sys,'argv',arguments),redirect_stdout(io.StringIO()) as out:
            es.main()
        return json.loads(out.getvalue())['trade_report']

    def test_latest_ten_on_real_lifecycle_fixture_including_losing_break_even(self):
        events, windows = [], []
        for i in range(11):
            offset = i * 10000
            rows = [settlement(offset+2200,rate='.01')] if i == 10 else []
            events.extend(offset_events(partial_be(),offset,str(i)))
            windows.extend(proof(rows,start=offset+2000,end=offset+7000,
                                 received=offset+7000)['windows'])
        funding = dict(proof(),windows=windows)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'fixture.jsonl'
            path.write_text(''.join(json.dumps(e)+'\n' for e in [manifest(),*events]))
            summary = self.cli(path,funding)
        self.assertEqual(summary['source_kind'],'synthetic_fixture')
        self.assertEqual(summary['evaluable_closed'],11)
        self.assertEqual(summary['fill_rate'],dict(observed_paper_entries=11,recorded_setups=11,ratio='1'))
        self.assertEqual(D(summary['portfolio_return_pct']),D(summary['portfolio_net_pnl_usdt']))
        recent = summary['latest_ten']
        self.assertEqual([t['setup_id'] for t in recent['trades']],list(map(str,range(10,0,-1))))
        self.assertEqual((recent['wins'],recent['losses'],recent['flats']), (9,1,0))
        self.assertEqual((recent['partial_tp'],recent['terminal_tp'],recent['partial_then_be']), (10,0,10))
        last = recent['trades'][0]
        self.assertEqual(last['terminal_reason'],'BREAKEVEN_AFTER_PARTIAL')
        self.assertEqual(last['break_even_stop'],last['paper_entry_price'])
        self.assertNotEqual(last['planned_entry_price'],last['paper_entry_price'])
        self.assertEqual(last['initial_stop'],'98')
        self.assertEqual(last['tp2_reference'],110)
        self.assertEqual(D(last['terminal_tp_target']),D(105))
        self.assertEqual(last['outcome'],'loss')
        gross_at_quotes = sum((D(leg['quote_price'])-D(last['entry_quote_price']))*D(leg['qty'])
                              for leg in last['exit_legs'])
        self.assertEqual(D(last['net_pnl_usdt']), gross_at_quotes - D(last['slip_and_tick_cost_usdt'])
            - D(last['fees_usdt']) - D(last['funding_cost_usdt']))

    def test_gaps_and_unknown_funding_remain_outside_outcomes_and_portfolio_return(self):
        for mode in ('gap','unknown_funding'):
            with self.subTest(mode=mode):
                events = partial_be() + offset_events(partial_be(),10000,'second')
                if mode == 'gap':
                    events.append(dict(type='capture_gap',symbol='ALL',received_ms=14000,
                                       start_ms=12200,end_ms=12400))
                result = run(events,proof())
                report = pl.closed_trade_report(result,manifest())
                self.assertEqual(report['evaluable_closed'],1)
                self.assertEqual(report['observed_entries_without_evaluable_close'],1)
                self.assertIsNone(report['portfolio_net_pnl_usdt'])
                self.assertIsNone(report['portfolio_return_pct'])
                self.assertEqual(report['latest_ten']['wins'],1)
                self.assertEqual(report['latest_ten']['losses']+report['latest_ten']['flats'],0)

        empty = pl.closed_trade_report(run([]),manifest())
        self.assertIsNone(empty['fill_rate']['ratio'])
        self.assertIsNone(empty['latest_ten']['net_pnl_usdt'])
        flat = run(partial_be(),proof())
        flat['setups'][0]['net_usdt'] = D(0)  # Report-only fixture for exact zero.
        flat['setups'][0]['setup']['original_plan'] = None
        self.assertEqual(pl.closed_trade_report(flat,manifest())['latest_ten']['flats'],1)

    def test_cli_refuses_unfinished_recorder_and_keeps_sources_separate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root/'arrival.jsonl'
            header = dict(type='dataset',partition='unassigned',contract_hash=CONTRACT_HASH,
                          provenance=pl.RECORDER_PROVENANCE)
            raw = (json.dumps(header)+'\n').encode()
            path.write_bytes(raw)
            digest = sha256(raw).hexdigest()
            (root/'receipt.json').write_text(json.dumps(dict(input_sha256=digest)))
            checkpoint = dict(format='bounded-forward-checkpoint-v1',contract_hash=CONTRACT_HASH,
                              arrival_bytes=len(raw),arrival_sha256=digest,final=False)
            (root/'forward_checkpoint.json').write_text(json.dumps(checkpoint))
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as refused:
                self.cli(path)
            self.assertEqual(refused.exception.code,2)
            checkpoint['final'] = True
            (root/'forward_checkpoint.json').write_text(json.dumps(checkpoint))
            summary = self.cli(path)
            self.assertEqual(summary['source_kind'],'finalized_demo_quote_paper')
            self.assertIsNone(summary['portfolio_return_pct'])
            # A historical baseline report uses another schema and has no tape.
            path.write_text(json.dumps(dict(protocol={'version':'history-baseline-proxy-v1'})))
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                self.cli(path)
