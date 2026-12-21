"""Capture pre-allocation evidence inside disposable books. No event details in G0 output."""

from dataclasses import dataclass

LIMITS = frozenset(
    {
        "BLOCKED_PORTFOLIO_RISK",
        "REJECTED_NO_FREE_MARGIN",
        "BLOCKED_CORRELATION",
        "BLOCKED_STRESS_LOSS",
        "SCALED_PORTFOLIO_RISK",
    }
)
CATEGORIES = (
    "same_fill",
    "competing_capital",
    "occupied_symbol",
    "allocation_unattributed",
)


@dataclass(frozen=True)
class Allocation:
    previous: tuple
    reason: str


class AllocationLog:
    def __init__(self):
        self.rows = {}

    def capture(self, case, pending, risks, position=None, *, reason=None):
        # Snapshot only state effective at this fill. In particular the
        # precomputed path beside each pending trade contains future exits.
        key = (case.row["signal_decided_at_ms"], case.key)
        if key in self.rows:
            raise ValueError("Duplicate allocation event")
        previous = tuple(
            sorted(
                (
                    k,
                    trade["fill_time_ms"],
                    risks[k],
                    trade.get("partial_fraction_applied") or 0,
                )
                for k, (trade, _, _) in pending.items()
            )
        )
        if position is not None:
            reason = position["allocation_status"]
            if position["portfolio_risk_status"] == "SCALED_PORTFOLIO_RISK":
                reason = "SCALED_PORTFOLIO_RISK"
        self.rows[key] = Allocation(previous, reason or "unknown")


def downstream(left, right, a, b):
    # A direct rejection or different entry is not evidence of competing capital.
    if left.unknown or right.unknown or left.fill is None or left.fill != right.fill:
        return {}
    result = {"same_fill": 1}
    if left.contracts == right.contracts:
        return result
    category = "allocation_unattributed"
    if a and b and a.previous != b.previous:
        if any(x.previous and x.reason == "symbol_already_open" for x in (a, b)):
            category = "occupied_symbol"
        elif any(x.previous and x.reason in LIMITS for x in (a, b)):
            category = "competing_capital"
    result[category] = 1
    return result
