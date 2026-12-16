"""Offline paper benchmark. Uses a temporary DB; never connects to an exchange.

Run on both revisions with --repo pointing at each checkout. Shared dispatch
models the pre-P3 executor; dedicated dispatch uses P3's actual worker method.
Pool blockage is deliberately synthetic, not a production latency forecast.
"""
import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import platform
import sys
import tempfile
import threading
import time
from types import SimpleNamespace


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--dispatch', choices=('shared', 'dedicated'), default='dedicated')
    parser.add_argument('--quotes', type=int, default=500)
    parser.add_argument('--blocked-pool-ms', type=float, default=100)
    parser.add_argument('--contention-samples', type=int, default=30)
    parser.add_argument('--recording', action='store_true')
    args = parser.parse_args()
    if args.quotes < 1 or args.contention_samples < 1 or args.blocked_pool_ms <= 0:
        parser.error('counts and blocked-pool-ms must be positive')
    return args


async def benchmark(args):
    from dataclasses import replace
    from config import PAPER_PORTFOLIO, PAPER_TRACKER
    from config.execution import ExecutionConfig
    from learning.store import LearningStore
    from learning.paper_trade_tracker import PaperTradeTracker
    from scanner.scalp_engine import ScalpSignal, ScalpRSISnapshot, ScalpTradePlan
    from scanner.scalp_execution import ScalpExecutionService, percentiles

    loop = asyncio.get_running_loop()
    loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
    with tempfile.TemporaryDirectory(prefix='paper-latency-') as directory:
        store = LearningStore(str(Path(directory) / 'paper.db'))
        tracker = PaperTradeTracker(store, PAPER_TRACKER,
            portfolio_config=replace(PAPER_PORTFOLIO, max_margin_per_trade_pct=100.0))
        stamp = int(time.time() * 1000)
        plan = ScalpTradePlan(side='LONG', entry=100, stop_loss=99, take_profit=101.5,
            risk_reward=1.5, basis='offline benchmark', entry_low=99.9, entry_high=100.1,
            take_profit_2=103)
        signal = ScalpSignal(symbol='BTC/USDT', tide='BULLISH', rsi=ScalpRSISnapshot(),
                             ripple_confirmed=True, trade_plan=plan)
        tracker.register_scalp_setups(exchange='binance', scalp_signals=[signal], now_ms=stamp)
        instance = ScalpExecutionService(store, SimpleNamespace(), tracker=tracker)
        tape = None
        if args.recording:
            from learning.execution.execution_tape import ExecutionTape
            tape = ExecutionTape(tracker, str(Path(directory) / 'tapes'),
                                 execution=ExecutionConfig(trading_mode='SCALP_ONLY'))
            tracker.execution_audit = tape

        async def dispatch(function, *params):
            if args.dispatch == 'dedicated':
                return await instance._execute(function, *params)
            return await asyncio.to_thread(function, *params)

        sequence = 0
        async def match():
            nonlocal sequence
            sequence += 1
            now = int(time.time() * 1000)
            quote = dict(contract='BTCUSDT', exchange='binance', bid=100, ask=100.01,
                         event_ms=now, received_ms=now, update_id=sequence, source='book_ws')
            start = time.perf_counter()
            sample = (await dispatch(instance._match_batch, [(quote, start)]))[0]
            return (time.perf_counter() - start) * 1000, sample

        try:
            await match()  # warm import/pool and open one funded paper position
            latency, matching, waits = [], [], []
            for _ in range(args.quotes):
                elapsed, sample = await match()
                latency.append(elapsed)
                matching.append(sample[2])
                if len(sample) > 7:
                    waits.append(sample[7])
            contention = []
            for _ in range(args.contention_samples):
                entered, release = threading.Event(), threading.Event()
                def block():
                    entered.set()
                    release.wait(args.blocked_pool_ms / 1000 + 5)
                busy = loop.run_in_executor(None, block)
                while not entered.is_set():
                    await asyncio.sleep(0)
                timer = loop.call_later(args.blocked_pool_ms / 1000, release.set)
                try:
                    elapsed, _ = await match()
                    contention.append(elapsed)
                finally:
                    release.set()
                    timer.cancel()
                    await busy
            with store._connect() as conn:
                statuses = [dict(row) for row in conn.execute('SELECT status,dca_count FROM paper_trades')]
            return {'version': (args.repo / 'VERSION.txt').read_text().strip(),
                    'python': platform.python_version(), 'platform': platform.system(),
                    'machine': platform.machine(), 'logical_cpus': os.cpu_count(),
                    'dispatch': args.dispatch, 'recording': args.recording,
                    'scenario': 'one active scalp position; one quote per dispatch; local temporary SQLite',
                    'uncontended_roundtrip_ms': percentiles(latency),
                    'matching_ms': percentiles(matching), 'db_wait_ms': percentiles(waits),
                    'synthetic_default_pool_block_ms': args.blocked_pool_ms,
                    'contended_roundtrip_ms': percentiles(contention),
                    'final_paper_states': statuses,
                    'limitations': 'No exchange/network, production database, real AI/training load or profitability measurement.'}
        finally:
            if tape is not None:
                tape.close()
                tracker.execution_audit = None
            if hasattr(instance, '_shutdown_executor'):
                instance._shutdown_executor()


if __name__ == '__main__':
    args = arguments()
    sys.path.insert(0, str(args.repo.resolve()))
    print(json.dumps(asyncio.run(benchmark(args)), indent=2, allow_nan=False))
