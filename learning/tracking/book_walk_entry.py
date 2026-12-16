"""Giá vào lệnh PAPER khi kích thước lớn hơn khối lượng ở giá tốt nhất.

Quote live chỉ có giá và khối lượng ở mức tốt nhất. Khi vị thế đã được cấp
vốn lớn hơn khối lượng đó, phần còn lại đi qua các mức sâu hơn của sổ lệnh
đã lưu lúc tín hiệu (``depth_ladder_json``), dời theo tỉ lệ giá touch hiện
tại. Đây là ước lượng, nên kết quả luôn ghi ``depth_source`` và
``estimated``. Kích thước được tính hai lượt: lượt hai thu nhỏ khối lượng để
lỗ tại SL với giá trung bình mới không vượt ngân sách rủi ro đã duyệt ở giá
touch. Module không gọi mạng và không đặt lệnh.
"""

from __future__ import annotations

import json
import math
from decimal import Decimal, InvalidOperation, ROUND_DOWN
from typing import Any, Dict, List, Optional, Tuple

from learning.execution.book_fill import FULL, walk_book
from learning.execution.fill_quality import classify_entry, label, ladder_age_ms

BOOK_WALK_MODEL = "book-walk-v1"
TOUCH_MODEL = "touch"


def _number(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _floor_step(value: float, step: Optional[float]) -> float:
    if step is None or step <= 0:
        return float(value)
    try:
        units = (Decimal(str(value)) / Decimal(str(step))).to_integral_value(rounding=ROUND_DOWN)
        return float(units * Decimal(str(step)))
    except (InvalidOperation, ValueError, ZeroDivisionError):
        return 0.0


def _parse_json(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def ladder_levels(
    ladder: Dict[str, Any], side: str, touch_price: float
) -> List[Tuple[float, float]]:
    """Các mức sâu hơn touch từ ladder lúc tín hiệu, dời theo giá touch hiện tại."""
    direction = 1 if side == "LONG" else -1
    key, best_key = ("ask_levels", "best_ask") if direction > 0 else ("bid_levels", "best_bid")
    best = _number(ladder.get(best_key))
    if best is None or best <= 0 or touch_price <= 0:
        return []
    factor = touch_price / best
    levels: List[Tuple[float, float]] = []
    for level in ladder.get(key) or []:
        if not isinstance(level, (list, tuple)) or len(level) < 2:
            continue
        price, quantity = _number(level[0]), _number(level[1])
        if price is None or quantity is None or price <= 0 or quantity <= 0:
            continue
        shifted = price * factor
        if direction * (shifted - touch_price) > touch_price * 1e-12:
            levels.append((shifted, quantity))
    return levels


def fresh_ladder(trade: Any, now_ms: int, max_ladder_age_ms: int) -> Dict[str, Any]:
    """Ladder lúc tín hiệu, hoặc ``{}`` nếu thiếu hay quá cũ."""
    keys = trade.keys() if hasattr(trade, "keys") else ()
    if "depth_ladder_json" not in keys or "order_book_observed_at_ms" not in keys:
        return {}
    observed = _number(trade["order_book_observed_at_ms"])
    if observed is None or now_ms - observed > max_ladder_age_ms or observed > now_ms:
        return {}
    return _parse_json(trade["depth_ladder_json"])


def walkable_depth_notional(
    ladder: Dict[str, Any],
    side: str,
    touch_price: float,
    touch_quantity: Optional[float],
    max_slippage_bps: float,
) -> Optional[float]:
    """Notional phía đối ứng từ touch tới giá xấu nhất cho phép.

    Dùng làm "visible depth" cho trần tham gia độ sâu khi bật book walk, để
    vị thế không bị giới hạn bởi riêng mức giá tốt nhất. Trả None khi thiếu
    khối lượng ở touch.
    """
    touch_qty = _number(touch_quantity)
    if touch_qty is None or touch_qty < 0 or touch_price <= 0:
        return None
    direction = 1 if str(side).upper() == "LONG" else -1
    limit = touch_price * (1.0 + direction * float(max_slippage_bps) / 10_000.0)
    total = touch_qty * touch_price
    for price, quantity in ladder_levels(ladder, str(side).upper(), touch_price):
        if direction * (price - limit) <= touch_price * 1e-12:
            total += price * quantity
    return total


def plan_book_walk_entry(
    *,
    side: str,
    touch_price: float,
    touch_quantity: Optional[float],
    quantity: float,
    stop_loss: float,
    ladder: Dict[str, Any],
    max_slippage_bps: float,
    quantity_step: Optional[float] = None,
) -> Dict[str, Any]:
    """Quyết định giá và khối lượng vào lệnh. Hàm thuần, không ghi DB.

    ``status``: ``TOUCH`` (giữ nguyên giá touch), ``BOOK_WALK`` (giá trung
    bình mới), ``NO_DEPTH`` (thiếu dữ liệu, giữ nguyên giá touch).
    """
    side = str(side).upper()
    direction = 1 if side == "LONG" else -1
    touch_qty = _number(touch_quantity)
    base = {
        "model": BOOK_WALK_MODEL,
        "side": side,
        "touch_price": touch_price,
        "touch_quantity": touch_qty,
        "requested_quantity": quantity,
        "max_slippage_bps": max_slippage_bps,
    }
    if touch_qty is None or touch_qty <= 0:
        return {**base, "status": "NO_DEPTH", "reason": "missing_touch_quantity"}
    if quantity <= touch_qty * (1.0 + 1e-9):
        return {**base, "status": "TOUCH", "reason": "fits_top_of_book"}
    deeper = ladder_levels(ladder, side, touch_price)
    if not deeper:
        return {**base, "status": "NO_DEPTH", "reason": "missing_depth_ladder"}

    levels = [(touch_price, touch_qty)] + deeper
    first = walk_book(levels, side, quantity=quantity, max_slippage_bps=max_slippage_bps)
    if not first.filled_quantity or first.average_price is None:
        return {**base, "status": "NO_DEPTH", "reason": first.reason}
    average = first.average_price
    touch_risk = abs(touch_price - stop_loss)
    average_risk = direction * (average - stop_loss)
    if touch_risk <= 0 or average_risk <= 0:
        return {**base, "status": "REJECT", "reason": "average_price_beyond_stop"}

    # Lượt 2: giữ lỗ tại SL trong ngân sách đã duyệt ở giá touch.
    scale = min(1.0, touch_risk / average_risk)
    target = _floor_step(min(quantity, first.filled_quantity) * scale, quantity_step)
    if target <= 0:
        return {**base, "status": "REJECT", "reason": "quantity_below_step"}
    second = walk_book(levels, side, quantity=target, max_slippage_bps=max_slippage_bps)
    filled = _floor_step(second.filled_quantity, quantity_step)
    if filled <= 0 or second.average_price is None:
        return {**base, "status": "REJECT", "reason": "quantity_below_step"}
    if filled < second.filled_quantity * (1.0 - 1e-12):
        second = walk_book(levels, side, quantity=filled, max_slippage_bps=max_slippage_bps)
    return {
        **base,
        "status": "BOOK_WALK",
        "reason": "partial_depth" if first.status != FULL else "filled",
        "depth_source": "signal_depth_ladder_scaled",
        "estimated": True,
        "quantity": second.filled_quantity,
        "average_price": second.average_price,
        "worst_price": second.worst_price,
        "levels_used": second.levels_used,
        "fill_ratio": second.filled_quantity / quantity if quantity > 0 else 0.0,
        "slippage_bps_vs_touch": second.slippage_bps_vs_touch,
        "first_pass_average_price": average,
        "first_pass_status": first.status,
    }


def apply_book_walk_entry(
    conn: Any,
    portfolio: Any,
    trade: Any,
    quote: Dict[str, Any],
    *,
    max_slippage_bps: float,
    max_ladder_age_ms: int,
    now_ms: int,
    fresh_ladder_age_ms: int = 2000,
) -> Dict[str, Any]:
    """Điều chỉnh vị thế PAPER vừa cấp vốn theo kết quả đi qua sổ lệnh."""
    trade_id = str(trade["paper_trade_id"])
    side = str(trade["side"]).upper()
    position = conn.execute(
        """SELECT quantity, notional_usdt, margin_usdt, estimated_costs_usdt, execution_json
           FROM paper_portfolio_positions WHERE account_id=? AND paper_trade_id=?""",
        (portfolio.account_id, trade_id),
    ).fetchone()
    if position is None:
        return {"status": "NO_POSITION"}
    quantity = _number(position["quantity"])
    if quantity is None or quantity <= 0:
        return {"status": "NO_POSITION"}
    touch = float(quote["ask"] if side == "LONG" else quote["bid"])
    touch_qty = _number(quote.get("ask_qty" if side == "LONG" else "bid_qty"))
    ladder = fresh_ladder(trade, now_ms, max_ladder_age_ms)
    rules = _parse_json(trade["exchange_rules_json"] if "exchange_rules_json" in trade.keys() else None)
    plan = plan_book_walk_entry(
        side=side,
        touch_price=touch,
        touch_quantity=touch_qty,
        quantity=quantity,
        stop_loss=float(trade["stop_loss"]),
        ladder=ladder,
        max_slippage_bps=max_slippage_bps,
        quantity_step=_number(rules.get("quantity_step")),
    )
    age = ladder_age_ms(trade, now_ms) if ladder else None
    plan = {**plan, **label(classify_entry(plan, age, fresh_ladder_age_ms),
                            ladder_age_ms=age, fresh_ladder_age_ms=fresh_ladder_age_ms)}
    fill_json = json.dumps(plan, sort_keys=True, separators=(",", ":"))
    if plan["status"] != "BOOK_WALK":
        conn.execute(
            "UPDATE paper_trades SET entry_fill_model=?, entry_fill_json=? WHERE paper_trade_id=?",
            (TOUCH_MODEL, fill_json, trade_id),
        )
        return plan

    new_quantity = float(plan["quantity"])
    average = float(plan["average_price"])
    stop = float(trade["stop_loss"])
    old_notional = _number(position["notional_usdt"]) or 0.0
    new_notional = new_quantity * average
    old_margin = _number(position["margin_usdt"]) or 0.0
    new_margin = old_margin * new_notional / old_notional if old_notional > 0 else old_margin
    actual_risk = new_quantity * abs(average - stop)
    costs = _number(position["estimated_costs_usdt"]) or 0.0
    execution = _parse_json(position["execution_json"])
    execution["book_walk"] = plan
    conn.execute(
        """UPDATE paper_portfolio_positions SET quantity=?, notional_usdt=?, margin_usdt=?,
           actual_risk_usdt=?, total_risk_at_stop_usdt=?, entry_price=?, execution_json=?,
           updated_at_ms=? WHERE account_id=? AND paper_trade_id=?""",
        (new_quantity, new_notional, new_margin, actual_risk, actual_risk + costs, average,
         json.dumps(execution, sort_keys=True, separators=(",", ":")), now_ms,
         portfolio.account_id, trade_id),
    )
    conn.execute(
        """UPDATE paper_trades SET actual_entry_price=?, entry_fill_model=?, entry_fill_json=?
           WHERE paper_trade_id=?""",
        (average, BOOK_WALK_MODEL, fill_json, trade_id),
    )
    return plan
