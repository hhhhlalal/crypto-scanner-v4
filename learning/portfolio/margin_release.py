"""P0.6 margin-release-v1: margin of the part closed at a partial take-profit is freed then.

Before this version the whole margin stayed reserved until the final close.
With it, a position that has taken a partial at or before the time asked about
holds only ``margin x (1 - applied fraction)``. The share freed is booked once as
a ``RELEASE`` ledger row (leg ``partial``) at the partial's time. Reads at an
earlier decision time do not see a partial that happened later.

Rollback: ``PAPER_ACCOUNT_RELEASE_MARGIN_ON_PARTIAL=false`` keeps the old rule.
"""

from __future__ import annotations

from typing import Any, Optional

from learning.portfolio import account_ledger
from learning.execution.partial_exit import applied_fraction

MARGIN_RELEASE_VERSION = "margin-release-v1"
PARTIAL_LEG = "partial"


def enabled(config: Any) -> bool:
    return bool(getattr(config, "release_margin_on_partial", True))


def _keys(row: Any) -> Any:
    return row.keys() if hasattr(row, "keys") else ()


def released_fraction(row: Any, as_of_ms: Optional[int] = None) -> float:
    """Share of the position closed by a partial known by ``as_of_ms`` (now when None)."""
    if "partial_time_ms" not in _keys(row) or row["partial_time_ms"] is None:
        return 0.0
    if as_of_ms is not None and int(row["partial_time_ms"]) > int(as_of_ms):
        return 0.0
    return applied_fraction(row)


def held_margin(row: Any, config: Any, as_of_ms: Optional[int] = None) -> float:
    margin = float(row["margin_usdt"] or 0.0)
    if not enabled(config):
        return margin
    return margin * (1.0 - released_fraction(row, as_of_ms))


def book_partial_release(portfolio: Any, conn: Any, position: Any, trade: Any,
                         now_ms: int, strategy: Optional[str] = None) -> bool:
    """Write the partial's RELEASE row once. Returns whether it was new."""
    if not enabled(portfolio.config) or trade["partial_time_ms"] is None:
        return False
    fraction = applied_fraction(trade)
    if not 0.0 < fraction < 1.0:
        return False
    margin = float(position["margin_usdt"] or 0.0)
    _, new = account_ledger.record(
        conn, account_id=portfolio.account_id, kind="RELEASE", leg=PARTIAL_LEG,
        occurred_at_ms=int(trade["partial_time_ms"]), known_at_ms=int(now_ms),
        strategy=strategy, source="portfolio_partial_release",
        paper_trade_id=str(trade["paper_trade_id"]), side=str(trade["side"]),
        metadata={"version": MARGIN_RELEASE_VERSION, "applied_fraction": fraction,
                  "released_margin_usdt": margin * fraction,
                  "held_margin_usdt": margin * (1.0 - fraction)})
    return new
