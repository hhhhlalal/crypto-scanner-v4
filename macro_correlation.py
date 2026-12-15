"""Shadow-only macro measurements; no scanner/model imports or directional priors.

Daily provider dates are compared to crypto UTC-day closes, not simultaneous ticks.
Every price revision retains its observed timestamp. Historical rolling windows in
one download are a *current vintage description*, never historical tradable evidence.
"""
from __future__ import annotations

from learning.lab_lifecycle import annotate_report

import asyncio
import csv
import hashlib
import io
import json
import math
import time
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote
from zoneinfo import ZoneInfo

import aiohttp
import numpy as np
import pandas as pd
from typing import Dict, List

from config import EXCHANGE, MACRO_CORRELATION, MacroCorrelationConfig
from utils.logger import get_logger

log = get_logger("macro_correlation")

DAY = 86_400_000
VERSION = 'macro-correlation-v1'


@dataclass(frozen=True)
class MacroSource:
    asset: str
    provider: str
    ticker: str
    instrument: str
    reference_url: str


SOURCES = {
    'XAUUSD':MacroSource('XAUUSD','stooq','xauusd','Gold spot, USD per troy ounce',
                        'https://stooq.com/q/d/?s=xauusd'),
    'WTI':MacroSource('WTI','yahoo','CL=F','WTI front-month futures; includes contract-roll effects, not spot',
                     'https://finance.yahoo.com/quote/CL=F/history/'),
    'DXY':MacroSource('DXY','yahoo','DX-Y.NYB','US Dollar Index, not a broad trade-weighted dollar proxy',
                     'https://finance.yahoo.com/quote/DX-Y.NYB/history/'),
}


async def read_provider_body(response):
    """Read to EOF with a hard bound; a single StreamReader.read(n) may be partial."""
    parts, total = [], 0
    async for chunk in response.content.iter_chunked(65536):
        total += len(chunk)
        if total>4_000_000:
            raise ValueError('Provider response exceeds 4MB limit')
        parts.append(chunk)
    return b''.join(parts).decode('utf-8')


def day_end_ms(day):
    return int(datetime.combine(date.fromisoformat(str(day))+timedelta(days=1),
                                datetime.min.time(),timezone.utc).timestamp()*1000)


def parse_daily_csv(text):
    reader = csv.DictReader(io.StringIO(text.lstrip('\ufeff')))
    if not {'Date','Close'}.issubset(reader.fieldnames or []):
        raise ValueError('Expected Date,Close CSV; HTML/challenge/empty responses are not prices')
    rows = []
    for row in reader:
        day = date.fromisoformat(row['Date']).isoformat()
        raw = row['Close'].strip()
        value = None if raw in ('','.','null','N/A') else float(raw)
        if value is not None and not math.isfinite(value):
            raise ValueError('Non-finite macro close')
        # Negative WTI prices are retained. Percentage returns crossing zero are excluded later.
        rows.append((day,value))
    if not rows:
        raise ValueError('Provider returned no daily prices')
    if len(rows)!=len({r[0] for r in rows}):
        raise ValueError('Duplicate daily dates')
    return rows


def parse_yahoo_chart(payload, source):
    chart = payload.get('chart') or {}
    if chart.get('error') or not chart.get('result'):
        raise ValueError('Provider chart unavailable')
    result = chart['result'][0]
    meta = result.get('meta') or {}
    if meta.get('symbol') != source.ticker:
        raise ValueError('Provider returned a different instrument')
    tz = ZoneInfo(meta['exchangeTimezoneName'])
    times = result.get('timestamp') or []
    closes = ((result.get('indicators') or {}).get('quote') or [{}])[0].get('close') or []
    if len(times)!=len(closes) or not times:
        raise ValueError('Incomplete daily chart')
    rows = []
    for ts,value in zip(times,closes):
        day = datetime.fromtimestamp(int(ts),timezone.utc).astimezone(tz).date().isoformat()
        if value is not None and not math.isfinite(float(value)):
            raise ValueError('Invalid macro close')
        rows.append((day,float(value) if value is not None else None))
    if len(rows)!=len({r[0] for r in rows}):
        raise ValueError('Duplicate provider daily dates')
    return rows


