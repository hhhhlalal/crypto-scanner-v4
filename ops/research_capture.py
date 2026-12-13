"""Bounded public-market capture into an isolated shadow database and cohort."""
from __future__ import annotations

import asyncio
from dataclasses import asdict, replace
import json
import math
import os
from pathlib import Path
import time

import aiohttp

from config import EXCHANGE, LEARNING, LIVE_PRICES, PAPER_PORTFOLIO, PAPER_TRACKER, TRADE_LIFECYCLE
from config.execution import EXECUTION
from config.router import ROUTER
from learning.research_cohort import digest, encode, freeze_cohort


def captured_opportunity(item, bundle, liquidity, received_ms):
    """Adapt every producer observation; rejected and missing records are retained."""
    history = getattr(bundle, 'ohlcv', {}).get('5m')
    rows = []
    if history is not None:
        for stamp, row in history.tail(32).iterrows():
            event_time = int(stamp.timestamp()*1000)
            if event_time + 300_000 <= item['signal_time_ms']:
                rows.append({'event_time_ms': event_time,
                    **{key: float(row[key]) for key in ('open', 'high', 'low', 'close', 'volume')}})
    return {'kind': 'opportunity', 'received_ms': received_ms, 'event_ms': item['signal_time_ms'],
        'opportunity_id': item['opportunity_id'], 'candidate_id': item['candidate_id'],
        'symbol': item['symbol'], 'exchange': item['exchange'], 'status': item['status'],
        'method': item['method'], 'regime': item['regime'].get('combined_regime'),
        'regime_version': item['regime_version'], 'plan': item['plan'], 'confirmed': True,
        'history': rows, 'metadata': {'observed_at_ms': item['signal_time_ms'],
            'source': 'public_market_observation', 'max_leverage': bundle.max_leverage,
            'execution_rules': bundle.execution_rules,
            'spread_bps': getattr(liquidity, 'spread_bps', None),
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
    from learning.execution_quotes import executable_quote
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
    from learning.contract_identity import contract_identity
    from live_prices import contract_id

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
                                max_events=50_000):
    """Capture all scoped book quotes without orders, trade allocation or notifications."""
    if not 1 <= duration_seconds <= 3600 or type(max_events) is not int or max_events < 1:
        raise ValueError('Capture duration or event budget is invalid')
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
    from learning.market_router import ShadowRecorder, observe_market, prepare_evidence_cells, route
    from liquidity_engine import analyze_order_book
    from scalp_execution import ScalpExecutionService
    from ta_engine import analyze_symbol
    recorder = ShadowRecorder(LearningStore(str(path / 'shadow.db')),
                              config=replace(config, enabled=True, mode='shadow'))
    collector = DataCollector(public_only=True)
    events, issues, quotes = [], [], 0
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
    observation_indices = {}
    registration = {'format': 'public-market-capture-v1', 'registered_at_ms': started,
                    'requested_symbols': requested, 'ccxt_symbols': ccxt_symbols,
                    'source': 'observed_feed', 'symbols': symbols, 'config_hash': config.fingerprint(),
                    'duration_seconds': duration_seconds, 'max_events': max_events}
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
        if len(events) >= limit:
            raise CaptureFailure('capture_event_budget_exhausted')
        if events and event['received_ms'] < events[-1]['received_ms']:
            raise CaptureFailure('local_receipt_clock_moved_backwards')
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
        nonlocal quotes
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_connect=20)) as session:
                async with session.ws_connect(ScalpExecutionService.stream_url, heartbeat=20) as socket:
                    await socket.send_json({'method': 'SUBSCRIBE',
                        'params': [contract.lower() + '@bookTicker' for contract in contracts], 'id': 1})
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
                                append(value)
                                quotes += 1
                                count = coverage[symbol]
                                count['valid_quotes'] += 1
                                if count['first_received_ms'] is None:
                                    count['first_received_ms'] = received
                                    count['first_event_ms'] = value['event_ms']
                                count['last_received_ms'] = received
                                count['last_event_ms'] = value['event_ms']
                        elif message.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                            raise ConnectionError('Public book feed disconnected')
        except Exception as exc:
            failure(exc)

    async def observations():
        try:
            cutoff = await collector.get_server_time_ms()
            if cutoff > clock_ms() + EXECUTION.quote_future_tolerance_ms:
                raise CaptureFailure('future_server_time')
            universe = await collector.fetch_universe(ccxt_symbols, include_derivatives=True, as_of_ms=cutoff)
            fine, books, flows = await asyncio.gather(
                asyncio.gather(*(collector.fetch_fine_timeframes(key, ['5m'], as_of_ms=cutoff) for key in ccxt_symbols)),
                collector.fetch_order_books(ccxt_symbols), collector.fetch_taker_volume_flows(ccxt_symbols))
            observed = clock_ms()
            if time.monotonic() >= deadline:
                issues.append('observations_after_book_capture_window')
            # Source data is already known; receipt time establishes this decision's cutoff.
            signal_ms = observed
            opportunities = []
            for symbol, key, history in zip(symbols, ccxt_symbols, fine):
                if key not in universe:
                    issues.append('missing_symbol_bundle')
                    continue
                bundle = universe[key]
                bundle.ohlcv.update(history)
                ta = await in_thread(analyze_symbol, symbol, bundle.ohlcv)
                flow = flows.get(key)
                payload = None if flow is None else {'source': 'exchange_taker',
                    'window_end_ms': flow.window_end_ms, 'observed_at_ms': observed,
                    'imbalance': flow.taker_imbalance_ratio}
                items = observe_market(symbol, bundle, ta, signal_ms, flow=payload, config=config)
                liquidity = analyze_order_book(symbol, books[key]) if key in books else None
                for item in items:
                    append(captured_opportunity(item, bundle, liquidity, clock_ms()))
                if items:
                    coverage[symbol]['observation_received_ms'] = events[-1]['received_ms']
                    observation_indices[symbol] = len(events)-1
                opportunities.extend(items)
            shadow = replace(config, enabled=True, mode='shadow')
            decision = route(opportunities, prepare_evidence_cells([]), config=shadow)
            await in_thread(recorder.capture, opportunities, decision, source='prospective_capture')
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
            ended = max(ended, events[-1]['received_ms'] if events else started)
            for symbol, count in coverage.items():
                if count['invalid_quotes']:
                    issues.append('invalid_book_quotes:'+symbol)
                if not count['valid_quotes']:
                    issues.append('no_book_quotes:'+symbol)
                if symbol not in observation_indices:
                    issues.append('missing_observation:'+symbol)
                else:
                    count['post_observation_quotes'] = sum(
                        event['kind'] == 'quote' and event['symbol'] == symbol
                        for event in events[observation_indices[symbol]+1:])
                if not count['post_observation_quotes']:
                    issues.append('no_post_observation_quote:'+symbol)
            if quotes == 0:
                issues.append('no_book_quotes')
            if issues:
                append({'kind': 'gap', 'received_ms': ended, 'start_ms': started,
                    'end_ms': ended, 'source': 'capture_health',
                    'reasons': sorted(set(issues)), 'quote_coverage': coverage}, terminal=True)
            stream.flush()
            os.fsync(stream.fileno())
        finally:
            stream.close()
    if cancelled:
        raise asyncio.CancelledError
    contract = {'source': 'observed_feed', 'as_of_ms': ended,
                'scope': {'exchange': 'binance', 'symbols': symbols, 'timeframe': '5m'},
                'configs': {'portfolio': asdict(PAPER_PORTFOLIO), 'learning': asdict(LEARNING),
                    'execution': asdict(EXECUTION), 'tracker': asdict(PAPER_TRACKER),
                    'policy': asdict(TRADE_LIFECYCLE), 'live_prices': asdict(LIVE_PRICES)},
                'stress': {'latency_ms': 250, 'depth_multiplier': .5},
                'capture_registration_hash': digest(registration), 'capture_issues': sorted(set(issues)),
                'quote_coverage': coverage,
                'funding_settlement_coverage': 'not_claimed'}
    manifest = freeze_cohort(events, contract, path / 'cohort')
    receipt = {'source': 'observed_feed', 'prospective_economic_validation': False,
        'cohort_hash': manifest['cohort_hash'], 'dataset_hash': manifest['dataset_hash'],
        'quotes': quotes, 'opportunities': sum(event['kind'] == 'opportunity' for event in events),
        'quote_coverage': coverage,
        'received_start_ms': started, 'received_end_ms': ended,
        'status': 'captured' if not issues else 'incomplete_capture',
        'blocking_reasons': sorted(set(issues)), 'paper_capital_changed': False}
    (path / 'receipt.json').write_text(encode(receipt), encoding='utf-8')
    return receipt
