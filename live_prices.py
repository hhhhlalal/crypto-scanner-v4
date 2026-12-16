"""Fast display marks, independent of candles, signals and trade settlement.

Only Binance USD-M USDT perpetual paper symbols are mapped. Exchange event
timestamps survive transport, persistence and display; cached REST responses
can never renew freshness. One socket, bounded subscriptions, batched writes.
"""
from __future__ import annotations

import asyncio
import json
import math
import re
import time
import inspect
from typing import Optional

import aiohttp

from config import EXCHANGE, LIVE_PRICES
from core.event_bus import Event, EventBus, get_event_bus
from utils.logger import get_logger

log = get_logger('live_prices')
ACTIVE = ('WAIT_ENTRY', 'WAIT_CONFIRMATION', 'OPEN', 'PARTIAL_OPEN', 'DATA_REPAIR_PENDING')
WS_URL = 'wss://fstream.binance.com/market/stream'


def now_ms():
    return int(time.time() * 1000)


def contract_id(exchange, symbol):
    """Legacy /USDT names in this scanner mean USD-M perpetuals, not spot."""
    if exchange not in ('binance', 'binanceusdm'):
        return None
    match = re.fullmatch(r'([A-Z0-9]+)/USDT(?::USDT)?', str(symbol).upper())
    if not match:
        return None
    base = match[1]
    if base in ('XAU', 'GOLD'):
        return 'PAXGUSDT'
    return base + 'USDT'


def parse_quote(payload, watched, received_ms, *, source='mark_ws', max_age_ms=15000):
    if not isinstance(payload, dict):
        return None
    row = payload.get('data', payload)
    if not isinstance(row, dict) or row.get('st', 1) != 1:
        return None
    symbol = row.get('s') if source == 'mark_ws' else row.get('symbol')
    if symbol not in watched or (source == 'mark_ws' and row.get('e') != 'markPriceUpdate'):
        return None
    try:
        price = float(row['p' if source == 'mark_ws' else 'markPrice'])
        stamp = int(row['E' if source == 'mark_ws' else 'time'])
        if (not math.isfinite(price) or price <= 0 or stamp <= 0
                or not -2000 <= received_ms - stamp <= max_age_ms):
            return None
    except (KeyError, ValueError, TypeError, OverflowError):
        return None
    return {'contract': symbol, 'price': price, 'event_ms': stamp,
            'received_ms': received_ms, 'source': source}


class PriceStore:
    def __init__(self, store):
        self.store = store
        with store._connect() as conn:
            conn.execute('''CREATE TABLE IF NOT EXISTS live_prices (
                exchange TEXT NOT NULL,contract TEXT NOT NULL,price REAL NOT NULL,
                event_ms INTEGER NOT NULL,received_ms INTEGER NOT NULL,source TEXT NOT NULL,
                PRIMARY KEY(exchange,contract))''')

    def watchlist(self, exchange, limit=100, extra_symbols=None, *, for_execution=False):
        with self.store._connect() as conn:
            # Open exposure first; bounded even if a legacy DB has many setups.
            rows = conn.execute('''SELECT symbol, MAX(fill_time_ms IS NOT NULL) AS filled,
                MAX(signal_time_ms) AS newest FROM paper_trades
                WHERE exchange=? AND status IN (?,?,?,?,?)
                AND (?=0 OR COALESCE(require_retest_confirmation,0)=0
                     OR execution_model='bid-ask-single-entry-v1')
                GROUP BY symbol
                ORDER BY filled DESC,newest DESC,symbol LIMIT ?''',
                (exchange, *ACTIVE, int(for_execution), min(500, max(1, limit)))).fetchall()
            focus_row = None
            if not for_execution:
                focus_row = conn.execute(
                    "SELECT value FROM learning_metadata WHERE key='user_focus_symbols'"
                ).fetchone()
        watched = {c for row in rows if (c := contract_id(exchange, row['symbol']))}
        if focus_row and focus_row[0]:
            try:
                for sym in json.loads(focus_row[0]):
                    if c := contract_id(exchange, sym):
                        watched.add(c)
            except Exception:
                pass
        if not for_execution and extra_symbols:
            for sym in extra_symbols:
                if c := contract_id(exchange, sym):
                    watched.add(c)
        return watched

    def write(self, exchange, quotes, health):
        with self.store._connect() as conn:
            conn.executemany('''INSERT INTO live_prices VALUES (?,?,?,?,?,?)
                ON CONFLICT(exchange,contract) DO UPDATE SET price=excluded.price,
                event_ms=excluded.event_ms,received_ms=excluded.received_ms,source=excluded.source
                WHERE excluded.event_ms > live_prices.event_ms''',
                [(exchange, q['contract'], q['price'], q['event_ms'], q['received_ms'], q['source'])
                 for q in quotes])
            conn.execute('INSERT OR REPLACE INTO learning_metadata(key,value,updated_at_ms) VALUES (?,?,?)',
                         ('live_prices:'+exchange, json.dumps(health), now_ms()))


