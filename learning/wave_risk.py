"""Sequential, direction-specific PAPER experiments. Each book owns one window."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from math import isfinite

HOUR = 3_600_000
STOPS = frozenset({"SL", "SL_CONSERVATIVE", "SL_AFTER_PARTIAL", "SL_GAP", "SL_GAP_AFTER_PARTIAL"})


@dataclass(frozen=True)
class WindowConfig:
    cap_pct: float = 3.0
    stop_count: int = 3
    cooldown_hours: float = 2.0

    def __post_init__(self):
        if (
            not 0 < self.cap_pct <= 100
            or type(self.stop_count) is not int
            or self.stop_count < 1
            or not isfinite(self.cooldown_hours)
            or not 0 < self.cooldown_hours <= 24
        ):
            raise ValueError("Invalid same-side window")


class DirectionWindow:
    """Use only accepted fills and losses already known at the event clock.

    The window includes both endpoints. Same-clock exits precede new entries.
    No profitable exit replenishes the rolling loss budget. An exit with no
    corresponding funded entry is ignored (also makes duplicate exits harmless).
    """

    def __init__(self, config=WindowConfig()):
        self.config = config
        self.clock = 0
        self.open = {}
        self.seen = set()
        self.losses = {key: deque() for key in ("LONG", "SHORT")}
        self.until = dict.fromkeys(self.losses, 0)

    def _advance(self, at):
        if type(at) is not int or at < self.clock:
            raise ValueError("Use nondecreasing known-at times")
        self.clock = at
        for events in self.losses.values():
            while events and events[0][0] < at - HOUR:
                events.popleft()

    def fill(self, trade_id, side, at, risk):
        self._advance(at)
        if side not in self.losses or not isfinite(risk) or risk <= 0 or trade_id in self.seen:
            raise ValueError("Invalid or repeated funded fill")
        self.seen.add(trade_id)
        self.open[trade_id] = (side, risk)

    def reduce(self, trade_id, at, remaining):
        self._advance(at)
        if not isfinite(remaining) or not 0 < remaining < 1:
            raise ValueError("Invalid remaining fraction")
        side, risk = self.open[trade_id]
        self.open[trade_id] = (side, risk * remaining)

    def close(self, trade_id, at, pnl, status):
        self._advance(at)
        if not isfinite(pnl):
            raise ValueError("Missing settlement")
        funded = self.open.pop(trade_id, None)
        if not funded or pnl >= 0:
            return
        side, _ = funded
        events = self.losses[side]
        stopped = status in STOPS
        events.append((at, -pnl, stopped))
        if stopped and sum(item[2] for item in events) >= self.config.stop_count:
            self.until[side] = at + round(self.config.cooldown_hours * HOUR)

    def inspect(self, side, at, risk_equity, requested):
        self._advance(at)
        if (
            side not in self.losses
            or not isfinite(risk_equity)
            or risk_equity <= 0
            or not isfinite(requested)
            or requested <= 0
        ):
            raise ValueError("Missing risk inputs")
        losses = self.losses[side]
        opened = sum(r for s, r in self.open.values() if s == side)
        lost = sum(amount for _, amount, _ in losses)
        limit = risk_equity * self.config.cap_pct / 100
        return {
            "open_usdt": opened,
            "lost_usdt": lost,
            "requested_usdt": requested,
            "limit_usdt": limit,
            "stops": sum(item[2] for item in losses),
            "until_ms": self.until[side],
            "rolling_block": opened + lost + requested > limit + 1e-9,
            "cooldown_block": at < self.until[side],
        }
