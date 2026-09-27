"""
core/queries
============
CQRS Query definitions and handlers for side-effect-free data retrieval.
"""

from __future__ import annotations

from core.queries.get_positions import GetPositionsQuery, GetPositionsHandler
from core.queries.get_signals import GetSignalsQuery, GetSignalsHandler
from core.queries.get_performance import GetPerformanceQuery, GetPerformanceHandler

__all__ = [
    "GetPositionsQuery",
    "GetPositionsHandler",
    "GetSignalsQuery",
    "GetSignalsHandler",
    "GetPerformanceQuery",
    "GetPerformanceHandler",
]
