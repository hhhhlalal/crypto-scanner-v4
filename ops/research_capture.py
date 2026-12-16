"""Bounded public-market capture into an isolated shadow database and cohort."""
from __future__ import annotations

import asyncio
from dataclasses import asdict, replace
import json
import math
import os
import subprocess
import uuid
from pathlib import Path
import time

import aiohttp

from config import EXCHANGE, LEARNING, LIVE_PRICES, PAPER_PORTFOLIO, PAPER_TRACKER, TRADE_LIFECYCLE
from config.execution import EXECUTION
from config.router import ROUTER
from learning.research.cohort import digest, encode, engine_fingerprint, freeze_cohort
from learning.capture.market_session import SESSION, PartWriter, write_json


def captured_opportunity(item, bundle, liquidity, received_ms):
    """Adapt every producer observation; rejected and missing records are retained."""
    from learning.features.candle_context import closed_context
    history = getattr(bundle, 'ohlcv', {}).get('5m')
    rows = []
    if history is not None:
        for stamp, row in history.tail(32).iterrows():
            event_time = int(stamp.timestamp()*1000)
            if event_time + 300_000 <= item['signal_time_ms']:
                rows.append({'event_time_ms': event_time,
                    **{key: float(row[key]) for key in ('open', 'high', 'low', 'close', 'volume')}})
    return {'kind': 'opportunity', 'received_ms': received_ms, 'event_ms': item['signal_time_ms'],
        **{key: item[key] for key in ('candle_close_ms', 'data_as_of_ms', 'feature_available_at_ms',
            'tide', 'confluence_factors', 'wave_screens_confirmed', 'rsi', 'producer_version',
            'features', 'side', 'flow') if key in item},
        'regime_snapshot': item['regime'],
        'opportunity_id': item['opportunity_id'], 'candidate_id': item['candidate_id'],
        'symbol': item['symbol'], 'exchange': item['exchange'], 'status': item['status'],
        'method': item['method'], 'regime': item['regime'].get('combined_regime'),
        'regime_version': item['regime_version'], 'plan': item['plan'], 'confirmed': item['status'] == 'accepted',
        'history': rows, 'candle_context': closed_context(rows, item['signal_time_ms']),
        'metadata': {'observed_at_ms': item['signal_time_ms'],
            'source': 'public_market_observation', 'max_leverage': bundle.max_leverage,
            'execution_rules': bundle.execution_rules,
            'spread_bps': getattr(liquidity, 'spread_bps', None),
            'imbalance': getattr(liquidity, 'imbalance', None),
            'bid_depth_notional': getattr(liquidity, 'bid_notional', None),
            'ask_depth_notional': getattr(liquidity, 'ask_notional', None),
            'funding_rate': bundle.funding_rate, 'funding_rate_mean': bundle.funding_rate_mean,
            'funding_interval_hours': bundle.funding_interval_hours,
            'next_funding_time_ms': bundle.next_funding_time_ms,
            'funding_source_ms': bundle.mark_price_source_ms}}


def book_event(payload, contracts, received_ms):
    row = payload.get('data', payload) if isinstance(payload, dict) else None
    if not isinstance(row, dict) or row.get('e') != 'bookTicker' or row.get('s') not in contracts:
        return None
    from learning.execution.quotes import executable_quote
    quote = executable_quote({'bid': row.get('b'), 'ask': row.get('a'), 'bid_qty': row.get('B'),
        'ask_qty': row.get('A'), 'event_ms': row.get('E'), 'update_id': row.get('u'),
        'received_ms': received_ms, 'source': 'book_ws', 'exchange': 'binance',
        'contract': row['s']}, received_ms, EXECUTION)
    if quote is None:
        return None
    try:
        quantities = [quote['bid_qty'], quote['ask_qty']]
        if any(isinstance(value, bool) for value in quantities):
            return None
        bid_qty, ask_qty = map(float, quantities)
        if not all(math.isfinite(value) and value > 0 for value in (bid_qty, ask_qty)):
            return None
    except (TypeError, ValueError, OverflowError):
        return None
    quote.update(bid_qty=bid_qty, ask_qty=ask_qty)
    return {**quote, 'kind': 'quote', 'symbol': contracts[row['s']]}


