"""Explicit public-only Demo collector for opt-in recorder research.

Default Demo-only. The explicit public-stats profile permits exactly three
unsigned BTC/ETH statistics routes at fapi.binance.com. No CCXT exchange, global
URL patch, credential, fallback, order API, proxy override or redirect.
"""
from __future__ import annotations
import asyncio
from copy import deepcopy
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import math
import time
from types import SimpleNamespace
import urllib.error
import urllib.parse
import urllib.request

from futures_demo import binance_preview as bp
from futures_demo.execution_study import integer

VERSION='demo-public-scanner-v2'
PUBLIC_STATS_ORIGIN='https://fapi.binance.com'
PUBLIC_STATS={
 '/futures/data/openInterestHist':('5m',6),
 '/futures/data/globalLongShortAccountRatio':('1h',1),
 '/futures/data/takerlongshortRatio':('15m',5),
}

def origin_for(path,public_stats=False):
    return PUBLIC_STATS_ORIGIN if public_stats and path in PUBLIC_STATS else bp.HOST
MAX_PREPROCESSING_REFILLS = 9
TF={'15m','1h','4h','1d'}
PATHS={
 '/fapi/v1/time':set(), '/fapi/v1/exchangeInfo':set(), '/fapi/v1/fundingInfo':set(),
 '/fapi/v1/klines':{'symbol','interval','limit','endTime'},
 '/fapi/v1/ticker/24hr':{'symbol'}, '/fapi/v1/premiumIndex':{'symbol'},
 '/fapi/v1/fundingRate':{'symbol','limit','endTime'},
 '/fapi/v1/depth':{'symbol','limit'},
 '/futures/data/openInterestHist':{'symbol','period','limit','endTime'},
 '/futures/data/globalLongShortAccountRatio':{'symbol','period','limit','endTime'},
 '/futures/data/takerlongshortRatio':{'symbol','period','limit','endTime'},
}


class MissingInput(bp.Reject):
    pass


@dataclass(frozen=True)
class InputFailure:
    origin: str | None
    path: str | None
    symbol: str | None
    interval: str | None
    category: str
    stage: str
    elapsed_ms: int | None = None
    http_status: int | None = None


class InputBatchError(MissingInput):
    def __init__(self, failures, message, *, unchecked_responses=0, checked_responses=0):
        super().__init__(message)
        self.failures = tuple(failures)
        self.unchecked_responses = unchecked_responses
        self.checked_responses = checked_responses

    @property
    def only_transport_timeouts(self):
        return (bool(self.failures) and self.unchecked_responses == 0
                and all(f.category == 'transport_timeout' for f in self.failures))


def number(value,*,positive=False):
    if isinstance(value,bool):raise MissingInput('Boolean is not market data')
    result=float(value)
    if not math.isfinite(result) or (positive and result<=0):raise MissingInput('Invalid market number')
    return result


def normalize_book(book):
    bids = [[number(p, positive=True), number(q, positive=True)] for p, q in book['bids']]
    asks = [[number(p, positive=True), number(q, positive=True)] for p, q in book['asks']]
    if not bids or not asks or bids[0][0] >= asks[0][0]:
        raise MissingInput('Missing/crossed Demo order book')
    return dict(bids=bids, asks=asks, timestamp=integer(book['E']), nonce=integer(book['lastUpdateId']))


def validate_request(request,*,public_stats=False):
    url=urllib.parse.urlsplit(request.full_url)
    if (url.scheme!='https' or url.netloc!=urllib.parse.urlsplit(origin_for(url.path,public_stats)).netloc or url.fragment
            or url.username or url.password or request.get_method()!='GET' or request.data is not None):
        raise bp.Reject('Demo scanner permits only exact-origin public HTTPS GET')
    if request.header_items():
        raise bp.Reject('Scanner requests cannot carry caller headers or credentials')
    q=urllib.parse.parse_qs(url.query,strict_parsing=True)
    if url.path not in PATHS or set(q)!=PATHS[url.path] or any(len(v)!=1 for v in q.values()):
        raise bp.Reject('Demo scanner endpoint/query is outside its fixed allowlist')
    if public_stats and url.path in PUBLIC_STATS:
        period,limit=PUBLIC_STATS[url.path]
        if q.get('period')!=[period] or q.get('limit')!=[str(limit)]:raise bp.Reject('Public statistics query differs from the approved baseline scope')
    if 'symbol' in q and q['symbol'][0] not in bp.SYMBOLS:raise bp.Reject('Demo scanner is BTC/ETH only')
    if 'interval' in q and q['interval'][0] not in TF:raise bp.Reject('Unsupported Demo timeframe')
    if 'period' in q and q['period'][0] not in {'5m','15m','30m','1h','2h','4h','6h','12h','1d'}:raise bp.Reject('Unsupported Demo period')
    if 'limit' in q and not 1<=int(q['limit'][0])<=1000:raise bp.Reject('Demo request exceeds bounded limit')
    if 'endTime' in q and int(q['endTime'][0])<0:raise bp.Reject('Invalid Demo cutoff')
    return url


