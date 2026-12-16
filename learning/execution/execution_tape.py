"""Checkpoint + hash-chained matcher input/receipt tape, for offline verification.

Records accepted book quotes delivered to the matcher, not a complete exchange
feed. Replay detects unrecorded external portfolio/context changes as divergence.
It never silently overwrites evolved state to force an expected outcome.
"""
import argparse
from contextlib import closing
from dataclasses import asdict, replace
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time
import uuid

from app_version import APP_VERSION
from config import LEARNING, PAPER_PORTFOLIO, PAPER_TRACKER, TRADE_LIFECYCLE
from config.execution import EXECUTION, ExecutionConfig

FORMAT = 'execution-tape-v2'
TRADE_FIELDS = ('paper_trade_id', 'status', 'fill_time_ms', 'actual_entry_price',
                'partial_time_ms', 'partial_exit_price', 'active_stop', 'exit_time_ms',
                'exit_price', 'gross_r', 'cost_r', 'net_r', 'dca_count')
POSITION_FIELDS = ('paper_trade_id', 'allocation_status', 'quantity', 'entry_price',
                   'actual_risk_usdt', 'risk_budget_usdt', 'net_pnl_usdt',
                   'estimated_costs_usdt', 'total_risk_at_stop_usdt')


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def file_hash(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def ledger_state(tracker, ids):
    """Exclude wall-clock audit fields, retain economic values and lifecycle."""
    with tracker.store._connect() as conn:
        trades = [{k: r[k] for k in TRADE_FIELDS} for r in conn.execute(
            'SELECT * FROM paper_trades ORDER BY paper_trade_id') if r['paper_trade_id'] in ids]
        positions = [{k: r[k] for k in POSITION_FIELDS} for r in conn.execute(
            'SELECT * FROM paper_portfolio_positions WHERE account_id=? ORDER BY paper_trade_id',
            (tracker.portfolio.account_id,))]
        account = dict(conn.execute('SELECT * FROM paper_accounts WHERE account_id=?',
                                    (tracker.portfolio.account_id,)).fetchone())
        peaks = [dict(row) for row in conn.execute('SELECT observed_at_ms,equity_usdt FROM paper_equity_peaks WHERE account_id=? ORDER BY observed_at_ms', (tracker.portfolio.account_id,))]
    account = {k: v for k, v in account.items() if k not in ('created_at_ms', 'updated_at_ms')}
    return {'trades': trades, 'positions': positions, 'account': account, 'equity_peaks': peaks}


def state_digest(tracker, ids):
    return hashlib.sha256(encode(ledger_state(tracker, ids)).encode()).hexdigest()


class ExecutionTape:
    def __init__(self, tracker, root, *, max_bytes=512*1024*1024, execution=EXECUTION):
        if execution.trading_mode != 'SCALP_ONLY':
            raise ValueError('Execution recording requires SCALP_ONLY')
        self.tracker, self.max_bytes = tracker, max_bytes
        self.error, self.closed, self.steps = None, False, 0
        self.sequence, self.previous = 0, '0'*64
        tracker.portfolio.sync()
        self.path = Path(root) / (time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()) + '-' + uuid.uuid4().hex[:12])
        self.path.mkdir(parents=True, exist_ok=False)
        self.seed = self.path / 'seed.db'
        # A Connection's context manager commits/rolls back but does NOT close
        # the handle. Explicitly close before hashing or moving the checkpoint.
        with tracker.store._connect() as src, closing(sqlite3.connect(self.seed)) as dst:
            src.backup(dst)
        with closing(sqlite3.connect(self.seed)) as conn:
            self.known = {r[0] for r in conn.execute('SELECT paper_trade_id FROM paper_trades')}
            foreign = conn.execute("SELECT COUNT(*) FROM paper_trades WHERE strategy_type!='SCALP' AND status IN ('OPEN','PARTIAL_OPEN','WAIT_ENTRY','WAIT_CONFIRMATION','DATA_REPAIR_PENDING')").fetchone()[0]
        if foreign:
            raise ValueError('Recording requires a dedicated scalp account/database without active swing setups')
        self.size = self.seed.stat().st_size
        if self.size >= max_bytes:
            raise ValueError('Checkpoint exceeds recording size budget')
        self.manifest = {'format': FORMAT, 'app_version': APP_VERSION,
                         'created_ms': int(time.time()*1000), 'seed_sha256': file_hash(self.seed),
                         'scope': 'accepted_book_quotes_to_paper_matcher', 'complete_exchange_feed': False,
                         'config': {'tracker': asdict(tracker.config), 'policy': asdict(tracker.policy),
                                    'learning': asdict(tracker.learning_config),
                                    'portfolio': asdict(tracker.portfolio.config), 'execution': asdict(execution)}}
        manifest_text = encode(self.manifest)
        (self.path/'manifest.json').write_text(manifest_text, encoding='utf-8')
        self.size += len(manifest_text.encode())
        self.stream = (self.path/'events.jsonl').open('x', encoding='utf-8', newline='\n')
        try:
            self._write({'kind': 'start', 'manifest_sha256': hashlib.sha256(manifest_text.encode()).hexdigest()})
        except Exception:
            self.stream.close()
            raise

    def _write(self, payload):
        core = {'sequence': self.sequence, 'previous': self.previous, 'payload': payload}
        digest = hashlib.sha256(encode(core).encode()).hexdigest()
        line = encode({**core, 'sha256': digest}) + '\n'
        if self.size + len(line.encode()) > self.max_bytes:
            raise OSError('Recording size budget exhausted')
        self.stream.write(line)
        self.stream.flush()
        os.fsync(self.stream.fileno())
        self.size += len(line.encode())
        self.sequence += 1
        self.previous = digest

    def before_match(self, conn, trades, quotes, now_ms, allow_entries):
        if self.error or self.closed:
            return False
        try:
            new_rows = [dict(r) for r in trades if r['paper_trade_id'] not in self.known]
            self._write({'kind': 'input', 'now_ms': now_ms, 'quotes': quotes,
                         'new_setups': new_rows, 'allow_entries': bool(allow_entries)})
            self.known.update(r['paper_trade_id'] for r in new_rows)
            return allow_entries
        except (OSError, ValueError, TypeError) as exc:
            self.error = type(exc).__name__ + ': ' + str(exc)
            return False  # Recorder failure blocks new entries; exits still run.

    def after_match(self, result):
        if self.error or self.closed:
            return
        try:
            self._write({'kind': 'receipt', 'digest': state_digest(self.tracker, self.known),
                         'counts': {k: result[k] for k in ('filled', 'exited', 'rejected_quotes', 'blocked_entries')}})
            self.steps += 1
        except (OSError, ValueError, TypeError) as exc:
            self.error = type(exc).__name__ + ': ' + str(exc)

    def close(self):
        if self.closed:
            return
        try:
            if not self.error:
                self._write({'kind': 'end', 'steps': self.steps})
        except OSError as exc:
            self.error = str(exc)
        finally:
            self.closed = True
            self.stream.close()

    def status(self):
        return {'enabled': True, 'session': self.path.name, 'steps': self.steps,
                'bytes': self.size, 'max_bytes': self.max_bytes, 'error': self.error,
                'state': 'error' if self.error else ('closed' if self.closed else 'recording'),
                'blocks_new_entries': bool(self.error), 'complete_exchange_feed': False}


