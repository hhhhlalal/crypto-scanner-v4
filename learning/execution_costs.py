"""Chi phí thực hiện của vị thế PAPER đã đóng, tách theo nhóm (P1.1).

Chi phí là ``cost_usdt`` của vị thế (phí, trượt giá, funding đã ghi), quy ra
điểm cơ bản trên danh nghĩa lúc vào. Nhóm theo mã, giờ UTC lúc vào, quy mô
danh nghĩa và biến động (ATR lúc tín hiệu chia giá). Chỉ đọc.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

EXECUTION_COSTS_VERSION = "execution-costs-v1"
SIZE_EDGES_USDT = (10.0, 50.0, 250.0, 1000.0)
ATR_EDGES_PCT = (0.25, 0.5, 1.0, 2.0)


def _bucket(value: Optional[float], edges: tuple, unit: str) -> str:
    if value is None or not math.isfinite(value):
        return "unknown"
    low = 0.0
    for edge in edges:
        if value < edge:
            return f"{low:g}-{edge:g}{unit}"
        low = edge
    return f">={edges[-1]:g}{unit}"


def _number(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _stats(costs: List[float]) -> Dict[str, Any]:
    ordered = sorted(costs)
    count = len(ordered)
    def pick(q: float) -> float:
        return ordered[min(count - 1, max(0, math.ceil(q * count) - 1))]
    return {"positions": count, "mean_cost_bps": sum(ordered) / count,
            "p50_cost_bps": pick(0.50), "p95_cost_bps": pick(0.95)}


def cost_breakdown(conn: Any, account_id: Optional[str] = None) -> Dict[str, Any]:
    """Chi phí bps theo mã, giờ UTC, quy mô và biến động cho vị thế đã đóng."""
    sql = """SELECT p.symbol, p.opened_at_ms, p.notional_usdt, p.cost_usdt,
                    t.atr_at_signal, t.current_price_at_signal
             FROM paper_portfolio_positions p JOIN paper_trades t USING(paper_trade_id)
             WHERE p.allocation_status='CLOSED' AND p.closed_at_ms IS NOT NULL"""
    params: List[Any] = []
    if account_id is not None:
        sql += " AND p.account_id=?"
        params.append(account_id)
    groups: Dict[str, Dict[str, List[float]]] = {"symbol": {}, "utc_hour": {}, "size": {}, "volatility": {}}
    skipped = 0
    for row in conn.execute(sql, params):
        notional, cost = _number(row["notional_usdt"]), _number(row["cost_usdt"])
        if notional is None or notional <= 0 or cost is None:
            skipped += 1
            continue
        bps = cost / notional * 10_000
        atr, price = _number(row["atr_at_signal"]), _number(row["current_price_at_signal"])
        atr_pct = atr / price * 100 if atr is not None and price else None
        opened = _number(row["opened_at_ms"])
        hour = f"{int(opened // 3_600_000 % 24):02d}" if opened is not None else "unknown"
        keys = {"symbol": str(row["symbol"]), "utc_hour": hour,
                "size": _bucket(notional, SIZE_EDGES_USDT, "usdt"),
                "volatility": _bucket(atr_pct, ATR_EDGES_PCT, "%atr")}
        for dimension, key in keys.items():
            groups[dimension].setdefault(key, []).append(bps)
    return {"version": EXECUTION_COSTS_VERSION, "skipped_positions": skipped,
            "by": {dimension: {key: _stats(values) for key, values in sorted(buckets.items())}
                   for dimension, buckets in groups.items()}}