def price_snapshot(store, *, exchange=None):
    """Read-only, also works on an unmigrated/offline dashboard database."""
    with store._connect() as conn:
        # Read health and prices from the same SQLite snapshot.
        if not conn.in_transaction:
            conn.execute("BEGIN")
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='live_prices'").fetchone():
            return {}, []
        if exchange is None:
            rows = conn.execute('SELECT * FROM live_prices').fetchall()
            health = conn.execute("SELECT key,value FROM learning_metadata WHERE key LIKE 'live_prices:%'").fetchall()
        else:
            rows = conn.execute('SELECT * FROM live_prices WHERE exchange=?', (exchange,)).fetchall()
            health = conn.execute("SELECT key,value FROM learning_metadata WHERE key=?",
                                  ('live_prices:'+exchange,)).fetchall()
    feeds = {key.partition(':')[2]: json.loads(value) for key, value in health}
    quotes = {}
    for row in rows:
        feed = feeds.get(row['exchange'], {})
        if row['source'] == 'mark_ws' and (
                feed.get('mode') in {'reconnecting', 'disabled', 'unsupported_market', 'starting', 'idle'}
                or row['received_ms'] < int(feed.get('session_start_ms') or 0)
                or row['received_ms'] <= int(feed.get('last_disconnect_ms') or 0)):
            continue
        quotes[(row['exchange'], row['contract'])] = dict(row)
    return quotes, list(feeds.values())


def get_latest_live_prices(store, exchange='binance', *, as_of_ms=None, max_age_ms=15000) -> dict[str, dict]:
    """Snapshot giá live mới nhất từ DB theo symbol hoặc contract."""
    quotes, _ = price_snapshot(store, exchange=exchange)
    result = {}
    cutoff = now_ms() if as_of_ms is None else int(as_of_ms)
    for d in quotes.values():
        if not 0 <= cutoff - d['event_ms'] <= max_age_ms:
            continue
        contract = d['contract']
        result[contract] = d
        if contract.endswith('USDT'):
            base = contract[:-4]
            result[f"{base}/USDT"] = d
            if base == "PAXG":
                result["XAU/USDT"] = d
                result["XAU"] = d
    return result


