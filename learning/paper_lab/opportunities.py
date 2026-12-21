"""Blinded G0 comparisons. Monetary fields and per-intent events stay in memory."""

from collections import Counter, defaultdict
from dataclasses import dataclass

from .competition import CATEGORIES, AllocationLog, downstream
from .journal import DAY

PAIRS = (
    ("K2", "A"),
    ("T1", "A"),
    ("K3", "A"),
    ("K9_0", "A"),
    ("K9", "K9_0"),
    ("K9", "A"),
)
FIELDS = (
    *CATEGORIES,
    "opportunities",
    "registered",
    "blocked",
    "unverified",
    "comparable",
    "control_admitted",
    "candidate_admitted",
    "changed_admission",
    "changed_action",
    "changed_fill",
    "control_filled",
    "candidate_filled",
    "control_funded",
    "candidate_funded",
    "gained_funding",
    "lost_funding",
    "resized",
    "both_funded",
    "changed_management",
    "changed_exit",
    "cost_limit",
    "off_tick",
    "tradfi",
    "unknown_class",
)


@dataclass(frozen=True)
class Event:
    admitted: bool = False
    fill: tuple | None = None
    contracts: float | None = None
    management: tuple | None = None
    exit: tuple | None = None
    reason: str | None = None
    unknown: bool = False


ABSENT = Event()


def event(path, settled):
    status = path["plan_status"]
    if status in ("UNKNOWN", "SKIP"):
        return Event(reason=path.get("reason"), unknown=status == "UNKNOWN")
    at = path.get("fill_time_ms")
    fill = (at, path["actual_entry_price"]) if at is not None else None
    if settled is None:
        return Event(True, fill)
    if fill is None:
        raise ValueError("Funded opportunity has no fill")
    return Event(
        admitted=True,
        fill=fill,
        contracts=settled["filled_contracts"],
        management=(
            settled["be_effective_ms"],
            settled["active_stop"],
            settled["partial_time_ms"],
            settled["applied_fraction"],
        ),
        exit=(settled["known_at_ms"], settled["exit_price"], settled["status"]),
        unknown=settled["filled_contracts"] is None,
    )


def delta(control, candidate):
    """Compare actual management and exits only where both books received capital."""
    if control.unknown or candidate.unknown:
        return Counter(unverified=1)
    left, right = control.contracts is not None, candidate.contracts is not None
    both = left and right
    management = both and control.management != candidate.management
    return Counter(
        comparable=1,
        control_admitted=int(control.admitted),
        candidate_admitted=int(candidate.admitted),
        changed_admission=int(control.admitted != candidate.admitted),
        changed_action=int(
            control.admitted != candidate.admitted
            or control.fill != candidate.fill
            or management
        ),
        changed_fill=int(control.fill != candidate.fill),
        control_filled=int(control.fill is not None),
        candidate_filled=int(candidate.fill is not None),
        control_funded=int(left),
        candidate_funded=int(right),
        gained_funding=int(right and not left),
        lost_funding=int(left and not right),
        resized=int(both and control.contracts != candidate.contracts),
        both_funded=int(both),
        changed_management=int(management),
        changed_exit=int(both and control.exit != candidate.exit),
        cost_limit=int(candidate.reason == "cost_above_0.20R"),
        off_tick=int(candidate.reason == "off_tick"),
        tradfi=int(candidate.reason == "tradfi"),
    )


class Opportunities:
    """Use the same decision cohort for every book, including blocked and missing paths."""

    def __init__(self):
        self.rows = {}
        self.books = {}
        self.allocations = defaultdict(AllocationLog)
        self.invalid = set()
        self.classes = {}
        self.days = ()

    def begin(self, decisions, journal, cases, classes, days):
        if self.days or journal is None:
            raise ValueError("Need a fresh comparison and a journal")
        self.days = tuple(days)
        registered = {(c.row["signal_decided_at_ms"], c.key) for c in cases}
        blocked = {(t, k) for t, k, _ in journal.blocked}
        expected = {(t, k, "registered") for k, (t, _) in journal.registered.items()}
        expected.update((t, k, "blocked_active") for t, k in journal.attempts)
        common = decisions & expected
        for t, k, outcome in sorted(
            decisions | expected, key=lambda x: (x[0], str(x[1]), x[2])
        ):
            key = (t, k)
            if key in self.rows or not k or t // DAY not in self.days:
                raise ValueError("Conflicting or out-of-scope opportunity")
            self.rows[key] = outcome
            if (
                (t, k, outcome) not in common
                or (
                    outcome == "registered"
                    and (key not in registered or k in journal.unusable)
                )
                or (outcome == "blocked_active" and key not in blocked)
            ):
                self.invalid.add(key)
            if outcome == "registered":
                self.classes[key] = classes.get(k, "UNKNOWN")

    def record(self, name, cases, paths, book):
        if name in self.books:
            raise ValueError("Duplicate replay")
        settlements = book.get("settled_by_id", {})
        result = {}
        for case in cases:
            key = (case.row["signal_decided_at_ms"], case.key)
            if key in result:
                raise ValueError("Duplicate opportunity")
            if key not in self.rows:
                # A verified registration absent from the observer is a coverage failure.
                self.rows[key] = "registered"
                self.invalid.add(key)
            result[key] = event(paths[case.key], settlements.get(case.key))
        if len(result) != len(paths) or sum(
            x.exit is not None for x in result.values()
        ) != book.get("funded", 0):
            raise ValueError("Incomplete opportunity accounting")
        self.books[name] = result

    def compare(self, name, control):
        left, right = self.books[control], self.books[name]
        daily = {day: Counter(dict.fromkeys(FIELDS, 0)) for day in self.days}
        for key, outcome in self.rows.items():
            counts = daily[key[0] // DAY]
            counts["opportunities"] += 1
            counts["registered" if outcome == "registered" else "blocked"] += 1
            if self.classes.get(key) == "UNKNOWN":
                counts["unknown_class"] += 1
            if key in self.invalid:
                counts["unverified"] += 1
                continue
            a, b = left.get(key, ABSENT), right.get(key, ABSENT)
            counts.update(delta(a, b))
            counts.update(
                downstream(
                    a,
                    b,
                    self.allocations[control].rows.get(key),
                    self.allocations[name].rows.get(key),
                )
            )
        total = Counter()
        for counts in daily.values():
            total.update(counts)
        return {
            "totals": dict(total),
            "daily": [{"day": d, **counts} for d, counts in daily.items()],
        }

    def report(self):
        return {
            f"{name}_vs_{control}": self.compare(name, control)
            for name, control in PAIRS
        }
