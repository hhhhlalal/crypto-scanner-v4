"""Tách chênh lệch PnL giữa hai lần chạy PAPER cùng dữ liệu (P1.1).

Khi chạy lại cùng chuỗi báo giá với chi phí khác, PnL USDT đổi vì bốn lý do.
Module tách chúng cho từng vị thế đã đóng:

``fill_price``
    Giá khớp khác (ví dụ trượt giá lớn hơn), tính ở khối lượng của lần gốc.
``cost_at_fixed_quantity``
    Phí, trượt giá ghi riêng và funding khác, tính ở khối lượng của lần gốc.
    Chi phí cao hơn thì phần này không bao giờ dương.
``sizing``
    Khối lượng khác vì kích thước lệnh phụ thuộc chi phí dự tính.
``selection``
    Vị thế chỉ được cấp vốn ở một trong hai lần (tập lệnh thay đổi).

Với vị thế có ở cả hai lần, gọi ``q`` là khối lượng, ``g`` và ``c`` là lãi gộp
và chi phí trên một đơn vị:

    Δ = q₀(g₁ − g₀) − q₀(c₁ − c₀) + (q₁ − q₀)(g₁ − c₁)

Tổng bốn phần bằng đúng chênh lệch PnL ròng. Chỉ đọc.
"""

from __future__ import annotations

import math
from typing import Any, Dict, Optional

COST_ATTRIBUTION_VERSION = "cost-attribution-v1"


def _number(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def closed_positions(conn: Any, account_id: Optional[str] = None) -> Dict[str, Dict[str, float]]:
    sql = """SELECT paper_trade_id, quantity, net_pnl_usdt, cost_usdt FROM paper_portfolio_positions
             WHERE allocation_status='CLOSED' AND net_pnl_usdt IS NOT NULL"""
    params = []
    if account_id is not None:
        sql += " AND account_id=?"
        params.append(account_id)
    out = {}
    for row in conn.execute(sql, params):
        quantity, net, cost = (_number(row[key]) for key in ("quantity", "net_pnl_usdt", "cost_usdt"))
        if quantity is None or quantity <= 0 or net is None or cost is None:
            continue
        out[str(row["paper_trade_id"])] = {"quantity": quantity, "net": net, "cost": cost,
                                           "gross": net + cost}
    return out


def attribute(base_conn: Any, variant_conn: Any, account_id: Optional[str] = None) -> Dict[str, Any]:
    """Chênh lệch PnL ròng của ``variant`` so với ``base``, tách theo lý do."""
    base, variant = closed_positions(base_conn, account_id), closed_positions(variant_conn, account_id)
    parts = {"fill_price": 0.0, "cost_at_fixed_quantity": 0.0, "sizing": 0.0,
             "selection_only_in_base": 0.0, "selection_only_in_variant": 0.0}
    for trade_id in base.keys() & variant.keys():
        b, v = base[trade_id], variant[trade_id]
        q0, q1 = b["quantity"], v["quantity"]
        g0, g1 = b["gross"] / q0, v["gross"] / q1
        c0, c1 = b["cost"] / q0, v["cost"] / q1
        parts["fill_price"] += q0 * (g1 - g0)
        parts["cost_at_fixed_quantity"] -= q0 * (c1 - c0)
        parts["sizing"] += (q1 - q0) * (g1 - c1)
    for trade_id in base.keys() - variant.keys():
        parts["selection_only_in_base"] -= base[trade_id]["net"]
    for trade_id in variant.keys() - base.keys():
        parts["selection_only_in_variant"] += variant[trade_id]["net"]
    total = sum(v["net"] for v in variant.values()) - sum(b["net"] for b in base.values())
    return {"version": COST_ATTRIBUTION_VERSION, "delta_net_pnl_usdt": total,
            "parts_usdt": parts, "unexplained_usdt": total - sum(parts.values()),
            "positions": {"common": len(base.keys() & variant.keys()),
                          "only_in_base": len(base.keys() - variant.keys()),
                          "only_in_variant": len(variant.keys() - base.keys())}}
