"""Offline, full-window equality probe. Never imported by scanner or trading."""
from copy import deepcopy
from time import perf_counter

from market.technical import compute_timeframe_signal


class FrameProbe:
    def __init__(self):
        self.frames = {}
        self.hits = self.calls = 0

    def compute(self, symbol, timeframe, frame):
        self.calls += 1
        key = symbol, timeframe
        previous = self.frames.get(key)
        reused = previous is not None and previous[0].equals(frame)
        if reused:
            self.hits += 1
            candidate = deepcopy(previous[1])
        else:
            candidate = compute_timeframe_signal(timeframe, frame.copy())
            self.frames[key] = (frame.copy(deep=True), deepcopy(candidate))
        return candidate

    def check(self, symbol, timeframe, frame):
        started = perf_counter()
        hits = self.hits
        candidate = self.compute(symbol, timeframe, frame)
        reused = self.hits > hits
        candidate_ms = (perf_counter()-started)*1000
        started = perf_counter()
        full = compute_timeframe_signal(timeframe, frame.copy())
        full_ms = (perf_counter()-started)*1000
        return dict(reused=reused, equal=candidate == full, candidate_ms=candidate_ms, full_ms=full_ms,
                    valid=full is not None)
