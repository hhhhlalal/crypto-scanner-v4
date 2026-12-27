"""Ordered bid/ask paper matching independent of scans, ML and display writes.

Uses Binance's public bookTicker route. Quotes are complete top-of-book
snapshots, not diff-depth updates; update IDs need not be contiguous.
"""
import asyncio
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import sqlite3
import sys
import time
import uuid

import aiohttp

from learning.capture import paper_observer

from config.execution import EXECUTION
from config.observability import TAPE
from learning.execution.quotes import executable_quote
from learning.execution.markout import MarkoutTracker, fill_from_transition
from market.live_prices import LivePriceService, now_ms
from utils.logger import get_logger

log = get_logger("scalp_execution")


def _database_busy(exc):
    code = getattr(exc, "sqlite_errorcode", None)
    if code is not None:
        return code & 0xff in (5, 6)  # SQLite BUSY and LOCKED primary result codes.
    # Python 3.10 does not expose SQLite result codes on exceptions.
    return sys.version_info < (3, 11) and str(exc).partition(":")[0].strip().lower() in (
        "database is locked", "database table is locked", "database schema is locked",
    )


def percentiles(values):
    values = sorted(values)
    if not values:
        return {"count": 0, "p50": None, "p95": None, "p99": None}
    return {"count": len(values), **{f"p{p}": round(values[min(len(values)-1, int((len(values)-1)*p/100))], 3) for p in (50, 95, 99)}}


