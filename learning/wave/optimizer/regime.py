"""Expanding estimates from completed horizons. No access to the next case's bars."""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from itertools import product
from math import ceil, sqrt

from config import ECONOMIC_LEARNING as ECON
from learning.wave.optimizer.entry import anchors, zones
from learning.wave.optimizer.stops import STOP_RULES
from learning.wave.optimizer.targets import TARGETS, Plan
from learning.wave.entry import number
from learning.wave.metrics import DAY

MATRIX = tuple(Plan(*args) for args in product(range(3), STOP_RULES, TARGETS))
DEFAULTS = {
    "aligned": ("0.original.fixed", "0.structure.runner", "1.structure.structure"),
    "breakout": ("0.original.runner", "0.sweep.fixed", "1.structure.runner"),
    "range": ("0.structure.near", "0.original.structure", "1.sweep.near"),
    "counter": ("0.sweep.near", "0.sweep.structure", "1.sweep.fixed"),
    "volatile": ("0.sweep.structure", "0.structure.fixed", "1.structure.structure"),
    "mixed": ("0.original.structure", "0.structure.fixed", "1.sweep.near"),
}


def regime(row):
    trend, vol = row.get("trend_regime"), row.get("volatility_regime")
    if trend not in ("TREND_UP", "TREND_DOWN", "RANGE", "TRANSITION") or vol not in (
        "HIGH_VOL",
        "NORMAL_VOL",
        "LOW_VOL",
    ):
        return "unknown"
    _, meta = anchors(row)
    score = number(meta.get("trend_4h"))
    d = 1 if row["side"] == "LONG" else -1
    if vol == "HIGH_VOL":
        return "volatile"
    if (
        (trend == "TREND_UP" and d == -1)
        or (trend == "TREND_DOWN" and d == 1)
        or (score is not None and d * (score - 50) <= -10)
    ):
        return "counter"
    if meta.get("breakout_1h") == d:
        return "breakout"
    if trend == "RANGE":
        return "range"
    if trend != "TRANSITION" and score is not None and d * (score - 50) >= 10:
        return "aligned"
    return "mixed"


def candidates(row, full):
    bucket = regime(row)
    if bucket == "unknown":
        return ()
    count = len(zones(row))
    return tuple(p for p in MATRIX if p.zone < count and (full or p.key in DEFAULTS[bucket]))


def eligible(plan, bucket):
    if bucket == "counter":
        return plan.stop == "sweep"
    if bucket == "range":
        return plan.target in ("near", "structure")
    if bucket == "volatile":
        return plan.stop != "original"
    return True


@dataclass(frozen=True)
class Minimum:
    setups: int = ECON.min_terminal_samples
    fills: int = ECON.min_filled_samples
    days: int = ECON.min_training_days
    local_setups: int = 40
    local_fills: int = 20
    local_days: int = 5


