"""P1.2b · opportunity-ranking-v1: which opportunities a branch takes when it
groups them and has room for only some.

A branch policy may hold admitted setups for ``batch_window_ms`` and then take
at most ``max_per_batch`` of them, best first by ``rank_by``. The held setups
are registered when the batch closes, so the wait is real: quotes that arrive
while a setup waits cannot fill it. A batch closes on the first event that
arrives at or after its close time, so a setup never sees later arrivals before
its batch is decided, and nothing that arrives later can take an earlier
batch's place.

``rank_by`` names a number captured with the setup at signal time, looked up
in ``ranking_features``, then ``metadata``, then the event itself:

* ``arrival`` keeps the current first-come order;
* a captured field such as ``planned_rr`` or ``setup_score`` is a simple rule;
* ``expected_incremental_usdt`` is the candidate, built with
  :func:`expected_incremental_usdt` from estimates known at signal time.

Missing or non-finite scores rank last and are counted. A policy with neither
key keeps the earlier behaviour exactly.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Mapping, Optional, Tuple

VERSION = "opportunity-ranking-v1"
POLICY_KEYS = ("rank_by", "batch_window_ms", "max_per_batch")
ARRIVAL = "arrival"


def validate_policy(branch: Mapping[str, Any]) -> None:
    rank_by = branch.get("rank_by", ARRIVAL)
    if not isinstance(rank_by, str) or not rank_by:
        raise ValueError("rank_by must name a captured field or 'arrival'")
    window = branch.get("batch_window_ms", 0)
    if isinstance(window, bool) or not isinstance(window, int) or window < 0:
        raise ValueError("batch_window_ms must be a non-negative integer")
    cap = branch.get("max_per_batch")
    if cap is not None and (isinstance(cap, bool) or not isinstance(cap, int) or cap < 1):
        raise ValueError("max_per_batch must be a positive integer")
    if cap is not None and window == 0 and rank_by != ARRIVAL:
        raise ValueError("Ranking with a cap needs a batch window; with no window every setup is its own batch")


def active(branch: Mapping[str, Any]) -> bool:
    return any(key in branch for key in POLICY_KEYS)


def score(event: Mapping[str, Any], rank_by: str) -> Optional[float]:
    if rank_by == ARRIVAL:
        return None
    for source in (event.get("ranking_features") or {}, event.get("metadata") or {}, event):
        if rank_by in source:
            value = source[rank_by]
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                return None
            return float(value)
    return None


def expected_incremental_usdt(fill_probability: float, expected_net_r_if_filled: float,
                              risk_usdt: float) -> float:
    """Expected USDT a setup adds, from estimates known at signal time.

    ``expected_net_r_if_filled`` must already be net of fees, slippage and
    funding, as the payoff heads in ``learning.economic_payoff`` are. Costs are
    therefore not subtracted again here. Likewise, do not pass a fill
    probability that the R estimate already includes.
    """
    values = (fill_probability, expected_net_r_if_filled, risk_usdt)
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in values):
        raise ValueError("Ranking inputs must be finite numbers")
    if not 0 <= fill_probability <= 1:
        raise ValueError("fill_probability must be in [0, 1]")
    if risk_usdt < 0:
        raise ValueError("risk_usdt must be non-negative")
    return float(fill_probability) * float(expected_net_r_if_filled) * float(risk_usdt)


def per_capital_hour(value_usdt: float, margin_usdt: float, expected_hold_hours: float) -> Optional[float]:
    """Expected USDT per USDT-hour of margin held; None when either is zero."""
    occupied = float(margin_usdt) * float(expected_hold_hours)
    return float(value_usdt) / occupied if occupied > 0 else None


class Batcher:
    """Holds admitted setups for one branch and decides each batch once."""

    def __init__(self, branch: Mapping[str, Any]) -> None:
        self.rank_by = branch.get("rank_by", ARRIVAL)
        self.window = int(branch.get("batch_window_ms", 0))
        self.cap = branch.get("max_per_batch")
        self.held: List[Tuple[int, str, Dict[str, Any], Dict[str, Any]]] = []
        self.close_ms: Optional[int] = None
        self.batches = 0
        self.waits: List[int] = []
        self.ranked_out = 0
        self.missing_scores = 0
        self.largest_batch = 0

    def due(self, received_ms: int) -> bool:
        return bool(self.held) and received_ms >= self.close_ms

    def add(self, index: int, key: str, event: Dict[str, Any], setup: Dict[str, Any]) -> None:
        if not self.held:
            self.close_ms = int(event["received_ms"]) + self.window
        self.held.append((index, key, event, setup))

    def decide(self) -> Tuple[int, List[Tuple[str, Dict[str, Any], Dict[str, Any], Optional[float]]],
                              List[Tuple[str, Dict[str, Any], Optional[float], int]]]:
        """Return the close time, the setups taken (best first) and those left."""
        close = int(self.close_ms)
        scored = []
        for index, key, event, setup in self.held:
            value = score(event, self.rank_by)
            if self.rank_by != ARRIVAL and value is None:
                self.missing_scores += 1
            # Higher score first; missing last; arrival order breaks ties.
            order = (0, index) if self.rank_by == ARRIVAL else ((1, 0.0, index) if value is None
                                                                 else (0, -value, index))
            scored.append((order, key, event, setup, value))
        scored.sort(key=lambda item: item[0])
        limit = len(scored) if self.cap is None else int(self.cap)
        taken, left = [], []
        for position, (_, key, event, setup, value) in enumerate(scored, start=1):
            self.waits.append(close - int(event["received_ms"]))
            if position <= limit:
                taken.append((key, event, setup, value))
            else:
                left.append((key, event, value, position))
        self.ranked_out += len(left)
        self.batches += 1
        self.largest_batch = max(self.largest_batch, len(scored))
        self.held, self.close_ms = [], None
        return close, taken, left

    def summary(self) -> Dict[str, Any]:
        waits = sorted(self.waits)
        return {"version": VERSION, "rank_by": self.rank_by, "batch_window_ms": self.window,
                "max_per_batch": self.cap, "batches": self.batches,
                "largest_batch": self.largest_batch, "ranked_out": self.ranked_out,
                "missing_scores": self.missing_scores,
                "wait_ms": {"mean": sum(waits) / len(waits) if waits else None,
                            "max": waits[-1] if waits else None}}


def same_batching(baseline: Mapping[str, Any], candidate: Mapping[str, Any]) -> bool:
    """True when the two branches wait the same way, so ranking alone differs."""
    return (int(baseline.get("batch_window_ms", 0)) == int(candidate.get("batch_window_ms", 0))
            and baseline.get("max_per_batch") == candidate.get("max_per_batch"))


def policy_note(baseline: Mapping[str, Any], candidate: Mapping[str, Any]) -> Dict[str, Any]:
    return {"version": VERSION,
            "baseline_rank_by": baseline.get("rank_by", ARRIVAL),
            "candidate_rank_by": candidate.get("rank_by", ARRIVAL),
            "same_batching": same_batching(baseline, candidate),
            "note": None if same_batching(baseline, candidate) else
            "The branches batch or cap differently, so the difference mixes waiting and capacity with ranking."}