class ScalpExecutionService(LivePriceService):
    stream_url = "wss://fstream.binance.com/public/stream"
    stream_suffix = "@bookTicker"

    def __init__(self, *args, tracker, **kwargs):
        super().__init__(*args, **kwargs)
        self.tracker = tracker
        self.queue = asyncio.Queue(maxsize=EXECUTION.queue_capacity)
        self.latest = {}
        self._study = [] if paper_observer.enabled() else None
        self._study_id = uuid.uuid4().hex if self._study is not None else None
        self._study_seq = 0
        self.timings = {key: deque(maxlen=2048) for key in (
            "receive_age_ms", "queue_ms", "matching_ms", "event_to_commit_ms", "db_wait_ms",
            "fill_event_to_commit_ms")}
        # markout-v1: price 1/5/30/60 s after each paper fill, in order direction.
        self.markouts = MarkoutTracker()
        self.markout_backlog = []
        self.markouts_written = self.markout_write_errors = 0
        self.enqueue_wait_ms = deque(maxlen=2048)
        self.queue_high_water = 0
        self._matching_executor = None
        self._last_metrics_saved = None
        self.processed = self.rejected = self.backpressure = 0
        self.blocked_entries = 0
        self.last_entry_block_reason = None
        self.last_error = None
        self.tape = None
        self.tape_error = None

    def _start_tape(self):
        if not TAPE.enabled:
            return
        from pathlib import Path
        from learning.execution.execution_tape import ExecutionTape
        try:
            root = TAPE.directory or str(Path(self.tracker.store.database_path).parent / 'execution_tapes')
            self.tape = ExecutionTape(self.tracker, root, max_bytes=TAPE.max_bytes)
            self.tracker.execution_audit = self.tape
        except (OSError, ValueError) as exc:
            self.tape_error = str(exc)
            log.error('Cannot start execution recording: %s', exc)

    async def accept(self, payload, source=None):
        row = payload.get("data", payload) if isinstance(payload, dict) else {}
        if not isinstance(row, dict) or row.get("e") != "bookTicker" or row.get("s") not in self.watched:
            return
        received = now_ms()
        quote = executable_quote({"bid": row.get("b"), "ask": row.get("a"),
                                  "event_ms": row.get("E"), "update_id": row.get("u"),
                                  "received_ms": received, "contract": row.get("s"),
                                  "bid_qty": row.get("B"), "ask_qty": row.get("A"),
                                  "source": "book_ws", "exchange": self.exchange}, received,
                                 replace(EXECUTION, quote_max_age_ms=max(EXECUTION.quote_max_age_ms, EXECUTION.exit_quote_max_age_ms)))
        if quote is None:
            self.rejected += 1
            return
        key = quote["contract"]
        previous = self.latest.get(key)
        if previous and (quote["event_ms"] < previous["event_ms"] or
                         quote["update_id"] <= previous["update_id"]):
            self.rejected += 1
            return
        # Bind queued books to the socket that actually observed them.
        quote["_stream_epoch"] = self.stream_epoch
        self.latest[key] = quote
        self.last_ws_ms = received
        if self.queue.full():
            self.backpressure += 1
        # Await capacity instead of coalescing prices and losing TP/SL touches.
        enqueued = time.perf_counter()
        await self.queue.put((quote, enqueued))
        self.enqueue_wait_ms.append((time.perf_counter() - enqueued) * 1000)
        self.queue_high_water = max(self.queue_high_water, self.queue.qsize())

    async def _execute(self, function, *args):
        # Never queue matching behind scanner/ML/display work in the default pool.
        if self._matching_executor is None:
            self._matching_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='paper-execution')
        future = asyncio.get_running_loop().run_in_executor(self._matching_executor, function, *args)
        try:
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            # Cancelling an asyncio future does not stop a running SQLite writer.
            # Finish it before closing the tape or reporting shutdown complete.
            await asyncio.shield(future)
            raise

    def _shutdown_executor(self):
        if self._matching_executor is not None:
            self._matching_executor.shutdown(wait=False)
            self._matching_executor = None

    def _match_batch(self, batch):
        samples = []
        stream_ms = None
        for quote, enqueued in batch:
            start = time.perf_counter()
            epoch = quote.get("_stream_epoch", self.stream_epoch)
            if epoch != self.stream_epoch:
                # A new socket may be healthy before its predecessor's backlog
                # drains. Do not use old books for fills, exits or markouts.
                samples.append((quote["received_ms"] - quote["event_ms"], (start-enqueued)*1000,
                                0., now_ms()-quote["event_ms"], 1, 0, None, 0., False))
                continue
            from learning.tracking.live_matching import update_with_live_prices
            result = update_with_live_prices(
                self.tracker, {quote["contract"]: quote}, allow_entries=self.tape_error is None,
                stream_current=lambda expected=epoch: self.stream_epoch == expected)
            samples.append((quote["received_ms"] - quote["event_ms"],
                            (start-enqueued)*1000, (time.perf_counter()-start)*1000,
                            now_ms()-quote["event_ms"], result["rejected_quotes"], result["blocked_entries"],
                            result["entry_blocks"][-1]["reason"] if result["entry_blocks"] else None,
                            result.get('db_wait_ms', 0.0), bool(result["filled"] or result["exited"])))
            if result.get("obsolete_stream"):
                continue
            self.markout_backlog.extend(self.markouts.observe(quote["contract"], quote))
            stream_ms = max(stream_ms or 0, int(quote["event_ms"]))
            for transition in result.get("transitions") or ():
                self.markouts.register(fill_from_transition(transition))
        # Expire on the stream's own clock, so a queued quote is never counted missing.
        if stream_ms is not None:
            self.markout_backlog.extend(self.markouts.expire(stream_ms))
        self._store_markouts()
        return samples

    def _store_markouts(self):
        """Ghi markout trong luồng khớp; lỗi ghi không chặn khớp lệnh, thử lại lần sau."""
        if not self.markout_backlog:
            return
        from learning.execution.markout import store
        try:
            with self.tracker.store._connect() as conn:
                self.markouts_written += store(conn, self.markout_backlog)
            self.markout_backlog = []
        except sqlite3.Error:
            self.markout_write_errors += 1
            self.markout_backlog = self.markout_backlog[-8192:]

    async def consume(self, stop):
        while not stop.is_set() or not self.queue.empty():
            try:
                first = await asyncio.wait_for(self.queue.get(), timeout=0.25)
            except asyncio.TimeoutError:
                continue
            batch = [first]
            while len(batch) < EXECUTION.batch_size and not self.queue.empty():
                batch.append(self.queue.get_nowait())
            try:
                for age, queued, matching, total, rejected, blocked, reason, db_wait, fill in await self._execute(self._match_batch, batch):
                    for key, value in zip(self.timings, (age, queued, matching, total, db_wait)):
                        self.timings[key].append(value)
                    if self._study is not None:
                        self._study.append((time.time_ns()//1_000_000, queued, matching, db_wait))
                        if len(self._study) >= 2048:
                            self._publish_study()
                    if fill:
                        self.timings["fill_event_to_commit_ms"].append(total)
                    self.processed += 1
                    self.rejected += rejected
                    self.blocked_entries += blocked
                    if reason:
                        self.last_entry_block_reason = reason
                self.last_error = None
            except Exception as exc:
                self.last_error = type(exc).__name__
                if self.tape is not None:
                    self.tape.error = 'Execution batch failed: ' + self.last_error
                log.exception("Paper execution batch failed")
                # Entry must stop on a processing failure. Persisted trade state
                # is idempotent; the next restart/replay can reconcile it.
                stop.set()
                raise
            finally:
                for _ in batch:
                    self.queue.task_done()

    def metrics(self):
        return {"source": "book_ws", "processed": self.processed, "rejected": self.rejected,
                "blocked_entries": self.blocked_entries, "last_entry_block_reason": self.last_entry_block_reason,
                "queue_size": self.queue.qsize(), "queue_capacity": self.queue.maxsize,
                "queue_high_water": self.queue_high_water, "backpressure": self.backpressure,
                "enqueue_wait_ms": percentiles(self.enqueue_wait_ms),
                "last_error": self.last_error, "last_quote_ms": self.last_ws_ms,
                "reconnects": self.reconnects, "last_disconnect_ms": self.last_disconnect_ms,
                "last_disconnect_phase": self.last_disconnect_phase,
                "recording": self.tape.status() if self.tape else {
                    "enabled": TAPE.enabled, "state": "error" if self.tape_error else "disabled",
                    "error": self.tape_error, "blocks_new_entries": bool(self.tape_error)},
                "timings": {key: percentiles(values) for key, values in self.timings.items()},
                "markouts": {"pending": len(self.markouts.pending), "written": self.markouts_written,
                             "dropped": self.markouts.dropped, "write_errors": self.markout_write_errors,
                             "backlog": len(self.markout_backlog)}}

    def _save_metrics(self, metrics):
        with self.tracker.store._connect() as conn:
            conn.execute("INSERT OR REPLACE INTO learning_metadata(key,value,updated_at_ms) VALUES (?,?,?)",
                         ("scalp_execution_metrics", json.dumps(metrics), now_ms()))

    def _publish_study(self):
        if not self._study:
            return
        # Transfer ownership in O(1). The observer worker serializes and writes.
        # Several batches can share a millisecond. A duplicate id would be ignored.
        samples, self._study = self._study, []
        self._study_seq += 1
        key = f"{self._study_id}:{self._study_seq:020d}"
        paper_observer.emit("quote_timing", key, time.time_ns()//1_000_000,
                            dict(samples=samples, losses=dict(paper_observer.losses)))

    async def _publish_metrics(self, *, force=False):
        clock = time.monotonic()
        if (not force and self._last_metrics_saved is not None and
                clock - self._last_metrics_saved < EXECUTION.metrics_interval_seconds):
            return
        try:
            await asyncio.to_thread(self._save_metrics, self.metrics())
        except sqlite3.OperationalError as exc:
            if not _database_busy(exc):
                raise
            log.warning("Execution metrics persistence busy; retrying on the next cycle")
            return
        finally:
            # A busy metrics database must not strand the last partial batch.
            self._publish_study()
        self._last_metrics_saved = clock

    async def run(self, stop):
        try:
            await self._run(stop)
        finally:
            try:
                # Also cover startup/session failures before the consumer exists.
                if self.tape is not None and not self.tape.closed:
                    self.tape.error = self.tape.error or 'Execution service interrupted before tape finalization'
                    await self._execute(self.tape.close)
                    self.tracker.execution_audit = None
            finally:
                self._shutdown_executor()

    async def _run(self, stop):
        if not self.config.enabled or self.exchange not in ("binance", "binanceusdm") or self.testnet:
            return
        await self._execute(self._start_tape)
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
            consumer = asyncio.create_task(self.consume(stop))
            stream = asyncio.create_task(self._stream(stop, session))
            try:
                while not stop.is_set():
                    try:
                        self.watched = await asyncio.to_thread(
                            self.prices.watchlist, self.exchange, self.config.max_symbols,
                            self.focus_symbols, for_execution=True,
                        )
                    except sqlite3.OperationalError as exc:
                        if not _database_busy(exc):
                            raise
                        log.warning("Execution watchlist busy; retaining subscriptions until the next cycle")
                    if consumer.done():
                        await consumer
                    if stream.done():
                        await stream
                    await self._publish_metrics()
                    await self._wait(stop, 1)
            finally:
                stop.set()
                stream.cancel()
                await asyncio.gather(stream, return_exceptions=True)
                try:
                    await asyncio.wait_for(asyncio.shield(consumer), timeout=5)
                except asyncio.TimeoutError:
                    if self.tape is not None:
                        self.tape.error = 'Shutdown interrupted pending matching; replay incomplete'
                    consumer.cancel()
                except Exception:
                    # consume() has recorded the failure. Still close the tape
                    # and persist its error state during cleanup.
                    pass
                await asyncio.gather(consumer, return_exceptions=True)
                if self.tape is not None:
                    await self._execute(self.tape.close)
                    self.tracker.execution_audit = None
                await self._publish_metrics(force=True)