class PublicClient:
    def __init__(self,*,public_stats=False):
        self.public_stats=bool(public_stats);self.requests=[];self.first_observed={};self.latest={}
    def get(self, path, **params):
        receipt = {}
        try:
            return self._read(path, params, receipt)
        finally:
            self._record(receipt)

    def _record(self, item):
        if not item:
            return
        self.requests.append(item)
        if item.get('status') != 200 or 'error' in item:
            return
        origin, path, symbol = item['source'], item['path'], item['query'].get('symbol')
        for row in item['row_observations']:
            key = (origin, path, symbol, row['source_ms'], row['row_sha256'])
            row['first_observed_ms'] = self.first_observed.setdefault(key, item['received_ms'])
        self.latest[(path, symbol)] = deepcopy(item)

    def _read(self, path, params, item):
        query=urllib.parse.urlencode(params)
        origin=origin_for(path,self.public_stats)
        request=urllib.request.Request(origin+path+('?' +query if query else ''),method='GET')
        def failure(category, stage, elapsed=None, status=None):
            return InputFailure(origin, path, params.get('symbol'), params.get('interval'),
                                category, stage, elapsed, status)

        try:
            validate_request(request,public_stats=self.public_stats)
        except (ValueError, TypeError) as error:
            raise InputBatchError([failure('scope', 'validate_request')], str(error)) from None
        item.update(source=origin,method='GET',credentials_sent=False,path=path,query=params,sent_ms=time.time_ns()//1000000)
        timeout = 15 if path == "/fapi/v1/time" else 8
        started = time.monotonic()
        stage = "open"
        try:
            # Uses the approved environment transport as-is. No proxy selection,
            # Host rewrite or alternate route is provided by this adapter.
            with urllib.request.build_opener(bp.NoRedirect()).open(request,timeout=timeout) as response:
                if response.status != 200:
                    item['status'] = response.status
                    raise InputBatchError([failure('http', stage, status=response.status)],
                                          f'{path}: unexpected HTTP {response.status}')
                stage = "read"
                raw=response.read(4*1024*1024+1)
                if len(raw)>4*1024*1024:raise MissingInput('Demo response exceeds bound')
                item.update(status=response.status,response_sha256=sha256(raw).hexdigest(),response_bytes=len(raw),
                            content_type=response.headers.get('Content-Type'))
                stage = "decode"
                payload=json.loads(raw)
                item['received_ms']=time.time_ns()//1000000
                observations=[]
                if path in PUBLIC_STATS and isinstance(payload,list):
                    for row in payload:
                        stamp=integer(row['timestamp']);fingerprint=sha256(json.dumps(row,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
                        observations.append(dict(source_ms=stamp,row_sha256=fingerprint))
                item['row_observations']=observations
                if isinstance(payload,dict):
                    stamp_key={'/fapi/v1/time':'serverTime','/fapi/v1/depth':'E','/fapi/v1/ticker/24hr':'closeTime','/fapi/v1/premiumIndex':'time'}.get(path)
                    if stamp_key:
                        item['source_ms']=integer(payload[stamp_key]);item['source_timestamp_field']=stamp_key
                        item['event_to_receive_ms_uncalibrated']=item['received_ms']-item['source_ms']
                return payload
        except urllib.error.HTTPError as error:
            item['status']=error.code
            raise InputBatchError([failure('http', stage, status=error.code)], f'{path}: Demo HTTP {error.code}; no fallback') from None
        except (OSError,ValueError,KeyError,TypeError) as error:
            reason = getattr(error, "reason", error)
            elapsed = round((time.monotonic() - started) * 1000)
            item.update(error=type(error).__name__, reason_class=type(reason).__name__,
                        stage=stage, elapsed_ms=elapsed)
            if stage in {"open", "read"} and isinstance(reason, TimeoutError):
                raise InputBatchError([failure('transport_timeout', stage, elapsed)], f'{path}: Demo timeout during {stage} after {elapsed} ms; no fallback') from None
            category = 'transport_other' if isinstance(error, OSError) else 'validation'
            raise InputBatchError([failure(category, stage, elapsed)], f'{path}: Demo {type(error).__name__}; no fallback') from None
        finally:
            item.setdefault('received_ms',time.time_ns()//1000000)


class DemoPublicCollector:
    public_only=True
    market_data_origin=bp.HOST
    adapter_version=VERSION

    def __init__(self,client=None,*,public_stats=False,refill_inputs=False,verify_premium_timeout=False,metadata_first=False):
        self.metadata_first = metadata_first
        self.verify_premium_timeout = verify_premium_timeout
        self.refill_inputs = refill_inputs
        self.refilled = []
        self.public_stats=bool(public_stats)
        self.statistics_origin=PUBLIC_STATS_ORIGIN if self.public_stats else bp.HOST
        self.client=client or PublicClient(public_stats=self.public_stats);self._semaphore=asyncio.Semaphore(3)
        self._lock=asyncio.Lock();self._snapshot=None;self._missing=[];self._failures=()
        # Compatibility metadata only, deliberately no exchange HTTP methods.
        self.exchange=SimpleNamespace(options={},timeout=8000,apiKey=None,secret=None)
        self.clock_skew_ms=None

    async def close(self):pass

    def audit(self):
        return dict(origin=bp.HOST,statistics_origin=self.statistics_origin,public_stats_opt_in=self.public_stats,adapter=VERSION,ready=self._snapshot is not None,
            preprocessing_refill=deepcopy(self.refilled),metadata_first=self.metadata_first,missing_inputs=list(self._missing),input_failures=[asdict(f) for f in self._failures],requests=deepcopy(self.client.requests),
            ccxt_exchange_constructed=False,production_fallback=False)

    async def _get(self, path, **params):
        if not isinstance(self.client, PublicClient):
            # Offline injected collectors keep their existing adapter interface.
            async with self._semaphore:
                return await asyncio.to_thread(self.client.get, path, **params)

        # The synchronous worker owns only this receipt. Cancellation discards
        # it, and the slot stays reserved until the actual worker finishes.
        receipt = {}
        await self._semaphore.acquire()
        try:
            worker = asyncio.get_running_loop().run_in_executor(
                None, self.client._read, path, params, receipt)
        except BaseException:
            self._semaphore.release()
            raise

        def release(completed):
            self._semaphore.release()
            if not completed.cancelled():
                completed.exception()

        worker.add_done_callback(release)
        try:
            value = await asyncio.shield(worker)
        except asyncio.CancelledError:
            raise
        except Exception:
            self.client._record(receipt)
            raise
        self.client._record(receipt)
        return value

    async def _batch(self, specs, *, refill=False, partial=None, prior_unchecked=0):
        results = await asyncio.gather(*(self._get(path, **query) for _, path, query in specs),
                                       return_exceptions=True)
        data, failures, messages, missing = {}, [], [], []
        for (key, path, query), value in zip(specs, results):
            if isinstance(value, asyncio.CancelledError):
                raise value
            if isinstance(value, Exception):
                missing.append((key, path, query))
                messages.append(f'{key}: {value}')
                if isinstance(value, InputBatchError):
                    failures.extend(value.failures)
                else:
                    failures.append(InputFailure(origin_for(path, self.public_stats), path,
                        query.get('symbol'), query.get('interval'), 'unclassified', 'collect'))
            else:
                data[key] = value
        if refill and failures and all(f.category == 'transport_timeout' for f in failures):
            if any('endTime' not in query for _, _, query in missing):
                raise InputBatchError(failures, 'Preprocessing refill requires a frozen cutoff: ' + '; '.join(messages),
                                      unchecked_responses=prior_unchecked+len(data))
            if len(missing) > MAX_PREPROCESSING_REFILLS:
                raise MissingInput('Preprocessing refill budget exceeded: ' + '; '.join(messages))
            # Only the one pre-processing batch per cycle enables this path.
            # Preserve its typed failures and exact request identities for audit.
            for index in range(0, len(missing), 3):
                wave = missing[index:index+3]
                self.refilled.extend(dict(path=path, query=dict(query), source=origin_for(path, self.public_stats))
                                     for _, path, query in wave)
                try:
                    data.update(await self._batch(wave))
                except InputBatchError as error:
                    raise MissingInput('Preprocessing refill exhausted: ' + str(error)) from error
            return data
        if failures:
            if partial is not None:
                partial.update(data)
            # Normalization occurs after all required responses arrive. A
            # returned sibling may still contain invalid market data.
            raise InputBatchError(failures, '; '.join(messages), unchecked_responses=prior_unchecked+len(data))
        return data

    def _response_evidence(self, specs, start, initial):
        # Only completed GETs issued by this cycle. Key on the entire query:
        # four kline timeframes share a path and symbol.
        def key(path, query):
            return path, tuple(sorted(query.items()))
        expected = {key(path, query) for _, path, query in specs}
        evidence = {}
        for item in self.client.requests[start:]:
            if item.get('status') != 200 or 'error' in item:
                continue
            path, query = item['path'], item['query']
            identity = key(path, query)
            if (identity not in expected or identity in evidence
                    or item['source'] != origin_for(path, self.public_stats)
                    or item['method'] != 'GET' or item['credentials_sent'] is not False
                    or not item.get('response_sha256')
                    or not item['sent_ms'] <= item['received_ms'] <= time.time_ns() // 1000000):
                raise MissingInput('Invalid preprocessing response provenance')
            for row in item['row_observations']:
                close = row['source_ms'] + (900000 if path.endswith('takerlongshortRatio') else 0)
                if close <= initial and not close <= row['first_observed_ms'] <= item['received_ms']:
                    raise MissingInput('Invalid first-observed time for selected statistics')
            evidence[identity] = {field: deepcopy(item[field]) for field in (
                'source', 'path', 'query', 'sent_ms', 'received_ms', 'response_sha256', 'row_observations')}
        if evidence.keys() != expected:
            raise MissingInput('Incomplete preprocessing response provenance')
        return list(evidence.values())

    async def get_server_time_ms(self,*,force=False):
        # One atomic input cohort before scoring. Later methods use only this
        # cohort, never a newly fetched future candle or a stale prior cohort.
        async with self._lock:
            self._snapshot=None;self._missing=[];self._failures=()
            self.refilled = []
            try:return await self._prepare()
            except InputBatchError as error:
                self._failures = error.failures
                self._missing = [str(error)]
                raise
            except Exception as error:
                self._snapshot=None
                if not self._missing:self._missing=[str(error)]
                raise MissingInput('Demo inputs unavailable: '+'; '.join(self._missing)) from None

    async def _prepare(self):
        from config import TIMEFRAMES,FUNDING,LIQUIDITY
        if set(TIMEFRAMES.timeframes)!=TF:raise MissingInput('Demo adapter requires the unchanged four timeframe configuration')
        initial=integer((await self._get('/fapi/v1/time'))['serverTime'])
        if self.metadata_first and initial <= 0:
            raise MissingInput('Invalid Demo server time before metadata')
        volatile=[];book_specs=[]
        metadata_specs = [('info','/fapi/v1/exchangeInfo',{}),('funding_info','/fapi/v1/fundingInfo',{})]
        specs = []
        for raw in sorted(bp.SYMBOLS):
            for tf in TIMEFRAMES.timeframes:
                specs.append(((raw,'bar',tf),'/fapi/v1/klines',dict(symbol=raw,interval=tf,limit=TIMEFRAMES.ohlcv_limit,endTime=initial)))
            volatile += [((raw,'ticker'),'/fapi/v1/ticker/24hr',dict(symbol=raw)),
                         ((raw,'premium'),'/fapi/v1/premiumIndex',dict(symbol=raw))]
            book_specs.append(((raw,'book'),'/fapi/v1/depth',dict(symbol=raw,limit=LIQUIDITY.order_book_limit)))
            specs += [((raw,'funding'),'/fapi/v1/fundingRate',dict(symbol=raw,limit=FUNDING.history_limit,endTime=initial)),
                      ((raw,'oi'),'/futures/data/openInterestHist',dict(symbol=raw,period='5m',limit=6,endTime=initial)),
                      ((raw,'ls'),'/futures/data/globalLongShortAccountRatio',dict(symbol=raw,period='1h',limit=1,endTime=initial)),
                      ((raw,'taker'),'/futures/data/takerlongshortRatio',dict(symbol=raw,period=LIQUIDITY.taker_flow_period,limit=LIQUIDITY.taker_flow_limit+1,endTime=initial))]
        receipt_start = len(self.client.requests)
        preprocessing = metadata_specs + specs
        data, metadata_evidence, capture_rules = {}, [], None
        if self.metadata_first:
            # Both metadata requests precede the rest of the cohort. A failure
            # with a received sibling is still unverified, so it cannot recover.
            data = await self._batch(metadata_specs)
            metadata_evidence = self._response_evidence(metadata_specs, receipt_start, initial)
            capture_rules = {symbol: bp.rules_for(data['info'], symbol) for symbol in bp.SYMBOLS}
            for rules in capture_rules.values():
                for name, fields in [('PRICE_FILTER', ('minPrice', 'maxPrice', 'tickSize')),
                                     ('LOT_SIZE', ('minQty', 'maxQty', 'stepSize')),
                                     ('MIN_NOTIONAL', ('notional',))]:
                    for field in fields:
                        bp.dec(rules[name][field])
            funding_rows = data['funding_info']
            if not isinstance(funding_rows, list):
                raise MissingInput('Invalid Demo funding metadata')
            seen_symbols = set()
            for row in funding_rows:
                symbol = row['symbol']
                if not isinstance(symbol, str) or symbol in seen_symbols:
                    raise MissingInput('Invalid or repeated Demo funding metadata symbol')
                seen_symbols.add(symbol)
                if symbol in bp.SYMBOLS:
                    number(row['fundingIntervalHours'], positive=True)
        data.update(await self._batch(specs if self.metadata_first else preprocessing,
                                     refill=self.refill_inputs, prior_unchecked=len(data)))
        evidence = self._response_evidence(preprocessing, receipt_start, initial) if self.refilled else []
        if self.verify_premium_timeout:
            partial = {}
            try:
                data.update(await self._batch(volatile, partial=partial,
                                              prior_unchecked=len(data) if self.metadata_first else 0))
            except InputBatchError as error:
                await self._inspect_premium_timeout(error, data, partial, preprocessing + volatile, receipt_start, initial)
                raise
        else:
            data.update(await self._batch(volatile, prior_unchecked=len(data) if self.metadata_first else 0))
        # Keep depth 100 unchanged. Fetch both books and the final clock in
        # the same bounded batch AFTER slower inputs, avoiding a whole REST
        # clock round-trip after the books. No age gate or timestamp is relaxed.
        final_specs=book_specs+[('clock','/fapi/v1/time',{})]
        clock_before=time.time_ns()//1000000
        data.update(await self._batch(final_specs, prior_unchecked=len(data) if self.metadata_first else 0))
        clock_after=time.time_ns()//1000000
        cutoff=integer(data['clock']['serverTime'])
        if cutoff < initial:
            raise MissingInput('Demo server time moved backwards')
        book_times = [integer(data[key]['E']) for key, _, _ in book_specs]
        final_attempt = 1
        if max(book_times) > cutoff and min(book_times) >= cutoff - 2000:
            # Reject malformed first responses even when their clocks straddle.
            for key, _, _ in book_specs:
                normalize_book(data[key])
            clock_before = time.time_ns() // 1000000
            replacement = await self._batch(final_specs, prior_unchecked=len(data) if self.metadata_first else 0)
            clock_after = time.time_ns() // 1000000
            refreshed = integer(replacement['clock']['serverTime'])
            if refreshed < cutoff:
                raise MissingInput('Demo server time moved backwards')
            data.update(replacement)
            cutoff = refreshed
            final_attempt = 2
        clock_request=getattr(self.client,'latest',{}).get(('/fapi/v1/time',None),{})
        clock_before=clock_request.get('sent_ms',clock_before)
        clock_after=clock_request.get('received_ms',clock_after)
        if cutoff<initial:raise MissingInput('Demo server time moved backwards')
        self.clock_skew_ms=cutoff-(clock_before+clock_after)//2
        if self._missing:raise MissingInput('Required endpoint unavailable')
        bundles, derivatives, books, flows = self._normalize(data, initial, cutoff, self.clock_skew_ms)
        self._snapshot=dict(capture_rules=capture_rules,metadata_evidence=metadata_evidence,refill_evidence=evidence,as_of_ms=cutoff,final_batch_attempt=final_attempt,input_cutoff_ms=initial,bundles=bundles,derivatives=derivatives,books=books,flows=flows)
        return cutoff

    async def _inspect_premium_timeout(self, error, data, partial, specs, start, initial):
        if not error.failures or any(
                f.category != 'transport_timeout' or f.origin != bp.HOST
                or f.path != '/fapi/v1/premiumIndex' or f.symbol not in bp.SYMBOLS
                for f in error.failures):
            return
        omitted = {f.symbol for f in error.failures}
        if len(omitted) != len(error.failures) or set(partial) != {
                key for key, path, query in specs if path in {
                    '/fapi/v1/ticker/24hr', '/fapi/v1/premiumIndex'}
                and not (path == '/fapi/v1/premiumIndex' and query['symbol'] in omitted)}:
            return
        completed = {**data, **partial}
        try:
            checked = [spec for spec in specs if spec[0] in completed]
            self._response_evidence(checked, start, initial)
            # A distinct Demo clock read certifies data ages for this rejected
            # cycle. No marks, books, or normalized state are carried forward.
            before = time.time_ns() // 1_000_000
            cutoff = integer((await self._get('/fapi/v1/time'))['serverTime'])
            after = time.time_ns() // 1_000_000
            if cutoff < initial:
                raise MissingInput('Demo verification clock moved backwards')
            clock_skew = cutoff - (before + after) // 2
            self._normalize(completed, initial, cutoff, clock_skew, missing_premiums=omitted)
        except InputBatchError as invalid:
            raise InputBatchError([*error.failures, *invalid.failures], str(error) + '; ' + str(invalid),
                                  unchecked_responses=len(completed)) from None
        except Exception as invalid:
            failure = InputFailure(None, None, None, None, 'unclassified', 'verify_premium_timeout')
            raise InputBatchError([*error.failures, failure], str(error) + '; ' + str(invalid),
                                  unchecked_responses=len(completed)) from None
        raise InputBatchError(error.failures, str(error) + '; received inputs passed verification',
                              checked_responses=len(completed))

    def _normalize(self, data, initial, cutoff, clock_skew, *, missing_premiums=frozenset()):
        import pandas as pd
        from config import TIMEFRAMES,LIQUIDITY,DATA_QUALITY,INDICATORS
        from learning.data_quality import sanitize_closed_ohlcv
        from _collector_models import SymbolMarketData
        from _collector_metadata import market_execution_rules
        from _collector_derivatives import funding_context
        from derivative_observer import normalize_oi_history
        from taker_flow import normalize_taker_flow

        verify_only = bool(missing_premiums)
        freshness_time = cutoff if self.refilled or verify_only else initial
        funding_info={row['symbol']:row for row in data['funding_info']}
        market_info={row['symbol']:row for row in data['info']['symbols']}
        bundles={};derivatives={};books={};flows={}
        validation_failures = []
        for raw,canonical in bp.SYMBOLS.items():
            path, interval = '/fapi/v1/exchangeInfo', None
            try:
                info=market_info[raw]
                if info['status']!='TRADING' or info['contractType']!='PERPETUAL' or info['quoteAsset']!='USDT':raise MissingInput('Missing active USDT perpetual')
                bundle=SymbolMarketData(symbol=canonical,as_of_ms=initial,clock_skew_ms=clock_skew)
                for tf in TIMEFRAMES.timeframes:
                    path, interval = '/fapi/v1/klines', tf
                    rows=data[(raw,'bar',tf)]
                    if not isinstance(rows,list) or not rows:raise MissingInput('Missing candles '+tf)
                    for row in rows:integer(row[0])
                    frame=pd.DataFrame([r[:6] for r in rows],columns=['timestamp','open','high','low','close','volume'])
                    frame['timestamp']=pd.to_datetime(frame['timestamp'],unit='ms',utc=True);frame.set_index('timestamp',inplace=True)
                    frame=frame.astype(float)
                    clean,quality=sanitize_closed_ohlcv(frame,tf,now_ms=initial,grace_ms=DATA_QUALITY.candle_close_grace_ms,
                        min_rows=max(60,INDICATORS.ema_slow+5),stale_after_intervals=DATA_QUALITY.stale_after_intervals,
                        max_missing_ratio=DATA_QUALITY.max_missing_ratio,max_gap_intervals=DATA_QUALITY.max_gap_intervals,
                        alignment_tolerance_ms=DATA_QUALITY.alignment_tolerance_ms,clock_skew_ms=clock_skew)
                    if clean is None or not quality.valid:raise MissingInput('Invalid/insufficient closed candles '+tf+': '+str(quality.issues))
                    bundle.ohlcv[tf]=clean;bundle.quality_reports[tf]=quality
                path, interval = '/fapi/v1/ticker/24hr', None
                ticker=data[(raw,'ticker')]
                if ticker['symbol']!=raw or not 0<integer(ticker['closeTime'])<=cutoff or cutoff-integer(ticker['closeTime'])>60000:raise MissingInput('Ticker source timestamp invalid')
                bundle.last_price=number(ticker['lastPrice'],positive=True)
                bundle.quote_volume_24h=number(ticker['quoteVolume'])
                bundle.price_change_pct_24h=number(ticker['priceChangePercent']);bundle.last_price_source_ms=integer(ticker['closeTime'])
                if bundle.quote_volume_24h<0:raise MissingInput('Negative ticker volume')
                path = '/fapi/v1/exchangeInfo'
                metadata=SimpleNamespace(market=lambda symbol:dict(info=info,contractSize=1,limits={}))
                bundle.execution_rules=market_execution_rules(metadata,canonical)
                path = '/fapi/v1/premiumIndex'
                premium = None
                if raw not in missing_premiums:
                    premium=data[(raw,'premium')]
                    if premium['symbol']!=raw or not 0<integer(premium['time'])<=cutoff or cutoff-integer(premium['time'])>60000:raise MissingInput('Premium/funding source time missing/stale')
                    for field in ['markPrice','indexPrice']:number(premium[field],positive=True)
                    number(premium['lastFundingRate'])
                    if integer(premium['nextFundingTime'])<=cutoff:raise MissingInput('Next funding time unavailable')
                path = '/fapi/v1/fundingRate'
                history=[]
                for row in data[(raw,'funding')]:
                    if row['symbol']!=raw or not 0<integer(row['fundingTime'])<=initial:raise MissingInput('Funding history is future/unscoped')
                    history.append(dict(funding_time_ms=integer(row['fundingTime']),funding_rate=number(row['fundingRate']),mark_price=number(row['markPrice'],positive=True)))
                if len(history)<2 or any(b['funding_time_ms']<=a['funding_time_ms'] for a,b in zip(history,history[1:])):raise MissingInput('Funding history missing/invalid; no assumed interval')
                path = None  # Funding validation combines several responses.
                funding_metadata = funding_info.get(raw)
                if verify_only and funding_metadata is not None:
                    number(funding_metadata['fundingIntervalHours'], positive=True)
                context=funding_context(None,premium,funding_metadata,history)
                if context['funding_interval_source']=='default' or number(context['funding_interval_hours'])<=0:raise MissingInput('Funding interval has no Demo evidence')
                expected_settlement = history[-1]['funding_time_ms'] + context['funding_interval_hours']*3600000
                if freshness_time > expected_settlement + 15000:
                    raise MissingInput('Settled funding history is stale')
                if raw in missing_premiums and cutoff >= expected_settlement:
                    raise MissingInput('Funding boundary cannot be verified without the current premium')
                path = '/futures/data/openInterestHist'
                if any(r.get('symbol',raw)!=raw for r in data[(raw,'oi')]):raise MissingInput('OI symbol mismatch')
                if any(integer(r['timestamp'])>initial for r in data[(raw,'oi')]):raise MissingInput('OI is future relative to frozen request cutoff')
                oi=normalize_oi_history([dict(timestamp=r['timestamp'],openInterestAmount=r['sumOpenInterest'],openInterestValue=r['sumOpenInterestValue']) for r in data[(raw,'oi')]],now_ms=cutoff)
                if oi['quality']!='valid' or cutoff-oi['source_time_ms']>360000:raise MissingInput('OI history missing/incomplete/stale')
                path = '/futures/data/globalLongShortAccountRatio'
                ls=data[(raw,'ls')]
                if not ls or not 0<integer(ls[-1]['timestamp'])<=initial or freshness_time-integer(ls[-1]['timestamp'])>7200000:raise MissingInput('Long/short ratio timestamp missing/stale')
                if any(r.get('symbol',raw)!=raw for r in ls):raise MissingInput('Long/short symbol mismatch')
                ratio=number(ls[-1]['longShortRatio'])
                if ratio<0:raise MissingInput('Invalid long/short ratio')
                path = '/futures/data/takerlongshortRatio'
                if any(r.get('symbol',raw)!=raw for r in data[(raw,'taker')]):raise MissingInput('Taker symbol mismatch')
                flow=normalize_taker_flow(canonical,data[(raw,'taker')],LIQUIDITY.taker_flow_period,LIQUIDITY.taker_flow_limit,initial)
                if (self.refilled or verify_only) and flow is not None and cutoff-flow.window_end_ms > 900000+60000:
                    raise MissingInput('Taker flow expired during refill')
                if flow is None:raise MissingInput('Missing complete closed taker flow; no neutral substitute')
                if not verify_only:
                    path = '/fapi/v1/depth'
                    book=data[(raw,'book')]
                    if not 0<integer(book['E'])<=cutoff or cutoff-integer(book['E'])>2000:raise MissingInput(f"Book source timestamp missing/stale (source_ms={integer(book['E'])}, cutoff_ms={cutoff}, age_ms={cutoff-integer(book['E'])}, maximum_ms=2000)")
                    books[canonical] = normalize_book(book)
                derivatives[canonical]=dict(**context,open_interest=oi['oi'],open_interest_change_pct=oi['oi_change_pct'],oi_observation=oi,long_short_ratio=ratio)
                bundles[canonical]=bundle;flows[canonical]=flow
            except (ValueError,TypeError,KeyError,IndexError) as error:
                validation_failures.append(InputFailure(origin_for(path, self.public_stats) if path else None,
                    path, raw, interval, 'validation', 'normalize'))
                self._missing.append(f'{raw}: {error}')
        if validation_failures:
            raise InputBatchError(validation_failures, '; '.join(self._missing))
        return bundles, derivatives, books, flows

    def _check(self,symbols):
        if self._snapshot is None:raise MissingInput('Demo input cohort is not ready')
        if any(s not in bp.SYMBOLS.values() for s in symbols):raise MissingInput('Demo collector is BTC/ETH only')
        return self._snapshot

    def cohort_provenance(self):
        if self._snapshot is None:return dict(ready=False,statistics_origin=self.statistics_origin)
        initial=self._snapshot['input_cutoff_ms'];rows=[]
        for raw in bp.SYMBOLS:
            for path,(period,_) in PUBLIC_STATS.items():
                item=getattr(self.client,'latest',{}).get((path,raw),{})
                selected=[o for o in item.get('row_observations',[]) if o['source_ms']<=initial
                    and (path!='/futures/data/takerlongshortRatio' or o['source_ms']+900000<=initial)]
                rows.append(dict(symbol=raw,path=path,source=origin_for(path,self.public_stats),request_cutoff_ms=initial,
                    response_received_ms=item.get('received_ms'),source_age_ms=initial-max((r['source_ms'] for r in selected),default=initial),
                    selected_rows=deepcopy(selected)))
        final_inputs = []
        for path, symbol in [('/fapi/v1/time', None), *(('/fapi/v1/depth', s) for s in bp.SYMBOLS)]:
            item = getattr(self.client, 'latest', {}).get((path, symbol), {})
            final_inputs.append(dict(path=path, symbol=symbol, source=bp.HOST,
                **{key: item.get(key) for key in ('sent_ms', 'received_ms', 'source_ms', 'response_sha256')}))
        provenance = dict(ready=True,refill_evidence=deepcopy(self._snapshot.get('refill_evidence', [])),preprocessing_refill=deepcopy(self.refilled),input_cutoff_ms=initial,statistics_origin=self.statistics_origin,inputs=rows,
                          final_batch_attempt=self._snapshot['final_batch_attempt'], final_inputs=final_inputs)
        if self.metadata_first:
            provenance['metadata_evidence'] = deepcopy(self._snapshot['metadata_evidence'])
        return provenance

    def capture_rules(self, *, as_of_ms):
        cohort = self._check(bp.SYMBOLS.values())
        if as_of_ms != cohort['as_of_ms'] or cohort['capture_rules'] is None:
            raise MissingInput('Capture rules require the current metadata cohort')
        return deepcopy(cohort['capture_rules'])

    async def fetch_universe(self,symbols,include_derivatives=True,*,as_of_ms=None):
        cohort=self._check(symbols)
        if as_of_ms!=cohort['as_of_ms']:raise MissingInput('Unmatched Demo cutoff; no future or stale cohort reuse')
        result={s:deepcopy(cohort['bundles'][s]) for s in symbols}
        if include_derivatives:
            for symbol,bundle in result.items():
                for key,value in cohort['derivatives'][symbol].items():
                    if hasattr(bundle,key):setattr(bundle,key,deepcopy(value))
        return result

    async def fetch_derivatives(self,symbols):
        return {s:deepcopy(self._check(symbols)['derivatives'][s]) for s in symbols}

    async def fetch_order_books(self,symbols,limit=100):
        return {s:deepcopy(self._check(symbols)['books'][s]) for s in symbols}

    async def fetch_taker_volume_flows(self,symbols):
        return {s:deepcopy(self._check(symbols)['flows'][s]) for s in symbols}
