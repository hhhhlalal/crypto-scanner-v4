"""Public capture integrity and shutdown checks with isolated feeds and storage."""
import asyncio
from contextlib import ExitStack
from dataclasses import replace
import json
from pathlib import Path
import time
from types import SimpleNamespace
from unittest.mock import patch

import aiohttp
import pytest

from config.router import RouterConfig
from ops.research_capture import capture_public_market


SYMBOLS = ['BTC/USDT', 'ETH/USDT']


class CaptureHarness:
    def __init__(self, *, messages=None, delay=0, close_error=False, disconnect=False,
                 missing_bundle=None):
        self.messages = messages
        self.delay = delay
        self.close_error = close_error
        self.disconnect = disconnect
        self.missing_bundle = missing_bundle
        self.collector_closed = False
        self.socket_closed = False
        self.observations_cancelled = False
        self.public_only = None
        self.stream = None
        self.sealed = False
        self.freeze_states = []

    def patches(self):
        harness = self
        recorded = asyncio.Event()
        class Collector:
            def __init__(self, *, public_only=False):
                harness.public_only = public_only
            async def get_server_time_ms(self):
                return int(time.time()*1000)
            async def fetch_universe(self, symbols, **kwargs):
                try:
                    await asyncio.sleep(harness.delay)
                except asyncio.CancelledError:
                    harness.observations_cancelled = True
                    raise
                return {symbol: SimpleNamespace(ohlcv={}, max_leverage=None,
                    execution_rules={}, funding_rate=None, funding_rate_mean=None,
                    funding_interval_hours=None, next_funding_time_ms=None,
                    mark_price_source_ms=None) for symbol in symbols
                    if symbol != harness.missing_bundle}
            async def fetch_fine_timeframes(self, *args, **kwargs):
                return {}
            async def fetch_order_books(self, *args):
                return {}
            async def fetch_taker_volume_flows(self, *args):
                return {}
            async def close(self):
                harness.collector_closed = True
                if harness.close_error:
                    raise RuntimeError('cleanup failure')
        class Recorder:
            def __init__(self, *args, **kwargs):
                self.loop = asyncio.get_running_loop()
            def capture(self, *args, **kwargs):
                if harness.sealed:
                    raise AssertionError('Capture continued after sealing')
                # The real recorder runs via asyncio.to_thread after all observations.
                self.loop.call_soon_threadsafe(recorded.set)
                return {'captured': 12}
        class Socket:
            def __init__(self):
                self.index = 0
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                harness.socket_closed = True
            async def send_json(self, value):
                assert value['method'] == 'SUBSCRIBE'
            async def receive(self, timeout):
                self.index += 1
                script = harness.messages
                if script is None:
                    if self.index == 3:
                        await asyncio.wait_for(recorded.wait(), timeout)
                    script = [('BTCUSDT', '100', 0), ('ETHUSDT', '100', 0)] * 2
                if self.index <= len(script):
                    contract, bid, delay, *event_offset = script[self.index-1]
                    await asyncio.sleep(delay)
                    stamp = int(time.time()*1000) + (event_offset[0] if event_offset else 0)
                    data = {'e': 'bookTicker', 's': contract, 'b': bid, 'a': '100.01',
                            'B': '1', 'A': '2', 'u': self.index, 'E': stamp}
                    return SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=json.dumps(data))
                if harness.disconnect:
                    return SimpleNamespace(type=aiohttp.WSMsgType.CLOSED)
                await asyncio.sleep(timeout)
                raise asyncio.TimeoutError
        class Session:
            def __init__(self, *args, **kwargs):
                pass
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass
            def ws_connect(self, *args, **kwargs):
                return Socket()
        def observe(symbol, bundle, ta, stamp, **kwargs):
            return [{'signal_time_ms': stamp, 'opportunity_id': symbol,
                'candidate_id': symbol+str(index), 'symbol': symbol, 'exchange': 'binance',
                'status': 'missing_history', 'method': 'order_flow', 'regime': {},
                'regime_version': 'fixture', 'plan': None} for index in range(6)]
        from ops import research_capture
        original_freeze = research_capture.freeze_cohort
        def freeze(*args, **kwargs):
            harness.freeze_states.append((harness.collector_closed, harness.socket_closed,
                                         harness.stream.closed))
            harness.sealed = True
            return original_freeze(*args, **kwargs)
        original_open = Path.open
        def opened(path, *args, **kwargs):
            result = original_open(path, *args, **kwargs)
            if path.name == 'arrival.jsonl':
                harness.stream = result
            return result
        stack = ExitStack()
        stack.enter_context(patch('data_collector.DataCollector', Collector))
        stack.enter_context(patch('learning.capture.market_router.ShadowRecorder', Recorder))
        stack.enter_context(patch('learning.capture.market_router.observe_market', observe))
        stack.enter_context(patch('market.technical.analyze_symbol', return_value=None))
        stack.enter_context(patch('ops.research_capture.aiohttp.ClientSession', Session))
        stack.enter_context(patch('ops.research_capture.freeze_cohort', freeze))
        stack.enter_context(patch.object(Path, 'open', opened))
        return stack

    def capture(self, path, **kwargs):
        with self.patches():
            return asyncio.run(capture_public_market(path, SYMBOLS, duration_seconds=1,
                                                     config=RouterConfig(), **kwargs))


