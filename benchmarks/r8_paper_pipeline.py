"""R8: offline benchmark of the paper quote path and the portfolio snapshot.

Temporary SQLite only; never connects to an exchange, never uses keys or the
operational database. Each run replays a deterministic synthetic stream: setups
registered through ``register_replay_setup`` (captured rules and depth) and
quotes matched through ``update_with_live_prices``, with ``snapshot`` after every
event, as the funded replay does.

Measures, per event: quote-path and snapshot latency (p50/p95/p99), throughput,
SQLite statements and connections, peak RSS of the run's own process. Then checks
that money, positions, peaks and decisions are the same after reopening the
database (restart) and after recomputing the whole stream into a new database.

    python benchmarks/r8_paper_pipeline.py --events 1000 10000 100000
    python benchmarks/r8_paper_pipeline.py --events 10000 --profile 25
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import random
import subprocess
import sys
import tempfile
import time

STAMP = 1_900_000_000_000
RULES = dict(source='benchmark_fixture', event_ms=0, received_ms=0, effective_at_ms=0,
             quantity_step=.001, min_quantity=.001, price_tick=.001, contract_size=1, min_notional=5)


def arguments():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--repo', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--events', type=int, nargs='+', default=[1000, 10000, 100000])
    parser.add_argument('--symbols', type=int, default=20)
    parser.add_argument('--setup-every', type=int, default=25)
    parser.add_argument('--seed', type=int, default=8)
    parser.add_argument('--profile', type=int, default=0, help='print the top N functions by cumulative time')
    parser.add_argument('--reuse-connections', action='store_true',
                        help='LearningStore(reuse_connections=True), R8 sqlite-reuse-v1')
    parser.add_argument('--no-recompute', action='store_true', help='skip the second full run')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--one', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if min(args.events) < 1 or args.symbols < 1 or args.setup_every < 2:
        parser.error('counts must be positive')
    return args


def stream(count, symbols, setup_every, seed):
    """Deterministic events: a setup every ``setup_every`` events, quotes otherwise."""
    rng = random.Random(seed)
    names = [f'S{index:03d}/USDT' for index in range(symbols)]
    prices = {name: 100.0 for name in names}
    for index in range(count):
        received = STAMP + index * 50  # every symbol quoted about once a second
        if index % setup_every == 0:
            name = names[(index // setup_every) % symbols]
            side = 'LONG' if (index // setup_every) % 2 == 0 else 'SHORT'
            price = round(prices[name], 3)
            sign = 1 if side == 'LONG' else -1
            yield {'kind': 'setup', 'received_ms': received, 'event_ms': received, 'symbol': name,
                   'exchange': 'binance', 'confirmed': True,
                   'plan': {'side': side, 'entry': price, 'stop_loss': round(price - .8 * sign, 3),
                            'take_profit': round(price + 1.2 * sign, 3), 'take_profit_2': round(price + 2.4 * sign, 3),
                            'risk_reward': 1.5, 'entry_low': round(price - .5, 3), 'entry_high': round(price + .5, 3)},
                   'metadata': {'observed_at_ms': received, 'source': 'benchmark_fixture', 'max_leverage': 20,
                                # capital-eligibility-v4: the rule names its own contract.
                                'execution_rules': dict(RULES, exchange='binance', symbol=name), 'spread_bps': 1,
                                'bid_depth_notional': 1_000_000, 'ask_depth_notional': 1_000_000,
                                'funding_rate': 0, 'funding_interval_hours': 8}}
        else:
            name = names[index % symbols]
            prices[name] = max(50.0, prices[name] + rng.gauss(0, .2))
            price = round(prices[name], 3)
            yield {'kind': 'quote', 'received_ms': received, 'event_ms': received, 'symbol': name,
                   'exchange': 'binance', 'source': 'book_ws', 'bid': price, 'ask': round(price + .001, 3),
                   'bid_qty': 100_000, 'ask_qty': 100_000, 'update_id': index}


def percentiles(values):
    if not values:
        return {'count': 0, 'p50': None, 'p95': None, 'p99': None, 'max': None}
    ordered = sorted(values)

    def at(q):
        return round(ordered[min(len(ordered) - 1, int(q * len(ordered)))], 4)
    return {'count': len(ordered), 'p50': at(.50), 'p95': at(.95), 'p99': at(.99), 'max': round(ordered[-1], 4)}


class Counter:
    """Counts SQLite connections and statements opened by the code under test."""

    def __init__(self):
        import sqlite3
        self.connections = self.statements = 0
        self.by_kind = {}
        self._module, self._original = sqlite3, sqlite3.connect
        original = sqlite3.connect

        def connect(*args, **kwargs):
            conn = original(*args, **kwargs)
            self.connections += 1
            conn.set_trace_callback(self.trace)
            return conn
        sqlite3.connect = connect

    def restore(self):
        self._module.connect = self._original

    def trace(self, statement):
        self.statements += 1
        word = statement.lstrip().split(None, 1)[0].upper() if statement.strip() else '?'
        self.by_kind[word] = self.by_kind.get(word, 0) + 1


def state(store, tracker, as_of_ms):
    """Money, positions, peaks and decisions, as a hash plus the headline figures."""
    from learning.portfolio.reporting import snapshot
    snap = snapshot(tracker.portfolio, now_ms=as_of_ms)
    with store._connect() as conn:
        tables = {}
        for table, order in (('paper_portfolio_positions', 'paper_trade_id'), ('paper_trades', 'paper_trade_id'),
                             ('paper_account_ledger', 'entry_id'), ('paper_equity_peaks', 'observed_at_ms')):
            rows = conn.execute(f'SELECT * FROM {table} ORDER BY {order}').fetchall()
            drop = {'created_at_ms', 'updated_at_ms', 'last_checked_ms'}
            tables[table] = [{key: row[key] for key in row.keys() if key not in drop} for row in rows]
        decisions = dict(conn.execute('''SELECT allocation_status, COUNT(*) FROM paper_portfolio_positions
                                         GROUP BY allocation_status ORDER BY 1''').fetchall())
    headline = {key: snap.get(key) for key in ('realized_balance_usdt', 'equity_usdt', 'reserved_margin_usdt',
                                               'peak_balance_usdt', 'open_positions', 'closed_positions')}
    digest = hashlib.sha256(json.dumps(tables, sort_keys=True, default=str).encode()).hexdigest()
    return {'hash': digest, 'headline': headline, 'decisions': decisions}


def run_once(args, count, directory, measure):
    from learning.research.economic_portfolio import CONFIGS
    from learning.paper_trade_tracker import PaperTradeTracker
    from learning.store import LearningStore
    from learning.scalp_replay import register_replay_setup
    from learning.tracking.live_matching import update_with_live_prices
    from learning.portfolio.reporting import snapshot
    from dataclasses import replace

    counter = Counter() if measure else None
    learning = replace(CONFIGS['learning'], database_path=str(Path(directory) / 'ledger.db'))
    portfolio = replace(CONFIGS['portfolio'], initial_balance_usdt=100.0, max_margin_per_trade_pct=20.0)
    # Older revisions have no reuse option; they are measured with plain connections.
    store = (LearningStore(learning.database_path, reuse_connections=True)
             if getattr(args, 'reuse_connections', False) else LearningStore(learning.database_path))
    tracker = PaperTradeTracker(store, CONFIGS['tracker'], CONFIGS['policy'], learning, portfolio)
    quote_ms, snapshot_ms, event_ms, setup_ms = [], [], [], []
    before = (counter.statements, counter.connections) if measure else (0, 0)
    started = time.perf_counter()
    clock = STAMP
    for event in stream(count, args.symbols, args.setup_every, args.seed):
        clock = event['received_ms']
        tick = time.perf_counter()
        if event['kind'] == 'setup':
            register_replay_setup(tracker, event)
            setup_ms.append((time.perf_counter() - tick) * 1000)
        else:
            update_with_live_prices(tracker, {event['symbol']: event}, now_ms=clock,
                                    execution_config=CONFIGS['execution'])
            quote_ms.append((time.perf_counter() - tick) * 1000)
        mark = time.perf_counter()
        snapshot(tracker.portfolio, now_ms=clock)
        snapshot_ms.append((time.perf_counter() - mark) * 1000)
        event_ms.append((time.perf_counter() - tick) * 1000)
    elapsed = time.perf_counter() - started
    if measure:
        counter.restore()
        statements = counter.statements - before[0]
        connections = counter.connections - before[1]
        by_kind = dict(sorted(counter.by_kind.items(), key=lambda item: -item[1])[:6])
    result = {'state': state(store, tracker, clock), 'as_of_ms': clock}
    if measure:
        result.update({
            'events': count, 'seconds': round(elapsed, 3), 'events_per_second': round(count / elapsed, 1),
            'event_ms': percentiles(event_ms), 'quote_path_ms': percentiles(quote_ms),
            'snapshot_ms': percentiles(snapshot_ms), 'setup_ms': percentiles(setup_ms),
            'sqlite': {'statements': statements, 'statements_per_event': round(statements / count, 2),
                       'connections': connections, 'connections_per_event': round(connections / count, 2),
                       'by_kind': by_kind},
        })
    return result, store


def one(args, count):
    sys.path.insert(0, str(args.repo))
    os.chdir(args.repo)
    import resource
    with tempfile.TemporaryDirectory(prefix='r8-') as directory:
        (Path(directory) / 'a').mkdir()
        if args.profile:
            import cProfile
            import io
            import pstats
            profiler = cProfile.Profile()
            profiler.enable()
            first, store = run_once(args, count, Path(directory) / 'a', True)
            profiler.disable()
            text = io.StringIO()
            pstats.Stats(profiler, stream=text).sort_stats('cumulative').print_stats(args.profile)
            first['profile'] = text.getvalue()
        else:
            first, store = run_once(args, count, Path(directory) / 'a', True)
        first['peak_rss_mb'] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)
        # Restart: a new tracker on the same database, read at the same clock.
        from learning.research.economic_portfolio import CONFIGS
        from learning.paper_trade_tracker import PaperTradeTracker
        from learning.store import LearningStore
        from dataclasses import replace
        learning = replace(CONFIGS['learning'], database_path=store.database_path)
        portfolio = replace(CONFIGS['portfolio'], initial_balance_usdt=100.0, max_margin_per_trade_pct=20.0)
        getattr(store, 'close', lambda: None)()
        # The reopened tracker always uses plain connections, as a restarted process would.
        reopened = PaperTradeTracker(LearningStore(store.database_path), CONFIGS['tracker'], CONFIGS['policy'],
                                     learning, portfolio)
        after_restart = state(reopened.store, reopened, first['as_of_ms'])
        first['restart_matches'] = after_restart == first['state']
        if not args.no_recompute:
            (Path(directory) / 'b').mkdir()
            second, again = run_once(args, count, Path(directory) / 'b', False)
            getattr(again, 'close', lambda: None)()
            first['recompute_matches'] = second['state'] == first['state']
    return first


def main():
    args = arguments()
    args.repo = args.repo.resolve()
    if args.one:
        print(json.dumps(one(args, args.events[0]), default=str))
        return
    results = []
    for count in args.events:
        # A fresh process per size, so peak RSS belongs to that size alone.
        command = [sys.executable, str(Path(__file__).resolve()), '--one', '--repo', str(args.repo),
                   '--events', str(count), '--symbols', str(args.symbols), '--setup-every',
                   str(args.setup_every), '--seed', str(args.seed), '--profile', str(args.profile)]
        if args.no_recompute:
            command.append('--no-recompute')
        if args.reuse_connections:
            command.append('--reuse-connections')
        done = subprocess.run(command, check=True, capture_output=True, text=True)
        item = json.loads(done.stdout.strip().splitlines()[-1])
        if item.get('profile'):
            print(item.pop('profile'), file=sys.stderr)
        results.append(item)
        print(json.dumps({key: item[key] for key in ('events', 'events_per_second', 'event_ms', 'snapshot_ms',
                                                    'quote_path_ms', 'peak_rss_mb', 'restart_matches')
                          if key in item}, default=str), file=sys.stderr)
    report = {'benchmark': 'r8-paper-pipeline-v1', 'python': platform.python_version(),
              'platform': platform.system(), 'machine': platform.machine(), 'cpus': os.cpu_count(),
              'reuse_connections': args.reuse_connections, 'symbols': args.symbols, 'setup_every': args.setup_every, 'seed': args.seed, 'runs': results}
    text = json.dumps(report, indent=1, default=str)
    if args.output:
        args.output.write_text(text + '\n')
    print(text)


if __name__ == '__main__':
    main()
