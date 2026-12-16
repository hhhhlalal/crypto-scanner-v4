"""Stop decisions use known pivots. Post-exit diagnostics are never entry inputs."""

from collections import deque
from dataclasses import dataclass, field

from learning.tracking.helpers import _json_dict
from learning.wave.optimizer.entry import anchors, tick_price
from learning.wave.entry import number
from learning.wave.risk import STOPS

STOP_RULES = ("original", "structure", "sweep")


def instrument_tick(row):
    tick = number(_json_dict(row.get("exchange_rules_json")).get("price_tick"))
    return tick if tick and tick > 0 else None


def stop_level(row, zone, rule, trigger, noise_atr=0.0):
    """Never widen an existing trade. Resolve the level once, before sizing."""
    if rule not in STOP_RULES:
        raise ValueError("Unknown stop rule")
    ctx, meta = anchors(row)
    d = 1 if row["side"] == "LONG" else -1
    tick = instrument_tick(row)
    atr = number(ctx.get("atr"))
    if not tick or not atr or atr <= 0:
        return None
    spread = zone.center * row["decision_spread_bps"] / 10000
    buffer = max(0.2 * atr, 2 * spread, 2 * tick, noise_atr * atr)
    edge = zone.low if d == 1 else zone.high
    if rule == "original":
        value = row["stop_loss"] - float(meta.get("funding_shift") or 0)
    elif rule == "structure":
        pivot = number((meta.get("pivots") or {}).get("low" if d == 1 else "high"))
        levels = [pivot, *(meta.get("hvn") or [])]
        levels = [float(x) for x in levels if number(x) and 0 < float(x) and d * (edge - float(x)) >= 0]
        if not levels:
            return None
        value = min(levels, key=lambda p: abs(edge - p)) - d * buffer
    else:
        if trigger is None or not trigger.swept:
            return None
        value = trigger.extreme - d * buffer
    stop = tick_price(value, tick, d < 0)
    if stop <= 0 or d * (zone.center - stop) <= 0:
        return None
    return stop


@dataclass
class StructureExit:
    edge: float
    tick: float
    early: bool = False
    protect: bool = False
    fee_distance: float = 0.0
    previous: deque = field(default_factory=lambda: deque(maxlen=3))
    swing: float | None = None
    armed: bool = False

    def step(self, bar, active, entry, d, partial, mfe):
        # Volume on a closed adverse candle is only a proxy for selling or buying pressure.
        prior = self.previous[-1] if self.previous else None
        self.previous.append(bar)
        close = bar["close"]
        early = bool(
            self.early
            and prior is not None
            and d * (close - self.edge) < 0
            and d * (close - bar["open"]) < 0
            and d * (close - prior["close"]) < 0
            and number(bar["volume"])
            and number(prior["volume"])
            and bar["volume"] > prior["volume"] > 0
        )
        if self.protect and len(self.previous) == 3:
            key = "low" if d == 1 else "high"
            left, center, right = (b[key] for b in self.previous)
            if d * (left - center) > 0 and d * (right - center) > 0:
                if self.swing is not None and d * (center - self.swing) > 0:
                    self.armed = True
                self.swing = center
        # No same-bar stop and no stop beyond the currently executable close.
        if self.armed and self.swing is not None:
            fee_stop = tick_price(entry + d * self.fee_distance, self.tick, d > 0)
            behind = tick_price(self.swing - d * self.tick, self.tick, d < 0)
            candidate = max(fee_stop, behind) if d > 0 else min(fee_stop, behind)
            if d * (close - candidate) > 0 and d * (candidate - active) > 0:
                active = candidate
        return active, early


def after_exit(case, path, target):
    """Continue until the original horizon. Start strictly after the exit bar."""
    entry = path["actual_entry_price"]
    risk = abs(entry - path["stop"])
    sign = 1 if case.row["side"] == "LONG" else -1
    outcome = path["outcome_time_ms"]
    tail = [bar for bar in case.bars if bar["event_time_ms"] > outcome]
    stats = {"bars": len(tail), "first": None, "target_reached": None, "best_r": None, "worst_r": None}
    if not tail:
        return stats
    best, worst = ("high", "low") if sign == 1 else ("low", "high")
    levels = [(sign * (bar[best] - entry) / risk, sign * (bar[worst] - entry) / risk) for bar in tail]
    target_r = sign * (target - entry) / risk
    stats.update(
        best_r=max(p[0] for p in levels),
        worst_r=min(p[1] for p in levels),
        target_reached=any(gain >= target_r - 1e-10 for gain, _ in levels),
    )
    if path["plan_status"] in STOPS:
        further = sign * (path["exit_price"] - entry) / risk - 0.5
        for bar, (gain, adverse) in zip(tail, levels):
            if sign * (bar["open"] - target) >= 0:
                stats["first"] = "recovered"
                break
            if adverse <= further or gain >= target_r - 1e-10:
                stats["first"] = "continued" if adverse <= further else "recovered"
                break
        stats["first"] = stats["first"] or "neither"
    return stats