def check_arrival_integrity(path):
    assert (path/'arrival.jsonl').read_bytes() == (path/'cohort/events.jsonl').read_bytes()
    return [json.loads(row) for row in (path/'arrival.jsonl').read_text().splitlines()]


def test_public_collector_omits_credentials_and_preserves_default_options():
    import data_collector
    options = []
    class Exchange:
        def __init__(self, values):
            options.append(values)
    cfg = replace(data_collector.EXCHANGE, api_key='fixture-key', api_secret='fixture-secret')
    with patch.object(data_collector, 'EXCHANGE', cfg), \
         patch.object(data_collector.ccxt_async, cfg.exchange_id, Exchange):
        data_collector.DataCollector(public_only=True)
        data_collector.DataCollector()
    assert 'apiKey' not in options[0] and 'secret' not in options[0]
    assert options[1]['apiKey'] == 'fixture-key' and options[1]['secret'] == 'fixture-secret'
    assert options[0]['options'] == options[1]['options']


def test_complete_capture_tracks_each_symbol_and_retains_rejected_alternatives(tmp_path):
    harness = CaptureHarness()
    receipt = harness.capture(tmp_path/'capture')
    assert harness.public_only is True
    assert receipt['status'] == 'captured'
    assert receipt['source'] == 'observed_feed'
    assert receipt['prospective_economic_validation'] is False
    assert receipt['paper_capital_changed'] is False
    arrivals = check_arrival_integrity(tmp_path/'capture')
    assert sum(row['kind'] == 'opportunity' for row in arrivals) == 12
    assert all(row['status'] == 'missing_history' for row in arrivals if row['kind']=='opportunity')
    for symbol in SYMBOLS:
        coverage = receipt['quote_coverage'][symbol]
        assert coverage['valid_quotes'] == 2 and coverage['invalid_quotes'] == 0
        assert coverage['post_observation_quotes'] == 1
        assert coverage['first_received_ms'] <= coverage['last_received_ms']
    assert harness.freeze_states == [(True, True, True)]


def test_followup_quotes_wait_for_slow_observations(tmp_path):
    receipt = CaptureHarness(delay=.10).capture(tmp_path/'capture')
    assert receipt['status'] == 'captured'
    events = check_arrival_integrity(tmp_path/'capture')
    last = max(i for i, row in enumerate(events) if row['kind'] == 'opportunity')
    assert [row['symbol'] for row in events[last+1:] if row['kind'] == 'quote'] == SYMBOLS


def test_disconnect_health_is_written_to_raw_and_sealed_inputs(tmp_path):
    harness = CaptureHarness(disconnect=True)
    receipt = harness.capture(tmp_path/'capture')
    arrivals = check_arrival_integrity(tmp_path/'capture')
    assert receipt['status'] == 'incomplete_capture'
    assert arrivals[-1]['kind'] == 'gap'
    assert 'ConnectionError' in receipt['blocking_reasons']


def test_invalid_watched_quotes_and_missing_symbols_block_capture(tmp_path):
    harness = CaptureHarness(messages=[('BTCUSDT', '100', 0), ('ETHUSDT', 'NaN', 0),
                                       ('SOLUSDT', 'NaN', 0), ('BTCUSDT', '100', .02)])
    receipt = harness.capture(tmp_path/'capture')
    assert receipt['status'] == 'incomplete_capture'
    assert receipt['quote_coverage']['ETH/USDT']['invalid_quotes'] == 1
    assert receipt['quote_coverage']['ETH/USDT']['valid_quotes'] == 0
    assert 'invalid_book_quotes:ETH/USDT' in receipt['blocking_reasons']
    assert 'no_book_quotes:ETH/USDT' in receipt['blocking_reasons']
    assert set(receipt['quote_coverage']) == set(SYMBOLS)
    check_arrival_integrity(tmp_path/'capture')


