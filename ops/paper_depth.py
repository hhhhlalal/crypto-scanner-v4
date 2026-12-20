"""Standalone, bounded public partial-depth recorder. Never connected to matching."""
import argparse
import asyncio
from collections import Counter
import json
import math
import time
import uuid

import aiohttp

from learning.capture.paper_observer import write
from ops.research_capture import _capture_scope
from scanner.scalp_execution import ScalpExecutionService


def clock():
    return time.time_ns() // 1_000_000


class Depth:
    def __init__(self, contracts):
        if not 1 <= len(contracts) <= 8:
            raise ValueError("Choose 1–8 distinct contracts")
        self.contracts = contracts
        self.last = {}

    def accept(self, msg, received):
        """Ordering checks are per connection and contract. Gaps never contain executable levels."""
        name = msg["s"]
        row = dict(symbol=self.contracts[name], received_ms=received)

        def gap(reason):
            return dict(row, kind="gap", reason=reason)

        try:
            if msg.get("e") != "depthUpdate" or any(type(msg[k]) is not int for k in ("U", "u", "pu", "E", "T")):
                return gap("bad_header")
            first, end, previous = msg["U"], msg["u"], msg["pu"]
            event = msg["E"]
            row.update(first=first, sequence=end, previous=previous, event_ms=event, trade_ms=msg["T"])
            if not (0 <= previous < end and 0 < first <= end and 0 < msg["T"] <= event <= received):
                return gap("bad_header")
            if received - event > 2000:
                return gap("stale")
            last = self.last.get(name)
            if last:
                if end <= last[0] or event < last[1] or received < last[2]:
                    return gap("reordered")
                if previous != last[0]:
                    self.last[name] = (end, event, received)
                    return gap("sequence_gap")
            levels = {}
            for key, direction in (("a", 1), ("b", -1)):
                if not 2 <= len(msg[key]) <= 5:
                    return gap("invalid_levels")
                prior = None
                for price, qty in msg[key]:
                    if isinstance(price, bool) or isinstance(qty, bool):
                        return gap("invalid_levels")
                    price, qty = float(price), float(qty)
                    if not all(math.isfinite(x) and x > 0 for x in (price, qty)):
                        return gap("invalid_levels")
                    if prior is not None and direction*(price-prior) <= 0:
                        return gap("invalid_levels")
                    prior = price
                levels[key] = msg[key]
            if float(levels["b"][0][0]) >= float(levels["a"][0][0]):
                return gap("crossed")
        except (TypeError, KeyError, ValueError, OverflowError):
            return gap("malformed")
        self.last[name] = (end, event, received)
        return dict(row, kind="depth", bids=levels["b"], asks=levels["a"])


async def capture(path, symbols, seconds):
    if not 1 <= seconds <= 86400:
        raise ValueError("Duration must be 1–86400 seconds")
    contracts, _ = _capture_scope(symbols)
    parser = Depth(contracts)
    channel = asyncio.Queue(256)
    stop = asyncio.Event()
    counts = Counter()
    run = uuid.uuid4().hex
    deadline = time.monotonic() + seconds

    def push(item):
        try:
            channel.put_nowait(item)
        except asyncio.QueueFull:
            counts["overflow"] += 1

    async def save():
        flushed = 0
        index = 0
        while not stop.is_set() or not channel.empty():
            await asyncio.sleep(.25)
            rows = [channel.get_nowait() for _ in range(channel.qsize())]
            dropped = counts["overflow"]
            if dropped > flushed:
                rows.insert(0, dict(kind="gap", reason="overflow", count=dropped-flushed, received_ms=clock()))
                flushed = dropped
            if rows:
                index += 1
                # A failed write aborts this recorder with a non-zero exit, never the scanner.
                await asyncio.to_thread(write, path, "l2", f"{run}:{index:09}", clock(),
                                        dict(session=run, rows=rows), retain_ms=86400000)
                counts.update(x.get("reason", x["kind"]) for x in rows if x.get("reason") != "overflow")

    writer = asyncio.create_task(save())
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, sock_connect=10)) as client:
            while time.monotonic() < deadline and not writer.done():
                try:
                    parser.last.clear()
                    async with client.ws_connect(ScalpExecutionService.stream_url, heartbeat=10) as ws:
                        await ws.send_json(dict(method="SUBSCRIBE", id=1,
                                                params=[k.lower()+"@depth5@500ms" for k in contracts]))
                        while not writer.done() and time.monotonic() < deadline:
                            message = await ws.receive(timeout=min(5, max(.001, deadline-time.monotonic())))
                            if message.type != aiohttp.WSMsgType.TEXT:
                                raise ConnectionError()
                            stamp = clock()
                            raw = json.loads(message.data)
                            msg = raw.get("data", raw)
                            if msg.get("s") in contracts:
                                push(parser.accept(msg, stamp))
                            elif "code" in msg or msg.get("id") != 1 or msg.get("result") is not None:
                                raise ValueError("Unexpected depth message")
                except (aiohttp.ClientError, OSError, asyncio.TimeoutError, ValueError, AttributeError):
                    if time.monotonic() < deadline:
                        push(dict(kind="gap", reason="disconnect", received_ms=clock()))
                        await asyncio.sleep(1)
    finally:
        stop.set()
        await writer
    return dict(counts)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("output")
    cli.add_argument("symbols", nargs="+")
    cli.add_argument("--seconds", type=int, default=600)
    args = cli.parse_args()
    result = asyncio.run(capture(args.output, args.symbols, args.seconds))
    print(json.dumps(result))
    if not result.get("depth"):
        raise SystemExit(1)