def _capture_scope(requested):
    """Bind each websocket stream to one USD-M perpetual and one replay name."""
    from learning.sources.contract_identity import contract_identity
    from market.live_prices import contract_id

    contracts, ccxt_symbols = {}, []
    for raw in requested:
        identity = contract_identity(EXCHANGE.exchange_id, raw)
        if (not identity or identity["kind"] != "linear_perpetual"
                or identity["settle"] != "USDT"):
            raise ValueError("Expected a Binance USDT perpetual")
        full = identity["contract"]
        symbol = full.removesuffix(":USDT")
        stream = contract_id("binance", full)
        # Reject display aliases that would send the socket and REST to different markets.
        if not stream or stream != symbol.replace("/", "") or stream in contracts:
            raise ValueError("Ambiguous or repeated Binance contract")
        contracts[stream] = symbol
        ccxt_symbols.append(full)
    return contracts, ccxt_symbols


async def capture_public_market(output_directory, symbols, *, duration_seconds=60, config=ROUTER,
                                max_events=50_000, part_events=None, observe_seconds=300, scalp_rsi=False):
    """Capture all scoped book quotes without orders, trade allocation or notifications."""
    if not 1 <= duration_seconds <= 3600 or type(max_events) is not int or max_events < 1:
        raise ValueError('Capture duration or event budget is invalid')
    continuous = part_events is not None
    if scalp_rsi and (continuous or type(observe_seconds) is not int or observe_seconds < 60):
        raise ValueError('Scalp capture requires a separate cohort and at least 60s between scans')
    if continuous and (type(duration_seconds) is not int or type(observe_seconds) is not int
                       or observe_seconds < 1 or type(part_events) is not int or part_events < 1):
        raise ValueError('Invalid session timing or rotation')
    requested = list(symbols)
    if not 1 <= len(requested) <= min(config.max_symbols, 10):
        raise ValueError('Capture needs 1 to 10 symbols within the observation budget')
    if EXCHANGE.testnet or EXCHANGE.exchange_id not in ('binance', 'binanceusdm'):
        raise ValueError('Capture supports public Binance USD-M production market data only')
    contracts, ccxt_symbols = _capture_scope(requested)
    symbols = list(contracts.values())
    path = Path(output_directory).resolve()
    path.mkdir(parents=True, exist_ok=False)
    from data_collector import DataCollector
    from learning.store import LearningStore
    from learning.capture.market_router import ShadowRecorder, observe_market, prepare_evidence_cells, route
    from market.liquidity import analyze_order_book
    from scanner.scalp_execution import ScalpExecutionService
    from market.technical import analyze_symbol
    from config import SCALP
    from learning.research.scalp_observation import VERSION as RSI_VERSION, observe_scalp
    recorder = ShadowRecorder(LearningStore(str(path / 'shadow.db')),
                              config=replace(config, enabled=True, mode='shadow'))
    collector = DataCollector(public_only=True)
    events, issues, quotes, opportunities_count = [], [], 0, 0
    configs = {'portfolio': asdict(PAPER_PORTFOLIO), 'learning': asdict(LEARNING),
               'execution': asdict(EXECUTION), 'tracker': asdict(PAPER_TRACKER),
               'policy': asdict(TRADE_LIFECYCLE), 'live_prices': asdict(LIVE_PRICES)}
    stress = {'latency_ms': 250, 'depth_multiplier': .5}
    if scalp_rsi:
        stress['order_latency_ms'] = 250
    connected = asyncio.Event()
    feed_window = {}
    schedule = []
    if continuous:
        root = Path(__file__).resolve().parents[1]
        revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root, text=True).strip()
        engine = engine_fingerprint()
    started = int(time.time()*1000)
    started_monotonic = time.monotonic()
    deadline = started_monotonic + duration_seconds
    last_clock = started
    stop = asyncio.Event()
    workers = []
    coverage = {symbol: {'valid_quotes': 0, 'invalid_quotes': 0,
        'first_received_ms': None, 'last_received_ms': None,
        'first_event_ms': None, 'last_event_ms': None,
        'observation_received_ms': None, 'post_observation_quotes': 0} for symbol in symbols}
    observed_symbols = set()
    minute_closes = {}
    registration = {'format': 'public-market-capture-v1', 'registered_at_ms': started,
                    'requested_symbols': requested, 'ccxt_symbols': ccxt_symbols,
                    'source': 'observed_feed', 'symbols': symbols, 'config_hash': config.fingerprint(),
                    'duration_seconds': duration_seconds, 'max_events': max_events}
    if scalp_rsi:
        registration.update(producer=RSI_VERSION, observe_seconds=observe_seconds)
    if continuous:
        registration.update(format=SESSION, session_id=uuid.uuid4().hex, revision=revision,
                            engine_hash=engine, configs_hash=digest(configs), stress=stress,
                            part_events=part_events, observe_seconds=observe_seconds, max_silence_ms=15000)
        parts = PartWriter(path, registration)
    else:
        (path / 'capture-registration.json').write_text(encode(registration), encoding='utf-8')
        stream = (path / 'arrival.jsonl').open('x', encoding='utf-8', newline='\n')

    class CaptureFailure(ValueError):
        pass

    def clock_ms():
        nonlocal last_clock
        stamp = int(time.time()*1000)
        if stamp < last_clock:
            raise CaptureFailure('local_receipt_clock_moved_backwards')
        expected = started + int((time.monotonic()-started_monotonic)*1000)
        if stamp - expected > EXECUTION.quote_future_tolerance_ms:
            raise CaptureFailure('local_receipt_clock_moved_forwards')
        last_clock = stamp
        return stamp

    def append(event, *, terminal=False):
        # One record remains available for terminal health even on budget exhaustion.
        limit = max_events if terminal else max_events - 1
        if (parts.count if continuous else len(events)) >= limit:
            raise CaptureFailure('capture_event_budget_exhausted')
        last = parts.last if continuous else events[-1] if events else None
        if last and event['received_ms'] < last['received_ms']:
            raise CaptureFailure('local_receipt_clock_moved_backwards')
        if continuous:
            parts.append(event)
        else:
            stream.write(encode(event) + '\n')
            stream.flush()
            events.append(event)

    async def in_thread(function, *args, **kwargs):
        # Shield the worker so cancelling its caller cannot leave a writer behind sealing.
        worker = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
        workers.append(worker)
        return await asyncio.shield(worker)

    def failure(exc, prefix=''):
        issues.append(str(exc) if isinstance(exc, CaptureFailure) else prefix+type(exc).__name__)
        stop.set()

    async def feed():
        nonlocal quotes, deadline
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_connect=20)) as session:
                async with session.ws_connect(ScalpExecutionService.stream_url, heartbeat=20) as socket:
                    await socket.send_json({'method': 'SUBSCRIBE',
                        'params': [contract.lower() + '@bookTicker' for contract in contracts], 'id': 1})
                    if continuous or scalp_rsi:
                        feed_window['start_ms'] = clock_ms()
                        deadline = time.monotonic() + duration_seconds
                        connected.set()
                    while time.monotonic() < deadline and not stop.is_set():
                        remaining = max(.001, deadline-time.monotonic())
                        try:
                            message = await socket.receive(timeout=min(remaining, 5))
                        except asyncio.TimeoutError:
                            continue
                        if message.type == aiohttp.WSMsgType.TEXT:
                            received = clock_ms()
                            payload = json.loads(message.data)
                            row = payload.get('data', payload) if isinstance(payload, dict) else None
                            if (not isinstance(row, dict) or row.get('e') != 'bookTicker'
                                    or row.get('s') not in contracts):
                                continue
                            symbol = contracts[row['s']]
                            value = book_event(payload, contracts, received)
                            future = value is not None and value['event_ms'] > received
                            if value is None or future:
                                coverage[symbol]['invalid_quotes'] += 1
                                if future:
                                    issues.append('future_book_quote:'+symbol)
                                continue
                            if value is not None:
                                if continuous and time.monotonic() > deadline:
                                    break
                                append(value)
                                quotes += 1
                                count = coverage[symbol]
                                if symbol in observed_symbols:
                                    count['post_observation_quotes'] += 1
                                count['valid_quotes'] += 1
                                if count['first_received_ms'] is None:
                                    count['first_received_ms'] = received
                                    count['first_event_ms'] = value['event_ms']
                                count['last_received_ms'] = received
                                count['last_event_ms'] = value['event_ms']
                        elif message.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING,
                                              aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                            raise ConnectionError('Public book feed disconnected')
                    if continuous and not stop.is_set():
                        feed_window['end_ms'] = clock_ms()
        except Exception as exc:
            failure(exc)

    async def observe_once():
        nonlocal opportunities_count
        cutoff = await collector.get_server_time_ms()
        if cutoff > clock_ms() + EXECUTION.quote_future_tolerance_ms:
            raise CaptureFailure('future_server_time')
        universe = await collector.fetch_universe(ccxt_symbols, include_derivatives=True, as_of_ms=cutoff)
        fine, books, flows = await asyncio.gather(
            asyncio.gather(*(collector.fetch_fine_timeframes(key, SCALP.fine_timeframes if scalp_rsi else ['5m'],
                                                           as_of_ms=cutoff) for key in ccxt_symbols)),
            collector.fetch_order_books(ccxt_symbols), collector.fetch_taker_volume_flows(ccxt_symbols))
        observed = clock_ms()
        if time.monotonic() >= deadline:
            issues.append('observations_after_book_capture_window')
        # Source data is already known; receipt time establishes this decision's cutoff.
        signal_ms = observed
        if continuous:
            schedule.append(signal_ms)
        opportunities = []
        for symbol, key, history in zip(symbols, ccxt_symbols, fine):
            if key not in universe:
                issues.append('missing_symbol_bundle')
                continue
            bundle = universe[key]
            # The scanner evaluates the tide before fetching the fine frames.
            if not scalp_rsi:
                bundle.ohlcv.update(history)
            ta = await in_thread(analyze_symbol, symbol, bundle.ohlcv)
            if scalp_rsi:
                bundle.ohlcv.update(history)
            flow = flows.get(key)
            payload = None if flow is None else {'source': 'exchange_taker',
                'window_end_ms': flow.window_end_ms, 'observed_at_ms': observed,
                'imbalance': flow.taker_imbalance_ratio}
            items = observe_market(symbol, bundle, ta, signal_ms, flow=payload, config=config)
            liquidity = analyze_order_book(symbol, books[key]) if key in books else None
            captured = items
            if scalp_rsi:
                frames = dict(history)
                if SCALP.tide_timeframe in bundle.ohlcv:
                    frames[SCALP.tide_timeframe] = bundle.ohlcv[SCALP.tide_timeframe]
                captured = [await in_thread(observe_scalp, symbol, ta, frames, cutoff, signal_ms)]
                minute = frames.get('1m')
                if minute is not None and len(minute):
                    opened = int(minute.index[-1].timestamp()*1000)
                    if (opened + 60_000 <= min(signal_ms, cutoff)
                            and opened > minute_closes.get(symbol, -1)):
                        minute_closes[symbol] = opened
                        append(dict(kind='bar', exchange='binance', symbol=symbol,
                                    timeframe='1m', received_ms=clock_ms(), event_ms=opened,
                                    **{k: float(minute.iloc[-1][k]) for k in
                                       ('open', 'high', 'low', 'close', 'volume')}))
                if captured[0]['status'].startswith('missing'):
                    issues.append(captured[0]['status'] + ':' + symbol)
            for item in captured:
                arrival = clock_ms()
                append(captured_opportunity(item, bundle, liquidity, arrival))
                opportunities_count += 1
            if captured:
                coverage[symbol].update(observation_received_ms=arrival, post_observation_quotes=0)
                observed_symbols.add(symbol)
            opportunities.extend(items)
        shadow = replace(config, enabled=True, mode='shadow')
        decision = route(opportunities, prepare_evidence_cells([]), config=shadow)
        await in_thread(recorder.capture, opportunities, decision, source='prospective_capture')

    async def observations():
        try:
            if not continuous and not scalp_rsi:
                await observe_once()
                return
            await connected.wait()
            # Rotation cannot trigger or postpone a scheduled observation.
            origin = deadline - duration_seconds
            for offset in range(0, duration_seconds, observe_seconds):
                await asyncio.sleep(max(0, origin + offset - time.monotonic()))
                if stop.is_set():
                    return
                await observe_once()
                if time.monotonic() >= min(deadline, origin + offset + observe_seconds):
                    raise CaptureFailure('missed_observation_window')
        except Exception as exc:
            failure(exc, 'observations_')

    tasks = [asyncio.create_task(feed()), asyncio.create_task(observations())]
    stopped = asyncio.create_task(stop.wait())
    cancelled = False

    async def complete():
        pending = set(tasks)
        while pending:
            done, _ = await asyncio.wait(pending | {stopped}, return_when=asyncio.FIRST_COMPLETED)
            if stopped in done:
                return
            pending.difference_update(done)

    try:
        await asyncio.wait_for(complete(), timeout=duration_seconds + 60)
    except asyncio.TimeoutError:
        issues.append('capture_timeout')
    except asyncio.CancelledError:
        cancelled = True
        issues.append('capture_cancelled')
    finally:
        stop.set()
        try:
            for task in [*tasks, stopped]:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, stopped, return_exceptions=True)
            for result in await asyncio.gather(*workers, return_exceptions=True):
                if isinstance(result, Exception):
                    failure(result, 'worker_')
            try:
                await collector.close()
            except Exception as exc:
                issues.append('collector_cleanup_'+type(exc).__name__)
            try:
                ended = clock_ms()
            except CaptureFailure as exc:
                issues.append(str(exc))
                # A terminal diagnostic uses the last reliable clock, never rewrites arrivals.
                ended = last_clock
            if continuous and 'end_ms' not in feed_window:
                issues.append('incomplete_feed_window')
                feed_window['interrupted_ms'] = ended
            ended = max(ended, events[-1]['received_ms'] if events else started)
            for symbol, count in coverage.items():
                if count['invalid_quotes']:
                    issues.append('invalid_book_quotes:'+symbol)
                if not count['valid_quotes']:
                    issues.append('no_book_quotes:'+symbol)
                if symbol not in observed_symbols:
                    issues.append('missing_observation:'+symbol)
                if not count['post_observation_quotes']:
                    issues.append('no_post_observation_quote:'+symbol)
            if quotes == 0:
                issues.append('no_book_quotes')
            if issues:
                append({'kind': 'gap', 'received_ms': ended, 'start_ms': started,
                    'end_ms': ended, 'source': 'capture_health',
                    'reasons': sorted(set(issues)), 'quote_coverage': coverage}, terminal=True)
            if not continuous:
                stream.flush()
                os.fsync(stream.fileno())
        finally:
            if continuous:
                parts.close_part('end')
            else:
                stream.close()
    if cancelled:
        raise asyncio.CancelledError
    contract = {'source': 'observed_feed', 'as_of_ms': ended,
                'scope': {'exchange': 'binance', 'symbols': symbols, 'timeframe': '5m'},
                'configs': configs, 'stress': stress,
                'capture_registration_hash': digest(registration), 'capture_issues': sorted(set(issues)),
                'quote_coverage': coverage,
                'funding_settlement_coverage': 'not_claimed'}
    if scalp_rsi:
        contract['scope'].update(producer=RSI_VERSION, timeframe='1m')
    if continuous:
        contract.update(feed_window=feed_window, observation_times_ms=schedule)
        manifest = parts.seal(contract)
    else:
        manifest = freeze_cohort(events, contract, path / 'cohort')
    receipt = {'source': 'observed_feed', 'prospective_economic_validation': False,
        'cohort_hash': manifest['cohort_hash'], 'dataset_hash': manifest['dataset_hash'],
        'quotes': quotes, 'opportunities': opportunities_count,
        'quote_coverage': coverage,
        'received_start_ms': started, 'received_end_ms': ended,
        'status': 'captured' if not issues else 'incomplete_capture',
        'blocking_reasons': sorted(set(issues)), 'paper_capital_changed': False}
    write_json(path / 'receipt.json', receipt)
    return receipt
