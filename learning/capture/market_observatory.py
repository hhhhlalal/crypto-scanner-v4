"""Display-only candles and observed equity. Never writes training bars or trades."""
from __future__ import annotations

import asyncio
import bisect
import math
import time

from config import EXCHANGE, LIVE_PRICES
from learning.storage.data_quality import timeframe_to_milliseconds
from market.live_prices import ACTIVE, contract_id
from utils.logger import get_logger

log = get_logger("market_observatory")
TIMEFRAMES = {"1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d"}


def canonical(symbol):
    return str(symbol).upper().removesuffix(":USDT")


def valid_candle(row):
    try:
        o, h, l, c, v = (float(row[k]) for k in ("open", "high", "low", "close", "volume"))
        return (all(math.isfinite(x) for x in (o, h, l, c, v)) and min(o, h, l, c) > 0
                and v >= 0 and h >= max(o, l, c) and l <= min(o, h, c)
                and int(row["event_time_ms"]) > 0)
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


class MarketObservatory:
    def __init__(self, store):
        self.store = store
        with store._connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS display_candles (
                    exchange TEXT, symbol TEXT, timeframe TEXT, event_time_ms INTEGER,
                    open REAL, high REAL, low REAL, close REAL, volume REAL,
                    observed_at_ms INTEGER, closed INTEGER, source TEXT,
                    PRIMARY KEY(exchange,symbol,timeframe,event_time_ms));
                CREATE TABLE IF NOT EXISTS display_equity (
                    account_id TEXT, event_time_ms INTEGER, equity_usdt REAL,
                    PRIMARY KEY(account_id,event_time_ms));
            """)

    def watchlist(self, exchange, limit=100):
        with self.store._connect() as conn:
            rows = conn.execute(f"""SELECT symbol,timeframe,MAX(fill_time_ms IS NOT NULL) filled
                FROM paper_trades WHERE exchange=? AND status IN ({','.join('?' for _ in ACTIVE)})
                GROUP BY symbol,timeframe ORDER BY filled DESC,symbol,timeframe LIMIT ?""",
                (exchange, *ACTIVE, min(100, max(1, limit)))).fetchall()
        return sorted({(canonical(r['symbol']), r['timeframe']) for r in rows
                       if r['timeframe'] in TIMEFRAMES and contract_id(exchange, r['symbol'])})

    def write_candles(self, exchange, rows):
        batch = [r for r in rows if r.get('timeframe') in TIMEFRAMES and valid_candle(r)]
        if not batch:
            return
        with self.store._connect() as conn:
            conn.executemany("""INSERT INTO display_candles VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(exchange,symbol,timeframe,event_time_ms) DO UPDATE SET
                open=excluded.open,high=excluded.high,low=excluded.low,close=excluded.close,
                volume=excluded.volume,observed_at_ms=excluded.observed_at_ms,
                closed=excluded.closed,source=excluded.source
                WHERE excluded.observed_at_ms>display_candles.observed_at_ms
                AND excluded.closed>=display_candles.closed""", [
                    (exchange,canonical(r['symbol']),r['timeframe'],r['event_time_ms'],
                     r['open'],r['high'],r['low'],r['close'],r['volume'],r['observed_at_ms'],
                     int(r['closed']),r['source']) for r in batch])
            for symbol, tf in {(canonical(r['symbol']),r['timeframe']) for r in batch}:
                conn.execute("""DELETE FROM display_candles WHERE exchange=? AND symbol=? AND timeframe=?
                    AND event_time_ms NOT IN (SELECT event_time_ms FROM display_candles
                    WHERE exchange=? AND symbol=? AND timeframe=? ORDER BY event_time_ms DESC LIMIT 160)""",
                    (exchange,symbol,tf,exchange,symbol,tf))

    def observe_equity(self, board):
        account = board.get('portfolio') or {}
        value = account.get('equity_usdt')
        # Do not manufacture historical MTM equity or record stale marks as fresh.
        if not account.get('enabled') or value is None or not math.isfinite(float(value)):
            return
        if any(not p.get('mark_live') for p in board.get('positions', [])):
            return
        ts = int(board['generated_at_ms'])
        with self.store._connect() as conn:
            latest = conn.execute('SELECT MAX(event_time_ms) FROM display_equity WHERE account_id=?',
                                  (account['account_id'],)).fetchone()[0]
            if latest is not None and ts-int(latest) < 60_000:
                return
            conn.execute('INSERT OR IGNORE INTO display_equity VALUES (?,?,?)',
                         (account['account_id'],ts,float(value)))
            conn.execute('DELETE FROM display_equity WHERE event_time_ms<?', (ts-366*86400000,))

    def chart(self, board, trade_id='', now_ms=None):
        now = int(now_ms if now_ms is not None else time.time()*1000)
        setups = list(board.get('positions', [])) + list(board.get('waiting', []))
        selected = next((p for p in setups if p['paper_trade_id'] == trade_id), None)
        if selected is None and not trade_id and setups:
            selected = setups[0]
        common = {'generated_at_ms':now, 'setups':[{'paper_trade_id':p['paper_trade_id'],
                  'symbol':p['symbol'],'timeframe':p['timeframe'],'side':p['side']} for p in setups],
                  'read_only':True, 'candles':[]}
        if selected is None:
            return {**common,'status':'setup_closed_or_missing'}
        symbol, tf = canonical(selected['symbol']), selected['timeframe']
        exchange = selected.get('exchange', EXCHANGE.exchange_id)
        if tf not in TIMEFRAMES:
            return {**common,'status':'unsupported_timeframe'}
        interval = timeframe_to_milliseconds(tf)
        with self.store._connect() as conn:
            closed = conn.execute("""SELECT event_time_ms,open,high,low,close,volume,
                ingested_at_ms AS observed_at_ms,1 AS closed,'learning.db' AS source FROM bars
                WHERE exchange=? AND symbol IN (?,?) AND timeframe=? AND event_time_ms+?<=?
                ORDER BY event_time_ms DESC LIMIT 160""",
                (exchange,symbol,symbol+':USDT',tf,interval,now)).fetchall()
            display = conn.execute("""SELECT * FROM display_candles WHERE exchange=? AND symbol=?
                AND timeframe=? AND event_time_ms<=? AND observed_at_ms<=?
                ORDER BY event_time_ms DESC LIMIT 160""",(exchange,symbol,tf,now,now+2000)).fetchall()
        merged = {int(r['event_time_ms']):dict(r) for r in display if valid_candle(r)}
        # Closed, quality-controlled learning bars are authoritative when available.
        merged.update({int(r['event_time_ms']):dict(r) for r in closed if valid_candle(r)})
        candles = [merged[t] for t in sorted(merged)[-120:]]
        current = [r for r in display if r['event_time_ms']+interval>now and valid_candle(r)]
        observed = max((r['observed_at_ms'] for r in current), default=0)
        return {**common,'status':'ok' if candles else 'waiting_for_bars', 'selected':selected,
                'candles':candles, 'candle_age_seconds':max(0,(now-observed)/1000) if observed else None,
                'candle_stale':not observed or now-observed>15000,
                'interval_ms':interval, 'price_kind':'last_trade_ohlcv',
                'levels':[{'label':label,'price':selected.get(key)} for label,key in
                    [('Entry','entry_price' if 'entry_price' in selected else 'planned_entry'),
                     ('SL','active_stop' if 'active_stop' in selected else 'stop_loss'),
                     ('TP1','take_profit_1'),('TP2','take_profit_2')]
                    if selected.get(key) is not None]}

    def benchmark(self, account, exchange=None, now_ms=None):
        """Equal-capital, as-of comparison; BTC futures bars are explicitly a spot proxy."""
        now = int(now_ms if now_ms is not None else time.time()*1000)
        exchange = exchange or EXCHANGE.exchange_id
        common = {'status':'insufficient_data','points':[], 'read_only':True,
                  'benchmark_label':'BTC buy-and-hold · proxy giá sàn · chưa trừ chi phí',
                  'alignment':'last_closed_bar_at_or_before_observation', 'max_btc_age_seconds':3600}
        if not account.get('enabled'):
            return common
        with self.store._connect() as conn:
            equity = conn.execute("""SELECT event_time_ms,equity_usdt AS value FROM display_equity
                WHERE account_id=? AND event_time_ms<=? ORDER BY event_time_ms""",
                (account['account_id'],now)).fetchall()
            kind = 'observed_equity'
            if len(equity) < 2:
                # Existing chart contains realized balances, not historical MTM equity.
                kind = 'realized_balance'
                equity = [{'event_time_ms':account['started_at_ms'], 'value':account['initial_balance_usdt']}]
                equity += [dict(r) for r in conn.execute("""SELECT event_time_ms,balance_after_usdt AS value
                    FROM paper_portfolio_events WHERE account_id=? AND balance_after_usdt IS NOT NULL
                    AND event_time_ms<=? ORDER BY event_time_ms,event_id""",(account['account_id'],now))]
            rows = []
            start = max(int(equity[0]['event_time_ms'])-3600000, now-366*86400000) if equity else now
            for tf in ('1h','15m','5m','1m'):
                interval = timeframe_to_milliseconds(tf)
                rows = conn.execute("""SELECT event_time_ms+? AS close_ms,close,symbol FROM bars
                    WHERE exchange=? AND symbol IN ('BTC/USDT','BTC/USDT:USDT') AND timeframe=?
                    AND event_time_ms>=? AND event_time_ms+?<=? ORDER BY event_time_ms LIMIT 530000""",
                    (interval,exchange,tf,start,interval,now)).fetchall()
                if len(rows)>=2:
                    break
        points, times = [], [int(r['close_ms']) for r in rows]
        for e in equity:
            t, value = int(e['event_time_ms']),float(e['value'])
            i = bisect.bisect_right(times,t)-1
            if i < 0 or t-times[i]>3600000 or not math.isfinite(value) or rows[i]['close']<=0:
                continue
            points.append({'time_ms':t,'system_value':value,'btc_price':float(rows[i]['close']),
                           'btc_close_ms':times[i], 'btc_age_seconds':(t-times[i])/1000})
        if len(points)<2 or points[0]['system_value']<=0:
            return {**common,'system_kind':kind}
        first = points[0]
        for p in points:
            p['system_pct'] = (p['system_value']/first['system_value']-1)*100
            p['btc_pct'] = (p['btc_price']/first['btc_price']-1)*100
        # Keep the same anchor and latest value, bounded SVG payload.
        stride = max(1, math.ceil((len(points)-1)/360))
        sampled = points[::stride]
        if sampled[-1] is not points[-1]:
            sampled.append(points[-1])
        return {**common,'status':'ok','system_kind':kind,'points':sampled,
                'start_ms':first['time_ms'],'end_ms':points[-1]['time_ms'],
                'excess_percentage_points':points[-1]['system_pct']-points[-1]['btc_pct'],
                'btc_exchange':exchange,'btc_timeframe':tf,'btc_symbol':rows[-1]['symbol']}


async def run_market_observatory(store, collector, tracker, stop):
    if not LIVE_PRICES.enabled or EXCHANGE.testnet or EXCHANGE.exchange_id not in ('binance','binanceusdm'):
        return
    observer = MarketObservatory(store)
    watched, pending, seeded = set(), {}, {}

    def accept(row):
        key = (row['symbol'],row['timeframe'],row['event_time_ms'])
        if row['observed_at_ms'] > pending.get(key,{}).get('observed_at_ms',0):
            pending[key] = row

    stream = asyncio.create_task(collector.stream_display_candles(lambda: watched, accept, stop))
    async def seed_history():
        while not stop.is_set():
            tick = time.monotonic()
            due = sorted(watched,key=lambda key:seeded.get(key,0))
            if due and tick-seeded.get(due[0],0)>60:
                key = due[0]
                seeded[key] = tick
                try:
                    for row in await asyncio.wait_for(collector.fetch_display_history(*key),timeout=8):
                        accept(row)
                except Exception as exc:
                    log.debug('Display history retry: {}',type(exc).__name__)
            try:
                await asyncio.wait_for(stop.wait(),timeout=1)
            except asyncio.TimeoutError:
                pass
    seed_task = asyncio.create_task(seed_history())
    next_watch = next_equity = 0.0
    try:
        while not stop.is_set():
            tick = time.monotonic()
            try:
                if tick >= next_watch:
                    watched = set(await asyncio.to_thread(observer.watchlist,EXCHANGE.exchange_id))
                    next_watch = tick+5
                batch, pending = list(pending.values()), {}
                await asyncio.to_thread(observer.write_candles,EXCHANGE.exchange_id,batch)
                if tick >= next_equity:
                    board = await asyncio.to_thread(tracker.active_board,waiting_limit=100,position_limit=500,lightweight=True)
                    await asyncio.to_thread(observer.observe_equity,board)
                    next_equity = tick+60
            except Exception as exc:
                log.warning('Display observation retry: {}',type(exc).__name__)
            try:
                await asyncio.wait_for(stop.wait(),timeout=1)
            except asyncio.TimeoutError:
                pass
    finally:
        stream.cancel()
        seed_task.cancel()
        await asyncio.gather(stream,seed_task,return_exceptions=True)
