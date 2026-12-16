import json
import sqlite3
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from config.execution import ExecutionConfig
from learning.execution.execution_tape import ExecutionTape, replay_tape
from learning.paper_trade_tracker import PaperTradeTracker
from learning.store import LearningStore
from scanner.scalp_engine import ScalpRSISnapshot, ScalpSignal, ScalpTradePlan


class ExecutionTapeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.tracker = PaperTradeTracker(LearningStore(str(self.root/'live.db')))
        self.tape = ExecutionTape(self.tracker, self.root/'tapes', execution=ExecutionConfig(trading_mode='SCALP_ONLY'))
        self.tracker.execution_audit = self.tape
        self.addCleanup(self.tape.close)
        self.stamp = 1900000000000

    def setup_trade(self):
        signal = ScalpSignal(symbol='BTC/USDT', tide='BULLISH', rsi=ScalpRSISnapshot(),
            ripple_confirmed=True, trade_plan=ScalpTradePlan(side='LONG', entry=100,
            entry_low=99.9, entry_high=100.1, stop_loss=99, take_profit=101.5,
            take_profit_2=103, risk_reward=1.5, basis='test'))
        self.tracker.register_scalp_setups(exchange='binance', scalp_signals=[signal], now_ms=self.stamp)

    def tick(self, price, offset):
        return self.tracker.update_with_live_prices({'BTC/USDT': {'bid': price, 'ask': price+.01,
            'event_ms': self.stamp+offset, 'received_ms': self.stamp+offset,
            'update_id': offset, 'exchange': 'binance'}}, now_ms=self.stamp+offset)

    def test_checkpoint_new_setup_partial_exit_and_repeat_replay(self):
        self.setup_trade()
        self.assertEqual(self.tick(100, 1)['filled'], 1)
        self.tick(101.6, 2)
        self.tick(101.7, 3)
        self.assertEqual(self.tick(103.1, 4)['exited'], 1)
        self.assertIsNone(self.tape.error)
        self.tape.close()
        a = replay_tape(self.tape.path, self.root/'a.db')
        b = replay_tape(self.tape.path, self.root/'b.db')
        self.assertTrue(a['verified'], a)
        self.assertEqual(a, b)
        self.assertEqual(a['steps'], 4)

    def test_corruption_and_unclean_shutdown_refuse_certification(self):
        self.setup_trade()
        self.tick(100, 1)
        with self.assertRaisesRegex(ValueError, 'Incomplete recording'):
            replay_tape(self.tape.path, self.root/'a.db')
        self.tape.close()
        p = self.tape.path/'events.jsonl'
        rows = p.read_text().splitlines()
        row = json.loads(rows[1])
        row['payload']['now_ms'] += 1
        rows[1] = json.dumps(row)
        p.write_text('\n'.join(rows)+'\n')
        with self.assertRaisesRegex(ValueError, 'integrity'):
            replay_tape(self.tape.path, self.root/'a.db')
        self.assertFalse((self.root/'a.db').exists())

    def test_recording_failure_blocks_entry_but_keeps_stop(self):
        self.setup_trade()
        self.tick(100, 1)
        with patch.object(self.tape, '_write', side_effect=OSError('disk full')):
            self.assertEqual(self.tick(98, 2)['exited'], 1)
        self.assertTrue(self.tape.status()['blocks_new_entries'])
        self.stamp += 10000
        self.setup_trade()
        self.assertEqual(self.tick(100, 1)['filled'], 0)

    def test_external_balance_change_reports_divergence(self):
        self.setup_trade()
        self.tick(100, 1)
        with self.tracker.store._connect() as conn:
            conn.execute('UPDATE paper_accounts SET realized_balance_usdt=42')
        self.tick(103.1, 2)
        self.tape.close()
        self.assertFalse(replay_tape(self.tape.path, self.root/'a.db')['verified'])

    def test_output_never_overwrites_existing_database(self):
        self.tape.close()
        with self.assertRaisesRegex(ValueError, 'must not exist'):
            replay_tape(self.tape.path, self.root/'live.db')

    def test_sqlite_handles_close_without_relying_on_garbage_collection(self):
        # Keep strong references so GC cannot mask a leaked handle on Linux.
        opened = []
        connect = sqlite3.connect

        def tracked_connect(*args, **kwargs):
            conn = connect(*args, **kwargs)
            opened.append(conn)
            return conn

        try:
            with patch('learning.execution.execution_tape.sqlite3.connect', side_effect=tracked_connect):
                tape = ExecutionTape(self.tracker, self.root/'handle-test',
                    execution=ExecutionConfig(trading_mode='SCALP_ONLY'))
                tape.close()
                self.assertTrue(replay_tape(tape.path, self.root/'handles.db')['verified'])
                # Constructor rejection after opening a checkpoint must close too.
                with self.assertRaisesRegex(ValueError, 'size budget'):
                    ExecutionTape(self.tracker, self.root/'small', max_bytes=1,
                        execution=ExecutionConfig(trading_mode='SCALP_ONLY'))
            self.assertGreater(len(opened), 3)
            for conn in opened:
                with self.assertRaisesRegex(sqlite3.ProgrammingError, 'closed database'):
                    conn.execute('SELECT 1')
        finally:
            for conn in opened:
                conn.close()

    def test_replay_uses_recorded_quote_ttl_instead_of_process_default(self):
        from learning.tracking.live_matching import update_with_live_prices
        self.tape.close()
        execution = ExecutionConfig(trading_mode='SCALP_ONLY', quote_max_age_ms=5000)
        self.tape = ExecutionTape(self.tracker, self.root/'tapes', execution=execution)
        self.addCleanup(self.tape.close)
        self.tracker.execution_audit = self.tape
        self.setup_trade()
        quote = {'bid': 100, 'ask': 100.01, 'event_ms': self.stamp+1,
                 'received_ms': self.stamp+3001, 'update_id': 1, 'exchange': 'binance'}
        result = update_with_live_prices(self.tracker, {'BTC/USDT': quote},
            now_ms=self.stamp+3001, execution_config=execution)
        self.assertEqual(result['filled'], 1)
        self.tape.close()
        self.assertTrue(replay_tape(self.tape.path, self.root/'ttl.db')['verified'])