def test_budget_reserves_health_and_cancels_pending_observations(tmp_path):
    # This case intentionally exhausts the budget *before* the recorder runs.
    harness = CaptureHarness(delay=100, messages=[('BTCUSDT', '100', 0)] * 3)
    receipt = harness.capture(tmp_path/'capture', max_events=3)
    arrivals = check_arrival_integrity(tmp_path/'capture')
    assert len(arrivals) == 3 and arrivals[-1]['kind'] == 'gap'
    assert 'capture_event_budget_exhausted' in receipt['blocking_reasons']
    assert harness.observations_cancelled and harness.collector_closed and harness.socket_closed
    assert harness.freeze_states == [(True, True, True)]


def test_late_observations_without_post_observation_quotes_are_blocked(tmp_path):
    harness = CaptureHarness(delay=1.02)
    receipt = harness.capture(tmp_path/'capture')
    assert 'observations_after_book_capture_window' in receipt['blocking_reasons']
    assert all('no_post_observation_quote:'+symbol in receipt['blocking_reasons'] for symbol in SYMBOLS)
    check_arrival_integrity(tmp_path/'capture')


def test_timeout_awaits_children_before_sealing(tmp_path):
    harness = CaptureHarness(delay=100)
    original_wait_for = asyncio.wait_for
    async def short_timeout(awaitable, timeout):
        return await original_wait_for(awaitable, timeout=.03)
    with patch('ops.research_capture.asyncio.wait_for', short_timeout):
        receipt = harness.capture(tmp_path/'capture')
    assert 'capture_timeout' in receipt['blocking_reasons']
    assert harness.observations_cancelled
    assert harness.freeze_states == [(True, True, True)]
    check_arrival_integrity(tmp_path/'capture')


def test_external_cancellation_propagates_without_sealing(tmp_path):
    harness = CaptureHarness(delay=100)
    async def cancel():
        with harness.patches():
            task = asyncio.create_task(capture_public_market(tmp_path/'capture', SYMBOLS,
                duration_seconds=1, config=RouterConfig()))
            await asyncio.sleep(.01)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert not [child for child in asyncio.all_tasks()
                        if child is not asyncio.current_task() and not child.done()]
    asyncio.run(cancel())
    assert harness.collector_closed and harness.socket_closed and harness.stream.closed
    assert not (tmp_path/'capture/cohort').exists()


@pytest.mark.parametrize('offset, reason', [(-1000, 'local_receipt_clock_moved_backwards'),
                                           (1000, 'local_receipt_clock_moved_forwards')])
def test_local_clock_fault_is_explicit_and_preserves_arrival_order(tmp_path, offset, reason):
    harness = CaptureHarness()
    calls = 0
    def clock():
        nonlocal calls
        calls += 1
        return time.time() + (offset/1000 if calls >= 3 else 0)
    with patch('ops.research_capture.time', SimpleNamespace(time=clock, monotonic=time.monotonic)):
        receipt = harness.capture(tmp_path/'capture')
    assert reason in receipt['blocking_reasons']
    arrivals = check_arrival_integrity(tmp_path/'capture')
    assert [event['received_ms'] for event in arrivals] == sorted(event['received_ms'] for event in arrivals)


def test_future_exchange_quote_is_invalid_even_with_execution_clock_tolerance(tmp_path):
    harness = CaptureHarness(messages=[('BTCUSDT', '100', 0, 200), ('ETHUSDT', '100', 0),
                                       ('BTCUSDT', '100', .02), ('ETHUSDT', '100', 0)])
    receipt = harness.capture(tmp_path/'capture')
    assert 'future_book_quote:BTC/USDT' in receipt['blocking_reasons']
    assert receipt['quote_coverage']['BTC/USDT']['invalid_quotes'] == 1
    check_arrival_integrity(tmp_path/'capture')


def test_cleanup_failure_is_incomplete_and_still_closes_raw_stream(tmp_path):
    harness = CaptureHarness(close_error=True)
    receipt = harness.capture(tmp_path/'capture')
    assert 'collector_cleanup_RuntimeError' in receipt['blocking_reasons']
    assert harness.stream.closed
    check_arrival_integrity(tmp_path/'capture')
