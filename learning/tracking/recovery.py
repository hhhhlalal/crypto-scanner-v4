"""Bounded historical candle repair for existing paper trades, including delisted scan members."""
from __future__ import annotations

import asyncio
import json

from config import DATA_QUALITY, TIMEFRAMES
from learning.storage.data_quality import timeframe_to_milliseconds, timestamp_to_milliseconds
from learning.paper_trade_tracker import ACTIVE_STATUSES
from learning.governance.policy_registry import encode


class PaperRecovery:
    def __init__(self, tracker):
        self.tracker, self.store, self.config = tracker, tracker.store, tracker.config
        with self.store._connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS paper_recovery_state (
                    paper_trade_id TEXT PRIMARY KEY REFERENCES paper_trades(paper_trade_id),
                    checked_at_ms INTEGER NOT NULL, next_retry_ms INTEGER NOT NULL,
                    expected_ms INTEGER, attempts INTEGER NOT NULL DEFAULT 0,
                    last_result TEXT NOT NULL, new_bars INTEGER NOT NULL DEFAULT 0);
                CREATE INDEX IF NOT EXISTS ix_paper_recovery_due ON paper_recovery_state(next_retry_ms,checked_at_ms);
            """)

    def requests(self, exchange, now_ms):
        """Claim at most 8 requests/200 inspections, fairly across retries/restarts.

        Retry leases are committed before network work, so concurrent workers
        cannot fetch the same gap. A failed request never creates an outcome.
        """
        if not self.config.enabled or not getattr(self.config, "repair_enabled", True):
            return []
        cap = min(20, max(1, int(getattr(self.config, "repair_max_requests", 8))))
        page = min(1000, max(1, int(getattr(self.config, "repair_refetch_bars", 0)) or TIMEFRAMES.ohlcv_limit))
        retry = max(30, int(getattr(self.config, "repair_retry_seconds", 300))) * 1000
        cutoff = now_ms - DATA_QUALITY.candle_close_grace_ms
        result = []
        with self.store._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            marks = ','.join('?' for _ in ACTIVE_STATUSES)
            trades = conn.execute(f"""SELECT t.* FROM paper_trades t
                LEFT JOIN paper_recovery_state r USING(paper_trade_id)
                WHERE t.exchange=? AND t.status IN ({marks}) AND COALESCE(r.next_retry_ms,0)<=?
                  AND COALESCE(t.execution_model,'') <> 'bid-ask-single-entry-v1'
                ORDER BY COALESCE(r.checked_at_ms,0),t.signal_time_ms,t.paper_trade_id LIMIT 200""",
                (exchange, *sorted(ACTIVE_STATUSES), now_ms)).fetchall()
            for trade in trades:
                interval = timeframe_to_milliseconds(trade['timeframe'])
                start = int(trade['signal_time_ms'])
                count = min(int(trade['tracking_horizon_bars']), max(0, (cutoff-start)//interval))
                have = {r[0] for r in conn.execute("""SELECT event_time_ms FROM bars
                    WHERE exchange=? AND symbol=? AND timeframe=? AND event_time_ms>=? AND event_time_ms<?""",
                    (exchange, trade['symbol'], trade['timeframe'], start, start+count*interval))}
                missing = next((start+i*interval for i in range(count) if start+i*interval not in have), None)
                if missing is not None and len(result) >= cap:
                    continue
                claimed = missing is not None
                conn.execute("""INSERT INTO paper_recovery_state VALUES (?,?,?,?,?,?,0)
                    ON CONFLICT(paper_trade_id) DO UPDATE SET checked_at_ms=excluded.checked_at_ms,
                    next_retry_ms=excluded.next_retry_ms,expected_ms=excluded.expected_ms,
                    attempts=paper_recovery_state.attempts+excluded.attempts,last_result=excluded.last_result""",
                    (trade['paper_trade_id'], now_ms, now_ms+retry if claimed else now_ms,
                     missing, int(claimed), 'requested' if claimed else 'covered'))
                if claimed:
                    result.append({'paper_trade_id': trade['paper_trade_id'], 'exchange': exchange,
                        'symbol': trade['symbol'], 'timeframe': trade['timeframe'], 'since_ms': missing,
                        'until_ms': start+count*interval, 'limit': min(page, (start+count*interval-missing)//interval),
                        'claimed_at_ms': now_ms})
        return result

    def record(self, request, response):
        frame = response.get('frame')
        inserted = 0
        status = response.get('status', 'no_data')
        if frame is not None and not frame.empty:
            frame = frame.loc[[request['since_ms'] <= timestamp_to_milliseconds(t) < request['until_ms'] for t in frame.index]]
            inserted = self.store.append_bars(request['exchange'], request['symbol'], request['timeframe'], frame)
            status = ('first_gap_received' if any(timestamp_to_milliseconds(t) == request['since_ms'] for t in frame.index)
                      else 'expected_bar_still_missing')
        with self.store._connect() as conn:
            conn.execute("""UPDATE paper_recovery_state SET last_result=?,new_bars=?
                WHERE paper_trade_id=? AND checked_at_ms=?""",
                (status, inserted,
                 request['paper_trade_id'], request['claimed_at_ms']))
        return inserted

    async def run(self, collector, universe=None, *, now_ms=None):
        now = int(now_ms if now_ms is not None else await collector.get_server_time_ms())
        synced = await asyncio.to_thread(self.tracker.sync_active_bars,
            exchange=collector.exchange.id, universe=universe or {})
        requests = await asyncio.to_thread(self.requests, collector.exchange.id, now)
        responses = await collector.fetch_paper_repair_bars(requests, as_of_ms=now) if requests else []
        inserted = 0
        for request, response in zip(requests, responses):
            inserted += await asyncio.to_thread(self.record, request, response)
        report = {'generated_at_ms': now, 'requested': len(requests), 'new_bars': inserted,
            'cached_bar_sync': synced, 'results': [r['status'] for r in responses],
            'read_only_market_requests': True, 'outcomes_synthesized': False}
        await asyncio.to_thread(self.store.set_metadata, 'paper_recovery_latest', encode(report))
        return report


def recovery_status(store):
    with store._connect() as conn:
        pending = conn.execute("SELECT COUNT(*) FROM paper_trades WHERE status='DATA_REPAIR_PENDING'").fetchone()[0]
        exists = conn.execute("SELECT 1 FROM sqlite_master WHERE name='paper_recovery_state'").fetchone()
        rows = conn.execute("""SELECT r.*,t.symbol,t.timeframe,t.status FROM paper_recovery_state r
            JOIN paper_trades t USING(paper_trade_id) WHERE r.expected_ms IS NOT NULL
            AND t.status IN ('WAIT_ENTRY','WAIT_CONFIRMATION','OPEN','PARTIAL_OPEN','DATA_REPAIR_PENDING')
            ORDER BY r.checked_at_ms DESC LIMIT 20""").fetchall() if exists else []
    raw = store.get_metadata('paper_recovery_latest')
    try:
        latest = json.loads(raw) if raw else None
    except (TypeError,ValueError):
        latest = {'status':'invalid_cached_report'}
    return {'pending_trades': pending, 'latest': latest,
            'recent_repairs': [dict(r) for r in rows], 'history_limit': 20}