@dataclass
class Evidence:
    n: int = 0
    filled: int = 0
    wins: int = 0
    total: float = 0.0
    days: dict = field(default_factory=dict)
    levels: dict = field(default_factory=lambda: defaultdict(Counter))
    reasons: Counter = field(default_factory=Counter)

    def add(self, path):
        self.reasons[path.get("reason") or path["plan_status"]] += 1
        if path["plan_status"] == "UNKNOWN":
            return
        self.n += 1
        self.filled += int(path["fill_time_ms"] is not None)
        value = path["net_r"]
        self.total += value
        self.wins += int(value > 0)
        block = self.days.setdefault(path["decision_ms"] // DAY, [0, 0.0])
        block[0] += 1
        block[1] += value
        for level, result in path.get("barriers", {}).items():
            self.levels[level][result] += 1

    def estimate(self):
        mean = self.total / self.n if self.n else None
        k = len(self.days)
        # Cluster standard error by UTC day. A ranking penalty, not a significance test.
        bound = None
        if k >= 2:
            se = (
                sqrt(k / (k - 1) * sum((value - mean * n) ** 2 for n, value in self.days.values())) / self.n
            )
            bound = mean - 1.96 * se
        return {
            "setups": self.n,
            "fills": self.filled,
            "days": k,
            "p_fill": self.filled / self.n if self.n else None,
            "p_win_given_fill": self.wins / self.filled if self.filled else None,
            "net_r_per_fill": self.total / self.filled if self.filled else None,
            "expected_r_per_setup": mean,
            "penalized_r": bound,
        }

    def report(self):
        return dict(
            self.estimate(),
            reasons=dict(self.reasons),
            barriers={
                level: dict(counts, p_tp_before_sl=counts["tp"] / sum(counts.values()))
                for level, counts in self.levels.items()
            },
        )


class History:
    def __init__(self, minimum=Minimum()):
        self.minimum = minimum
        self.baseline = Evidence()
        self.stats = defaultdict(Evidence)
        self.lifts = defaultdict(Evidence)
        self.noise = defaultdict(Counter)
        self.latest = None

    def learn(self, row, base, outcomes, available):
        if base["plan_status"] == "UNKNOWN":
            return
        self.latest = max(available, self.latest or 0)
        self.baseline.add(base)
        group = (regime(row), row["side"])
        for key, path in outcomes.items():
            self.stats[(*group, key)].add(path)
            if path["plan_status"] != "UNKNOWN":
                self.lifts[(*group, key)].add(dict(path, net_r=path["net_r"] - base["net_r"]))
        # Measure how far winning E0 trades first moved past the registered zone.
        ctx, _ = anchors(row)
        atr = number(ctx.get("atr"))
        if base["net_r"] > 0 and atr and atr > 0 and number(base.get("mae_r")) is not None:
            entry = base["actual_entry_price"]
            d = 1 if row["side"] == "LONG" else -1
            edge = row["entry_low" if d == 1 else "entry_high"]
            penetration = (base["mae_r"] * abs(entry - base["stop"]) - d * (entry - edge)) / atr
            self.noise[group][min(20, max(0, ceil(20 * penetration)))] += 1

    def lift_report(self, key):
        # A missed loser can produce positive lift without an optimizer fill.
        # Never interpret paired differences as a win rate per fill.
        if key not in self.lifts:
            return None
        stats = self.lifts[key].estimate()
        return {k: stats[k] for k in ("setups", "days", "expected_r_per_setup", "penalized_r")}

    def buffer(self, row):
        counts = self.noise.get((regime(row), row["side"]), {})
        total = sum(counts.values())
        if total >= 20:
            n = 0
            for i in sorted(counts):
                n += counts[i]
                if n >= 0.75 * total:
                    return i / 20
        return 0.0

    def ready(self):
        m, b = self.minimum, self.baseline
        return b.n >= m.setups and b.filled >= m.fills and len(b.days) >= m.days

    def choose(self, row, plans):
        if self.latest is not None and self.latest >= row["signal_decided_at_ms"]:
            raise ValueError("Evidence does not predate this decision")
        if not self.ready():
            return None, {"reason": "warming_up"}
        valid = []
        m = self.minimum
        bucket = regime(row)
        for plan in plans:
            stats = self.stats.get((bucket, row["side"], plan.key))
            if (
                not eligible(plan, bucket)
                or not stats
                or stats.n < m.local_setups
                or stats.filled < m.local_fills
                or len(stats.days) < m.local_days
            ):
                continue
            estimate = stats.estimate()
            paired = self.lifts.get((bucket, row["side"], plan.key))
            if not paired or paired.n != stats.n:
                continue
            lift = paired.estimate()
            estimate.update(delta_r_vs_e0=lift["expected_r_per_setup"], penalized_delta_r=lift["penalized_r"])
            if all(estimate[k] is not None and estimate[k] > 0 for k in ("penalized_r", "penalized_delta_r")):
                valid.append((plan, estimate))
        if not valid:
            return None, {"reason": "no_supported_edge"}
        return max(valid, key=lambda pair: (pair[1]["penalized_delta_r"], pair[1]["penalized_r"]))