def read_tape(path):
    previous, sequence, ended = '0'*64, 0, False
    with (Path(path)/'events.jsonl').open(encoding='utf-8') as stream:
        for line in stream:
            if ended:
                raise ValueError('Events after tape footer')
            row = json.loads(line)
            core = {k: row[k] for k in ('sequence', 'previous', 'payload')}
            if row['sequence'] != sequence or row['previous'] != previous or row['sha256'] != hashlib.sha256(encode(core).encode()).hexdigest():
                raise ValueError('Tape integrity check failed')
            sequence += 1
            previous = row['sha256']
            ended = row['payload']['kind'] == 'end'
            yield row['payload']
    if not ended:
        raise ValueError('Incomplete recording: missing clean footer; cannot certify replay')


def replay_tape(session, database):
    from learning.paper_trade_tracker import PaperTradeTracker
    from learning.store import LearningStore
    from learning.tracking.live_matching import update_with_live_prices
    session, target = Path(session), Path(database)
    if target.exists():
        raise ValueError('Replay output database must not exist')
    manifest_text = (session/'manifest.json').read_text(encoding='utf-8')
    manifest = json.loads(manifest_text)
    if manifest['format'] != FORMAT or file_hash(session/'seed.db') != manifest['seed_sha256']:
        raise ValueError('Checkpoint integrity check failed')
    # Validate the entire chain before creating output. Stream twice to bound RAM.
    for _ in read_tape(session):
        pass
    cfg = manifest['config']
    execution = ExecutionConfig(**cfg['execution'])
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open('xb'):
        pass
    with closing(sqlite3.connect(session/'seed.db')) as src, closing(sqlite3.connect(target)) as dst:
        src.backup(dst)
    tracker = PaperTradeTracker(LearningStore(str(target)),
        replace(PAPER_TRACKER, **cfg['tracker']), replace(TRADE_LIFECYCLE, **cfg['policy']),
        replace(LEARNING, **cfg['learning']), replace(PAPER_PORTFOLIO, **cfg['portfolio']))
    with tracker.store._connect() as conn:
        known = {r[0] for r in conn.execute('SELECT paper_trade_id FROM paper_trades')}
        columns = {r[1] for r in conn.execute('PRAGMA table_info(paper_trades)')}
    steps, pending, result = 0, False, None
    for index, event in enumerate(read_tape(session)):
        kind = event['kind']
        if index == 0:
            if kind != 'start' or event['manifest_sha256'] != hashlib.sha256(manifest_text.encode()).hexdigest():
                raise ValueError('Manifest does not match tape')
            continue
        if kind == 'input' and not pending:
            with tracker.store._connect() as conn:
                for row in event['new_setups']:
                    if not set(row) <= columns or row['paper_trade_id'] in known:
                        raise ValueError('Invalid or repeated setup snapshot')
                    keys = list(row)
                    conn.execute('INSERT INTO paper_trades ('+','.join(keys)+') VALUES ('+','.join('?' for _ in keys)+')', [row[k] for k in keys])
                    known.add(row['paper_trade_id'])
            result = update_with_live_prices(tracker, event['quotes'], now_ms=event['now_ms'],
                       allow_entries=event['allow_entries'], execution_config=execution)
            pending = True
        elif kind == 'receipt' and pending:
            actual = state_digest(tracker, known)
            if actual != event['digest'] or any(result[k] != v for k, v in event['counts'].items()):
                return {'verified': False, 'reason': 'ledger_diverged', 'step': steps+1,
                        'expected_digest': event['digest'], 'actual_digest': actual,
                        'hint': 'Check external writers, context changes or code/config differences.'}
            steps += 1
            pending = False
        elif kind == 'end' and not pending and event['steps'] == steps:
            return {'verified': True, 'steps': steps, 'scope': manifest['scope'],
                    'complete_exchange_feed': False, 'paper_only': True}
        else:
            raise ValueError('Invalid input/receipt sequence')
    raise ValueError('Incomplete input/receipt sequence')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--session', required=True, help='Directory containing manifest, seed and events')
    parser.add_argument('--database', required=True, help='New output database')
    args = parser.parse_args()
    try:
        report = replay_tape(args.session, args.database)
    except (ValueError, OSError, KeyError, sqlite3.Error) as exc:
        parser.exit(2, f'Replay refused: {exc}\n')
    print(json.dumps(report, indent=2))
    if not report['verified']:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
