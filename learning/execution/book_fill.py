"""Giá khớp PAPER khi đi qua sổ lệnh L2 công khai.

Module thuần, không gọi mạng, không đặt lệnh. Nó trả lời: nếu một lệnh market
kích thước X đi qua sổ lệnh đã quan sát, giá trung bình, khối lượng khớp và
trượt giá so với giá tốt nhất (touch) và mid là bao nhiêu. LONG ăn phía ask
(giá tăng dần), SHORT ăn phía bid (giá giảm dần). ``max_slippage_bps`` là giá
xấu nhất được phép tính từ touch; phần sổ lệnh xa hơn bị bỏ qua và lệnh thành
PARTIAL thay vì khớp ở giá vô lý.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

FULL = "FULL"
PARTIAL = "PARTIAL"
REJECT = "REJECT"

_RELATIVE_TOLERANCE = 1e-9


@dataclass(frozen=True)
class BookFill:
    status: str
    reason: str
    side: str
    requested_quantity: Optional[float]
    requested_notional: Optional[float]
    filled_quantity: float
    filled_notional: float
    average_price: Optional[float]
    touch_price: Optional[float]
    worst_price: Optional[float]
    mid_price: Optional[float]
    limit_price: Optional[float]
    levels_used: int
    fill_ratio: float
    slippage_bps_vs_touch: Optional[float]
    slippage_bps_vs_mid: Optional[float]

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _positive(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def normalize_levels(levels: Iterable[Any], side: str) -> List[Tuple[float, float]]:
    """Lọc mức giá hợp lệ và sắp theo thứ tự lệnh market sẽ ăn.

    ``side`` là phía của lệnh: LONG ăn ask (tăng dần), SHORT ăn bid (giảm dần).
    Mức trùng giá được gộp khối lượng.
    """
    direction = _direction(side)
    merged: Dict[float, float] = {}
    for level in levels or ():
        if not isinstance(level, (list, tuple)) or len(level) < 2:
            continue
        price = _positive(level[0])
        quantity = _positive(level[1])
        if price is None or quantity is None:
            continue
        merged[price] = merged.get(price, 0.0) + quantity
    return sorted(merged.items(), key=lambda item: item[0], reverse=direction < 0)


def _direction(side: str) -> int:
    normalized = str(side or "").upper()
    if normalized in ("LONG", "BUY"):
        return 1
    if normalized in ("SHORT", "SELL"):
        return -1
    raise ValueError(f"side không hợp lệ: {side!r}")


def mid_from_book(bids: Iterable[Any], asks: Iterable[Any]) -> Optional[float]:
    best_bid = normalize_levels(bids, "SHORT")
    best_ask = normalize_levels(asks, "LONG")
    if not best_bid or not best_ask:
        return None
    bid, ask = best_bid[0][0], best_ask[0][0]
    if ask < bid:
        return None
    return (bid + ask) / 2.0


def _bps(direction: int, price: Optional[float], reference: Optional[float]) -> Optional[float]:
    if price is None or reference is None or reference <= 0:
        return None
    # Dương = xấu hơn reference cho phía của lệnh.
    return direction * (price - reference) / reference * 10_000.0


def walk_book(
    levels: Sequence[Any],
    side: str,
    *,
    quantity: Optional[float] = None,
    notional: Optional[float] = None,
    max_slippage_bps: Optional[float] = None,
    mid_price: Optional[float] = None,
) -> BookFill:
    """Khớp một lệnh market giả định qua ``levels`` của phía đối ứng.

    Đưa đúng một trong ``quantity`` (base) hoặc ``notional`` (quote). Với LONG
    truyền ask, với SHORT truyền bid.
    """
    direction = _direction(side)
    normalized_side = "LONG" if direction > 0 else "SHORT"
    requested_quantity = _positive(quantity) if quantity is not None else None
    requested_notional = _positive(notional) if notional is not None else None
    if (quantity is None) == (notional is None):
        raise ValueError("Cần đúng một trong quantity hoặc notional")
    mid = _positive(mid_price)
    book = normalize_levels(levels, normalized_side)

    def _result(status: str, reason: str, **values: Any) -> BookFill:
        base = dict(
            status=status, reason=reason, side=normalized_side,
            requested_quantity=requested_quantity, requested_notional=requested_notional,
            filled_quantity=0.0, filled_notional=0.0, average_price=None,
            touch_price=book[0][0] if book else None, worst_price=None,
            mid_price=mid, limit_price=None, levels_used=0, fill_ratio=0.0,
            slippage_bps_vs_touch=None, slippage_bps_vs_mid=None,
        )
        base.update(values)
        return BookFill(**base)

    if requested_quantity is None and requested_notional is None:
        return _result(REJECT, "invalid_size")
    if not book:
        return _result(REJECT, "empty_book")

    touch = book[0][0]
    limit_price: Optional[float] = None
    if max_slippage_bps is not None:
        try:
            slip = float(max_slippage_bps)
        except (TypeError, ValueError):
            slip = float("nan")
        if not math.isfinite(slip) or slip < 0:
            raise ValueError("max_slippage_bps phải là số >= 0")
        limit_price = touch * (1.0 + direction * slip / 10_000.0)

    filled_quantity = 0.0
    filled_notional = 0.0
    worst_price: Optional[float] = None
    levels_used = 0
    for price, available in book:
        if limit_price is not None and direction * (price - limit_price) > touch * _RELATIVE_TOLERANCE:
            break
        if requested_quantity is not None:
            remaining = requested_quantity - filled_quantity
            take = min(available, remaining)
        else:
            remaining_notional = requested_notional - filled_notional
            take = min(available, remaining_notional / price)
        if take <= 0:
            break
        filled_quantity += take
        filled_notional += take * price
        worst_price = price
        levels_used += 1
        if requested_quantity is not None:
            if filled_quantity >= requested_quantity * (1.0 - _RELATIVE_TOLERANCE):
                break
        elif filled_notional >= requested_notional * (1.0 - _RELATIVE_TOLERANCE):
            break

    if filled_quantity <= 0:
        return _result(REJECT, "no_level_within_limit", limit_price=limit_price)

    average = filled_notional / filled_quantity
    ratio = (
        filled_quantity / requested_quantity
        if requested_quantity is not None
        else filled_notional / requested_notional
    )
    ratio = min(1.0, ratio)
    complete = ratio >= 1.0 - 1e-7
    if complete:
        status, reason = FULL, "filled"
    elif limit_price is not None and levels_used < len(book):
        status, reason = PARTIAL, "slippage_limit"
    else:
        status, reason = PARTIAL, "book_exhausted"
    return _result(
        status, reason,
        filled_quantity=filled_quantity,
        filled_notional=filled_notional,
        average_price=average,
        worst_price=worst_price,
        limit_price=limit_price,
        levels_used=levels_used,
        fill_ratio=ratio,
        slippage_bps_vs_touch=_bps(direction, average, touch),
        slippage_bps_vs_mid=_bps(direction, average, mid),
    )


def walk_order_book(
    order_book: Any,
    side: str,
    **kwargs: Any,
) -> BookFill:
    """Tiện ích cho dict kiểu ccxt ``{"bids": [[p, q]], "asks": [[p, q]]}``."""
    book = order_book if isinstance(order_book, dict) else {}
    bids = book.get("bids") or []
    asks = book.get("asks") or []
    direction = _direction(side)
    if "mid_price" not in kwargs:
        kwargs["mid_price"] = mid_from_book(bids, asks)
    return walk_book(asks if direction > 0 else bids, side, **kwargs)
