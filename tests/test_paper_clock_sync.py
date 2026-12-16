"""Server-time tests with a simulated queue; no HTTP, no sleeps on wall time."""

import asyncio
from unittest.mock import Mock

import pytest

import data_collector.universe as module


class Simulated:
    def __init__(self, *, queue=0, elapsed=100, skew=0, sent_late=False, jump=0):
        self.ms = 1_800_000_000_000
        self.queue, self.elapsed = queue, elapsed
        self.skew, self.sent_late, self.jump = skew, sent_late, jump
        self._limiter = self.exchange = self
        self.calls = 0
        self.wall_adjustment = 0

    def time(self):
        return (self.ms + self.wall_adjustment) / 1000

    def monotonic(self):
        return (self.ms - 1_800_000_000_000) / 1000

    async def __aenter__(self):
        self.ms += self.queue
        return self

    async def __aexit__(self, *args):
        pass

    async def _exchange_call(self, method):
        return await method()

    async def fetch_time(self):
        self.calls += 1
        await asyncio.sleep(0)
        self.ms += self.elapsed
        self.wall_adjustment += self.jump
        return self.ms + self.skew - (0 if self.sent_late else self.elapsed//2)


def use(monkeypatch, **kwargs):
    c = Simulated(**kwargs)
    monkeypatch.setattr(module, "time", c)
    monkeypatch.setattr(module, "log", Mock())
    return c


def test_limiter_queue_is_not_clock_skew(monkeypatch):
    c = use(monkeypatch, queue=100_588)
    cutoff = asyncio.run(module.get_server_time_ms(c))
    assert cutoff == c.ms and c._server_clock_offset_ms == 0
    assert c._server_time_sample["queue_ms"] == 100_588
    assert c._server_time_sample["rtt_ms"] == 100
    module.log.warning.assert_not_called()


@pytest.mark.parametrize("elapsed,jump", [(20_000, 0), (100, 5000)])
def test_retry_or_wall_jump_cannot_advance_cutoff(monkeypatch, elapsed, jump):
    c = use(monkeypatch, elapsed=elapsed, sent_late=True, jump=jump)
    cutoff = asyncio.run(module.get_server_time_ms(c))
    assert not c._server_time_available
    assert cutoff == c.ms + jump
    module.log.warning.assert_not_called()


def test_concurrent_refresh_is_single_flight(monkeypatch):
    c = use(monkeypatch)

    async def flood():
        return await asyncio.gather(*(module.get_server_time_ms(c) for _ in range(25)))
    values = asyncio.run(flood())
    assert c.calls == 1 and len(set(values)) == 1


@pytest.mark.parametrize("skew", [3500, -3500])
def test_confirmed_offset_kept_but_warning_throttled(monkeypatch, skew):
    c = use(monkeypatch, skew=skew)
    for _ in range(10):
        assert asyncio.run(module.get_server_time_ms(c, force=True)) == c.ms + skew
    assert module.log.warning.call_count == 1
    c.ms += 301_000
    asyncio.run(module.get_server_time_ms(c))
    assert module.log.warning.call_count == 2
