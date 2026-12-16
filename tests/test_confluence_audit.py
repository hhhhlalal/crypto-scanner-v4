import hashlib
import json
import math
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from config import TIMEFRAMES
from learning.evaluation.confluence_audit import audit_confluence
from learning.storage.data_quality import timeframe_to_milliseconds


ROOT = Path(__file__).resolve().parents[1]
END = 1756684800000  # Fixed past UTC day boundary; synthetic fixtures only.
SCHEMA = '''CREATE TABLE bars (
    exchange TEXT, symbol TEXT, timeframe TEXT, event_time_ms INTEGER,
    open REAL, high REAL, low REAL, close REAL, volume REAL, ingested_at_ms INTEGER,
    PRIMARY KEY(exchange,symbol,timeframe,event_time_ms))'''


def add_fixture(path, exchange='test', symbol='TEST/USDT'):
    # The connection context commits/rolls back; closing releases the DB handle.
    with closing(sqlite3.connect(path)) as connection, connection:
        for timeframe in TIMEFRAMES.timeframes:
            interval = timeframe_to_milliseconds(timeframe)
            rows = []
            for i in range(250):
                close = 100 + i * .08 + 2 * math.sin(i / 6)
                opening = close - .3 * math.sin(i / 4)
                rows.append((exchange, symbol, timeframe, END - (250-i) * interval,
                             opening, max(opening, close) + .6, min(opening, close) - .6,
                             close, 100 + 20 * math.sin(i / 5), END + 1000))
            connection.executemany('INSERT INTO bars VALUES (?,?,?,?,?,?,?,?,?,?)', rows)


class ConfluenceAuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'learning.db'
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute(SCHEMA)

    def test_fixture_and_audit_close_connections_without_garbage_collection(self):
        real_connect = sqlite3.connect
        opened = []

        def tracked_connect(*args, **kwargs):
            connection = real_connect(*args, **kwargs)
            # Keep strong references: cleanup must not depend on GC timing/OS.
            opened.append(connection)
            self.addCleanup(connection.close)
            return connection

        with patch('sqlite3.connect', side_effect=tracked_connect):
            add_fixture(self.path)
            report = audit_confluence(str(self.path), as_of_ms=END, max_samples=1)
        self.assertEqual(report['status'], 'descriptive_only')
        self.assertGreaterEqual(len(opened), 2)  # Fixture writer and audit reader.
        for connection in opened:
            with self.assertRaises(sqlite3.ProgrammingError):
                connection.execute('SELECT 1')

    def test_real_ta_replay_is_bounded_read_only_and_conserves_base_scores(self):
        add_fixture(self.path)
        before = hashlib.sha256(self.path.read_bytes()).hexdigest()
        report = audit_confluence(str(self.path), as_of_ms=END, max_samples=3, stride=1)
        self.assertEqual(report['status'], 'descriptive_only')
        self.assertEqual(report['summary']['samples'], 3)
        self.assertEqual(report['threshold_review']['status'], 'manual_review_required')
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(), before)
        for row in report['rows']:
            self.assertEqual(row['legacy']['total_score'], row['family']['total_score'])
            for tf, detail in row['per_timeframe'].items():
                self.assertLessEqual(detail['last_closed_bar_open_ms'] + timeframe_to_milliseconds(tf), row['signal_time_ms'])
        for mode in ('legacy', 'family'):
            self.assertEqual(sum(g['count'] for g in report['summary']['grades'][mode].values()), 3)
        json.dumps(report, allow_nan=False)

    def test_future_extreme_bars_cannot_change_an_as_of_comparison(self):
        add_fixture(self.path)
        before = audit_confluence(str(self.path), as_of_ms=END, max_samples=2, stride=1)
        with closing(sqlite3.connect(self.path)) as connection, connection:
            for tf in TIMEFRAMES.timeframes:
                for index in range(4):
                    connection.execute('INSERT INTO bars VALUES (?,?,?,?,?,?,?,?,?,?)', (
                        'test', 'TEST/USDT', tf, END + index * timeframe_to_milliseconds(tf),
                        999999, 1000000, .01, .02, 1e15, END + 999999,
                    ))
        after = audit_confluence(str(self.path), as_of_ms=END, max_samples=2, stride=1)
        self.assertEqual(before, after)

    def test_exchanges_stay_separate_and_share_one_global_budget(self):
        add_fixture(self.path, exchange='venue-a')
        add_fixture(self.path, exchange='venue-b')
        report = audit_confluence(str(self.path), as_of_ms=END, max_samples=5, stride=1)
        self.assertEqual(report['summary']['samples'], 5)
        self.assertEqual({row['exchange'] for row in report['rows']}, {'venue-a', 'venue-b'})
        self.assertEqual(sorted(row['samples'] for row in report['per_series']), [2, 3])
        selected = audit_confluence(str(self.path), exchange='venue-a', as_of_ms=END, max_samples=1)
        self.assertEqual({row['exchange'] for row in selected['rows']}, {'venue-a'})

    def test_empty_missing_warmup_and_gapped_data_cannot_claim_evidence(self):
        empty = audit_confluence(str(self.path), as_of_ms=END)
        self.assertEqual(empty['status'], 'insufficient_data')
        self.assertIsNone(empty['summary']['grades']['family']['A']['fraction'])
        add_fixture(self.path)
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute('DELETE FROM bars WHERE timeframe=?', ('1d',))
        missing = audit_confluence(str(self.path), as_of_ms=END, max_samples=1)
        self.assertEqual(missing['sampling']['insufficient_warmup_series'], 1)
        self.assertEqual(missing['summary']['samples'], 0)
        # Restore daily history, then create an interior hourly hole in every sampled window.
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute('DELETE FROM bars')
        add_fixture(self.path)
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute('DELETE FROM bars WHERE timeframe=? AND event_time_ms=?', ('1h', END-100*3600000))
        gapped = audit_confluence(str(self.path), as_of_ms=END, max_samples=2)
        self.assertEqual(gapped['summary']['samples'], 0)
        self.assertEqual(gapped['skipped_windows']['invalid_or_gapped_window'], 2)
        self.assertEqual(gapped['threshold_review']['status'], 'blocked_no_evaluable_samples')

    def test_cli_does_not_initialize_store_and_cannot_overwrite_input_database(self):
        output = Path(self.tmp.name) / 'audit.json'
        prefix = [sys.executable, str(ROOT/'learning_cli.py'), 'confluence-audit', '--db', str(self.path)]
        completed = subprocess.run(prefix + ['--output', str(output)], cwd=self.tmp.name,
                                   capture_output=True, text=True, encoding='utf-8', timeout=30)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(output.read_text(encoding='utf-8'))['status'], 'insufficient_data')
        with closing(sqlite3.connect(self.path)) as connection, connection:
            self.assertEqual(connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall(), [('bars',)])
        self.assertFalse((Path(self.tmp.name)/'data').exists())
        before = self.path.read_bytes()
        blocked = subprocess.run(prefix + ['--output', str(self.path)], cwd=self.tmp.name,
                                 capture_output=True, text=True, encoding='utf-8', timeout=30)
        self.assertEqual(blocked.returncode, 2)
        self.assertEqual(self.path.read_bytes(), before)

    def test_invalid_limits_and_absent_database_fail_without_creating_files(self):
        for limit, stride in ((0, 1), (2001, 1), (1, 0)):
            with self.subTest(limit=limit, stride=stride), self.assertRaises(ValueError):
                audit_confluence(str(self.path), max_samples=limit, stride=stride)
        missing = self.path.parent / 'missing.db'
        with self.assertRaises(FileNotFoundError):
            audit_confluence(str(missing))
        self.assertFalse(missing.exists())


if __name__ == '__main__':
    unittest.main()