class MacroCorrelation:
    def __init__(self, store, exchange=None, config: MacroCorrelationConfig = None):
        self.store = store
        self.exchange = exchange or EXCHANGE.exchange_id
        self.config = config or MACRO_CORRELATION
        self.config.validate()
        with store._connect() as conn:  # sqlite3 + WAL + short transaction, shared repository pattern
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS macro_daily_vintages (
                    asset TEXT, source_id TEXT, session_date TEXT, close REAL,
                    observed_at_ms INTEGER, source_json TEXT,
                    PRIMARY KEY(asset,source_id,session_date,observed_at_ms));
                CREATE TABLE IF NOT EXISTS macro_correlation_runs (
                    run_id TEXT PRIMARY KEY, as_of_ms INTEGER, computed_at_ms INTEGER,
                    report_json TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS macro_correlations (
                    run_id TEXT, exchange TEXT, coin TEXT, asset TEXT, source_id TEXT,
                    window_days INTEGER, period_end TEXT, pairs INTEGER, correlation REAL,
                    available_at_ms INTEGER,
                    PRIMARY KEY(run_id,exchange,coin,asset,source_id,window_days,period_end));
            """)

    def ingest(self, asset, rows, *, observed_at_ms=None, source=None):
        if asset not in SOURCES:
            raise ValueError('asset must be XAUUSD, WTI or DXY')
        observed = int(time.time()*1000) if observed_at_ms is None else int(observed_at_ms)
        spec = source or asdict(SOURCES[asset])
        source_json = json.dumps(spec,sort_keys=True)
        source_id = hashlib.sha256(source_json.encode()).hexdigest()[:16]
        valid = []
        for day,value in rows:
            end = day_end_ms(day)
            # A full extra UTC day avoids mistaking an unfinished provider session for a close.
            if end+DAY>observed:
                continue
            if value is not None and not math.isfinite(float(value)):
                raise ValueError('Non-finite macro close')
            valid.append((str(day),value))
        if len(valid)!=len({r[0] for r in valid}):
            raise ValueError('Duplicate daily dates')
        inserted = 0
        with self.store._connect() as conn:
            for day,value in valid:
                prior = conn.execute("""SELECT close,observed_at_ms FROM macro_daily_vintages
                    WHERE asset=? AND source_id=? AND session_date=? ORDER BY observed_at_ms DESC LIMIT 1""",
                    (asset,source_id,day)).fetchone()
                if prior and (prior['close']==value or prior['observed_at_ms']>=observed):
                    continue
                conn.execute('INSERT INTO macro_daily_vintages VALUES (?,?,?,?,?,?)',
                             (asset,source_id,day,value,observed,source_json))
                inserted += 1
        return {'asset':asset,'source_id':source_id,'inserted':inserted,
                'observed_at_ms':observed,'source':spec}

    async def collect(self):
        """Best-effort, keyless public downloads. Provider errors are visible, never substituted."""
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self.config.provider_timeout_seconds)) as session:
            async def one(source):
                try:
                    if source.provider=='stooq':
                        url = f'https://stooq.com/q/d/l/?s={source.ticker}&i=d'
                    else:
                        url = f'https://query1.finance.yahoo.com/v8/finance/chart/{quote(source.ticker,safe="")}?range=2y&interval=1d'
                    async with session.get(url) as response:
                        response.raise_for_status()
                        text = await read_provider_body(response)
                    rows = parse_daily_csv(text) if source.provider=='stooq' else parse_yahoo_chart(json.loads(text),source)
                    cutoff = (date.today()-timedelta(days=self.config.lookback_days)).isoformat()
                    rows = [r for r in rows if r[0]>=cutoff]
                    result = self.ingest(source.asset,rows)
                    return {**result,'status':'ok' if rows else 'no_data'}
                except Exception as exc:
                    return {'asset':source.asset,'status':'unavailable','error':type(exc).__name__,
                            'detail':str(exc)[:220], 'source':asdict(source)}
            results = await asyncio.gather(*(one(SOURCES[a]) for a in self.config.assets))
        report = {'observed_at_ms':int(time.time()*1000),'sources':results,'shadow_only':True,
                  'config':asdict(self.config)}
        self.store.set_metadata('macro_collection_latest',json.dumps(report,ensure_ascii=False))
        return report

    def crypto_daily(self, coin, as_of_ms):
        """Closed UTC daily endpoints; hourly fallback requires all 24 bars, without fill."""
        start = as_of_ms-self.config.lookback_days*DAY
        with self.store._connect() as conn:
            daily = conn.execute("""SELECT event_time_ms,close FROM bars WHERE exchange=?
                AND symbol IN (?,?) AND timeframe='1d' AND event_time_ms>=?
                AND event_time_ms+?<=? AND ingested_at_ms<=? ORDER BY symbol,event_time_ms""",
                (self.exchange,coin,coin+':USDT',start,DAY,as_of_ms,as_of_ms)).fetchall()
            hourly = conn.execute("""SELECT event_time_ms,close FROM bars WHERE exchange=?
                AND symbol IN (?,?) AND timeframe='1h' AND event_time_ms>=?
                AND event_time_ms+3600000<=? AND ingested_at_ms<=? ORDER BY symbol,event_time_ms""",
                (self.exchange,coin,coin+':USDT',start,as_of_ms,as_of_ms)).fetchall()
        hour_map = {int(r['event_time_ms']):r['close'] for r in hourly}
        prices = {}
        for day in sorted({t//DAY*DAY for t in hour_map}):
            if all(day+i*3600000 in hour_map for i in range(24)) and day+DAY<=as_of_ms:
                prices[datetime.fromtimestamp(day/1000,timezone.utc).date().isoformat()] = hour_map[day+23*3600000]
        for r in daily:
            if int(r['event_time_ms']) % DAY == 0:
                prices[datetime.fromtimestamp(r['event_time_ms']/1000,timezone.utc).date().isoformat()] = r['close']
        return prices

    def rolling(self, rows, crypto, window):
        """Identical session endpoints; advance the window without rescanning all history."""
        thresholds = {self.config.short_window_days:self.config.short_window_min_pairs,
                      self.config.long_window_days:self.config.long_window_min_pairs}
        if window not in thresholds:
            raise ValueError('window must match a configured short or long window')
        pairs = []
        ordered = sorted(rows,key=lambda r:r['session_date'])
        # Omitted weekends/holidays have no synthetic returns. Explicit missing closes break a pair.
        for previous,current in zip(ordered,ordered[1:]):
            a,b = previous['session_date'],current['session_date']
            values = (previous['close'],current['close'],crypto.get(a),crypto.get(b))
            if any(v is None or not math.isfinite(float(v)) or v<=0 for v in values):
                continue
            pairs.append((b,math.log(values[1]/values[0]),math.log(values[3]/values[2])))
        min_pairs = thresholds[window]
        output = []
        left = 0
        for right, (end,_,_) in enumerate(pairs):
            start = (date.fromisoformat(end)-timedelta(days=window)).isoformat()
            while left <= right and pairs[left][0] <= start:
                left += 1
            # Same ordered sample and NumPy reduction as before: avoid cumulative-sum drift.
            sample = [(x,y) for _,x,y in pairs[left:right+1]]
            count = len(sample)
            corr = None
            if count >= min_pairs:
                array = np.asarray(sample)
                if np.std(array[:,0])>1e-12 and np.std(array[:,1])>1e-12:
                    corr = float(np.corrcoef(array.T)[0,1])
            output.append({'period_end':end,'pairs':count,'correlation':corr})
        return output

    def run(self, *, coins=None, as_of_ms=None):
        universe = self.config.coins
        coins = universe if coins is None else tuple(dict.fromkeys(coins))
        if not coins or len(coins)>len(universe) or any(c not in universe for c in coins):
            raise ValueError(f'coins phải là tập con của {universe} (xem MACRO_CORRELATION_COINS)')
        now = int(time.time()*1000)
        cutoff = now if as_of_ms is None else int(as_of_ms)
        if cutoff>now or cutoff<=0:
            raise ValueError('as_of_ms must be a past/current timestamp')
        lookback_ms = self.config.lookback_days*DAY
        windows = (self.config.short_window_days, self.config.long_window_days)
        stale_after_ms = self.config.stale_after_days*DAY
        with self.store._connect() as conn:
            rows = conn.execute("""SELECT v.* FROM macro_daily_vintages v WHERE observed_at_ms<=?
                AND session_date>=? AND observed_at_ms=(SELECT MAX(w.observed_at_ms)
                FROM macro_daily_vintages w WHERE w.asset=v.asset AND w.source_id=v.source_id
                AND w.session_date=v.session_date AND w.observed_at_ms<=?)
                ORDER BY asset,source_id,session_date""",
                (cutoff,datetime.fromtimestamp((cutoff-lookback_ms)/1000,timezone.utc).date().isoformat(),cutoff)).fetchall()
        groups = {}
        for r in rows:
            if r['asset'] in self.config.assets:
                groups.setdefault((r['asset'],r['source_id']),[]).append(dict(r))
        digest = hashlib.sha256(json.dumps([dict(r) for r in rows],sort_keys=True).encode()).hexdigest()
        config_json = json.dumps(asdict(self.config),sort_keys=True)
        run_id = hashlib.sha256(f'{VERSION}:{self.exchange}:{coins}:{cutoff}:{now}:{digest}:{config_json}'.encode()).hexdigest()[:24]
        measurements, history = [], []
        for coin in coins:
            crypto = self.crypto_daily(coin,cutoff)
            for (asset,source_id),data in groups.items():
                for window in windows:
                    result = self.rolling(data,crypto,window)
                    valid = [r for r in result if r['correlation'] is not None]
                    # Compare non-overlapping endpoints for stability, not daily overlapping windows.
                    independent = []
                    for r in valid:
                        if not independent or (date.fromisoformat(r['period_end'])-date.fromisoformat(independent[-1]['period_end'])).days>=window:
                            independent.append(r)
                    signs = [1 if r['correlation']>0 else -1 if r['correlation']<0 else 0 for r in independent]
                    flips = sum(a*b<0 for a,b in zip(signs,signs[1:]))
                    last = result[-1] if result else {'period_end':None,'pairs':0,'correlation':None}
                    stale = last['period_end'] is None or cutoff-day_end_ms(last['period_end'])>stale_after_ms
                    measurements.append({'coin':coin,'asset':asset,'source_id':source_id,'window_days':window,
                        **last,'stale':stale,'status':'stale' if stale else 'ok' if last['correlation'] is not None else 'insufficient_data',
                        'source':json.loads(data[-1]['source_json']), 'stability_periods':len(independent),
                        'sign_changes':flips,'stability_status':'descriptive_only' if len(independent)<self.config.min_periods_for_stability else 'measured',
                        'nonoverlapping_periods':independent})
                    history.extend((run_id,self.exchange,coin,asset,source_id,window,r['period_end'],
                                    r['pairs'],r['correlation'],cutoff) for r in result)
        report = {'version':VERSION,'run_id':run_id,'as_of_ms':cutoff,'computed_at_ms':now,
            'shadow_only':True,'auto_applied':False,'status':'measured' if measurements else 'no_data',
            'vintage':'observed_at_or_before_as_of; historical curves are descriptive at this vintage only',
            'alignment':'provider session date vs crypto UTC day close; identical return endpoints; no interpolation',
            'windows':f'{windows[0]}/{windows[1]} calendar days, minimum {self.config.short_window_min_pairs}/{self.config.long_window_min_pairs} return pairs',
            'config':asdict(self.config),
            'missing_assets':[a for a in self.config.assets if not any(k[0]==a for k in groups)],
            'exchange':self.exchange,'measurements':measurements}
        report = annotate_report(self.store, 'macro_correlation', self.exchange, report)
        with self.store._connect() as conn:
            conn.execute('INSERT OR IGNORE INTO macro_correlation_runs VALUES (?,?,?,?)',
                         (run_id,cutoff,now,json.dumps(report,ensure_ascii=False,allow_nan=False)))
            conn.executemany('INSERT OR IGNORE INTO macro_correlations VALUES (?,?,?,?,?,?,?,?,?,?)',history)
        return report

    def status(self):
        with self.store._connect() as conn:
            rows = conn.execute('SELECT report_json FROM macro_correlation_runs ORDER BY computed_at_ms DESC,run_id DESC LIMIT 100').fetchall()
        report = next((r for r in (json.loads(row[0]) for row in rows) if r.get('exchange')==self.exchange),
                      {'status':'no_report','shadow_only':True,'exchange':self.exchange})
        collection = self.store.get_metadata('macro_collection_latest')
        return annotate_report(self.store, 'macro_correlation', self.exchange,
            {**report,'collection':json.loads(collection) if collection else None})


# ==============================================================================
# Cross-Asset Market Correlation & Exposure Alignment
# ==============================================================================

@dataclass
class CorrelationResult:
    symbol: str
    correlation: float  # [-1, 1]


def _clean_close(close: pd.Series) -> pd.Series:
    """Chuẩn hóa một chuỗi close nhưng giữ nguyên timestamp point-in-time."""
    output = pd.to_numeric(pd.Series(close), errors="coerce")
    output = output.replace([np.inf, -np.inf], np.nan).dropna()
    output = output[output > 0]
    return output[~output.index.duplicated(keep="last")].sort_index()


def compute_correlation(
    btc_close: pd.Series,
    other_close: pd.Series,
    lookback: int,
    *,
    min_observations: int = 10,
    interval_ms: int | None = None,
) -> float:
    """
    Hệ số tương quan Pearson giữa % thay đổi giá BTC và coin khác, trên
    `lookback` điểm dữ liệu gần nhất. Trả về NaN nếu không đủ dữ liệu hoặc
    một trong hai chuỗi không có biến động (std=0, vd giá đứng yên).
    Khi truyền interval_ms, cả hai index là timestamp mili giây; không
    đếm biến động bắc qua nến thiếu như một return của khung đã chọn.
    """
    aligned = pd.concat(
        [_clean_close(btc_close).rename("left"), _clean_close(other_close).rename("right")],
        axis=1,
        join="inner",
    ).dropna()
    aligned = aligned.tail(max(2, int(lookback)) + 1)
    returns = aligned.pct_change(fill_method=None)
    if interval_ms is not None:
        returns = returns.loc[aligned.index.to_series().diff().eq(interval_ms)]
    returns = returns.replace([np.inf, -np.inf], np.nan).dropna()
    if len(returns) < max(2, int(min_observations)):
        return float("nan")
    left_r = returns["left"].to_numpy(dtype=float)
    right_r = returns["right"].to_numpy(dtype=float)
    if np.std(left_r) == 0 or np.std(right_r) == 0:
        return float("nan")
    return float(np.corrcoef(left_r, right_r)[0, 1])


def exposure_correlation(correlation: float, left_side: str, right_side: str) -> float:
    """Quy đổi tương quan giá thành tương quan PnL theo hướng vị thế."""
    if not np.isfinite(correlation):
        return float("nan")
    direction = {"LONG": 1.0, "SHORT": -1.0}
    try:
        return float(correlation) * direction[str(left_side).upper()] * direction[
            str(right_side).upper()
        ]
    except KeyError as exc:
        raise ValueError("side phải là LONG hoặc SHORT") from exc


def rank_by_btc_correlation(
    btc_close: pd.Series,
    universe_closes: Dict[str, pd.Series],
    lookback: int,
    top_k: int,
    min_correlation: float,
) -> List[CorrelationResult]:
    """
    Xếp hạng các coin trong universe_closes theo ĐỘ LỚN tương quan với BTC
    (|correlation|), trả về TOP-K coin đạt ngưỡng min_correlation, sắp giảm dần.
    """
    scored: List[CorrelationResult] = []
    for symbol, close in universe_closes.items():
        try:
            corr = compute_correlation(btc_close, close, lookback)
        except Exception as e:
            log.debug(f"[{symbol}] Lỗi tính correlation với BTC: {e}")
            continue
        if not np.isnan(corr) and abs(corr) >= min_correlation:
            scored.append(CorrelationResult(symbol=symbol, correlation=corr))

    scored.sort(key=lambda r: abs(r.correlation), reverse=True)
    return scored[:top_k]