class LivePriceService:
    stream_url = WS_URL
    stream_suffix = '@markPrice@1s'
    def __init__(
        self,
        store,
        collector,
        config=LIVE_PRICES,
        exchange=EXCHANGE,
        focus_symbols=None,
        event_bus: Optional[EventBus] = None,
    ):
        config.validate()
        self.prices, self.collector, self.config = PriceStore(store), collector, config
        self.exchange, self.testnet = exchange.exchange_id, exchange.testnet
        self.focus_symbols = list(focus_symbols) if focus_symbols else []
        self.event_bus = event_bus if event_bus is not None else get_event_bus()
        self.watched, self.pending = set(), {}
        self.last_ws_ms = 0
        self.ws = None
        self.mode = 'starting'
        self.reconnects = 0
        self.last_disconnect_ms = 0
        self.last_disconnect_phase = None
        self._idle_closes = 0

    @property
    def stream_epoch(self):
        # Deliberate idle closes also invalidate queued books, but are not faults.
        return self.reconnects + self._idle_closes

    def accept(self, payload, source):
        quote = parse_quote(payload, self.watched, now_ms(), source=source,
                            max_age_ms=self.config.stale_seconds * 1000)
        if quote is None:
            return
        if source == 'mark_ws':
            self.last_ws_ms = max(self.last_ws_ms, quote['received_ms'])
        previous = self.pending.get(quote['contract'])
        if previous is None or quote['event_ms'] > previous['event_ms']:
            self.pending[quote['contract']] = quote
            if self.event_bus:
                contract = quote['contract']
                base_sym = f"{contract[:-4]}/USDT" if contract.endswith("USDT") else contract
                evt = Event(
                    type="price.tick",
                    payload={
                        "exchange": self.exchange,
                        "contract": contract,
                        "symbol": base_sym,
                        "price": quote["price"],
                        "event_ms": quote["event_ms"],
                        "received_ms": quote["received_ms"],
                        "source": quote["source"],
                    },
                    source=f"live_prices:{self.exchange}",
                    timestamp_ms=quote["received_ms"],
                )
                try:
                    asyncio.create_task(self.event_bus.publish(evt, inline=False))
                except RuntimeError:
                    pass

    async def _wait(self, stop, seconds):
        try:
            await asyncio.wait_for(stop.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass

    async def _stream(self, stop, session):
        delay = 1
        while not stop.is_set():
            if not self.watched:
                await self._wait(stop, 1)
                continue
            phase = 'connect'
            try:
                # A ping and its half-period pong timeout must fit within
                # the receive deadline. No change to executable quote TTL.
                async with session.ws_connect(self.stream_url, heartbeat=5,
                                              max_msg_size=1024*1024) as ws:
                    connected = time.monotonic()
                    initial_stamp = self.last_ws_ms
                    phase = 'subscribe'
                    self.ws = ws
                    subscribed = set(self.watched)
                    await ws.send_json({'method':'SUBSCRIBE', 'id':'initial',
                                        'params':[s.lower()+self.stream_suffix for s in sorted(subscribed)]})
                    self.mode = 'connecting'
                    while not stop.is_set():
                        if not self.watched:
                            self.mode = 'idle'
                            self._idle_closes += 1
                            self.last_disconnect_ms = now_ms()
                            self.last_disconnect_phase = 'idle'
                            break
                        phase = 'subscribe'
                        # Subscription changes are coalesced to the 5s watchlist cadence.
                        for method, changed in (('UNSUBSCRIBE', subscribed-self.watched),
                                                ('SUBSCRIBE', self.watched-subscribed)):
                            if changed:
                                await ws.send_json({'method':method, 'id':str(now_ms())+method,
                                    'params':[s.lower()+self.stream_suffix for s in sorted(changed)]})
                        subscribed = set(self.watched)
                        phase = 'receive'
                        message = await ws.receive(timeout=10)
                        if message.type == aiohttp.WSMsgType.TEXT:
                            payload = json.loads(message.data)
                            if isinstance(payload, dict) and ('code' in payload or 'error' in payload):
                                raise ValueError('Price subscription rejected')
                            phase = 'payload'
                            accepted = self.accept(payload, 'mark_ws')
                            if inspect.isawaitable(accepted):
                                await accepted
                            if self.last_ws_ms > initial_stamp and time.monotonic()-connected >= 30:
                                delay = 1
                        elif message.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.ERROR):
                            raise ConnectionError('Price stream disconnected')
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, ConnectionError, OSError) as exc:
                self.mode = 'reconnecting'
                self.reconnects += 1
                self.last_disconnect_ms = now_ms()
                self.last_disconnect_phase = phase
                log.warning('Price stream reconnect: {} stream={} phase={} backoff_s={}',
                            type(exc).__name__, self.stream_suffix, phase, delay)
                if self.event_bus:
                    evt = Event(
                        type="price.reconnect",
                        payload={"exchange": self.exchange, "reconnects": self.reconnects, "mode": self.mode},
                        source=f"live_prices:{self.exchange}",
                    )
                    try:
                        asyncio.create_task(self.event_bus.publish(evt, inline=False))
                    except RuntimeError:
                        pass
            finally:
                self.ws = None
            if self.mode == 'reconnecting':
                await self._wait(stop, delay)
                delay = min(30, delay*2)
            else:
                delay = 1

    async def _rest(self, stop):
        while not stop.is_set():
            # Bulk fallback, no per-position requests and no cached freshness.
            if self.watched and (self.mode == 'reconnecting' or now_ms()-self.last_ws_ms > 4000):
                try:
                    rows = await asyncio.wait_for(self.collector.fetch_live_mark_prices(), timeout=8)
                    for row in rows:
                        self.accept(row, 'mark_rest')
                except Exception as exc:
                    log.debug('Price fallback unavailable: {}', type(exc).__name__)
            await self._wait(stop, self.config.rest_seconds)

    async def run(self, stop):
        if not self.config.enabled or self.exchange not in ('binance','binanceusdm') or self.testnet:
            # Never accidentally display production quotes for sandbox positions.
            await asyncio.to_thread(self.prices.write, self.exchange, [],
                {'mode':'disabled' if not self.config.enabled else 'unsupported_market', 'updated_at_ms':now_ms()})
            return
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
            tasks = [asyncio.create_task(self._stream(stop,session)), asyncio.create_task(self._rest(stop))]
            next_watch = 0.0
            session_start_ms = now_ms()
            try:
                while not stop.is_set():
                    if time.monotonic() >= next_watch:
                        try:
                            self.watched = await asyncio.to_thread(self.prices.watchlist, self.exchange, self.config.max_symbols, self.focus_symbols)
                        except Exception as exc:
                            log.warning('Price watchlist retry: {}', type(exc).__name__)
                        next_watch = time.monotonic()+5
                    batch, self.pending = self.pending, {}
                    fresh = self.last_ws_ms > self.last_disconnect_ms and now_ms()-self.last_ws_ms <= 4000
                    health = {'mode':'streaming' if fresh else self.mode,
                              'session_start_ms':session_start_ms,
                              'last_disconnect_ms':self.last_disconnect_ms,
                              'last_disconnect_phase':self.last_disconnect_phase,
                              'updated_at_ms':now_ms(), 'last_ws_ms':self.last_ws_ms,
                              'watched_symbols':len(self.watched), 'reconnects':self.reconnects,
                              'stale_seconds':self.config.stale_seconds}
                    try:
                        await asyncio.to_thread(self.prices.write, self.exchange, list(batch.values()), health)
                    except Exception as exc:
                        log.warning('Price persistence retry: {}', type(exc).__name__)
                        for symbol, quote in batch.items():
                            if quote['event_ms'] > self.pending.get(symbol, {}).get('event_ms',0):
                                self.pending[symbol] = quote
                    await self._wait(stop, 1)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
