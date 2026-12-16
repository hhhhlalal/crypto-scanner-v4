"""Rủi ro thanh lý của vị thế USD-M perpetual ký quỹ isolated (PAPER).

Module thuần, không gọi sàn. Công thức theo mô tả công khai của Binance về
maintenance margin: ``MM = notional * rate - cumulative_amount``. Cách tách
logic thanh lý thành hàm thuần, có kiểm tra đầu vào, tham khảo
``agent/backtest/perpetual_risk.py`` của Vibe-Trading (MIT License,
Copyright (c) 2026 Vibe-Trading Contributors); mã ở đây viết lại cho dự án
này, không sao chép.

Bậc maintenance của từng symbol chỉ lấy được qua endpoint riêng của tài
khoản, nên scanner dùng một tỉ lệ mặc định thận trọng có thể cấu hình.
"""

from __future__ import annotations

import math
from typing import Optional


def _positive(value: object) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def isolated_liquidation_price(
    side: str,
    entry_price: float,
    quantity: float,
    margin_usdt: float,
    maintenance_rate: float,
    maintenance_amount: float = 0.0,
) -> Optional[float]:
    """Giá thanh lý ước tính của một vị thế isolated, bỏ qua phí thanh lý.

    LONG:  margin + q*(P - entry) = q*P*rate - amount
    SHORT: margin + q*(entry - P) = q*P*rate - amount
    Trả None nếu không có giá thanh lý dương (ví dụ LONG ký quỹ đủ 100%).
    """
    entry, qty, margin = _positive(entry_price), _positive(quantity), _positive(margin_usdt)
    if entry is None or qty is None or margin is None:
        return None
    rate = float(maintenance_rate)
    amount = float(maintenance_amount)
    if not (math.isfinite(rate) and math.isfinite(amount)) or not 0 <= rate < 1 or amount < 0:
        raise ValueError("maintenance rate/amount không hợp lệ")
    if str(side).upper() == "LONG":
        price = (qty * entry - margin - amount) / (qty * (1.0 - rate))
    elif str(side).upper() == "SHORT":
        price = (margin + qty * entry + amount) / (qty * (1.0 + rate))
    else:
        raise ValueError(f"side không hợp lệ: {side!r}")
    return price if price > 0 else None


def min_margin_fraction_for_stop(
    stop_distance_fraction: float,
    maintenance_rate: float,
    buffer_fraction: float = 0.0,
) -> float:
    """Tỉ lệ margin/notional tối thiểu để giá thanh lý nằm xa hơn stop.

    Tại stop, lỗ chưa thực hiện là ``d * notional`` và maintenance là
    ``rate * notional * (1 ± d)``. Dùng ``(1 + d)`` cho cả hai phía: đúng cho
    SHORT và thận trọng hơn một chút cho LONG.
    """
    values = (stop_distance_fraction, maintenance_rate, buffer_fraction)
    if not all(math.isfinite(float(v)) and float(v) >= 0 for v in values):
        raise ValueError("Khoảng cách stop, maintenance và đệm phải là số >= 0")
    distance = float(stop_distance_fraction)
    return distance + float(maintenance_rate) * (1.0 + distance) + float(buffer_fraction)


def stop_before_liquidation(
    side: str, stop_loss: float, liquidation_price: Optional[float]
) -> bool:
    """True nếu stop bị chạm trước khi tới giá thanh lý."""
    if liquidation_price is None:
        return True
    if str(side).upper() == "LONG":
        return float(stop_loss) > liquidation_price
    return float(stop_loss) < liquidation_price


def mark_liquidation_check(
    side: str,
    liquidation_price: Optional[float],
    mark_bars: list,
    *,
    start_ms: int,
    end_ms: int,
    interval_ms: int,
) -> dict:
    """Giá mark có chạm giá thanh lý từ nến vào lệnh tới nến thoát không.

    ``start_ms`` và ``end_ms`` là giờ mở của nến vào lệnh và nến thoát (tính
    cả hai). Thiếu một nến mark ở giữa thì không kết luận là an toàn.
    """
    base = {"liquidation_price": liquidation_price, "checked_bars": 0}
    if liquidation_price is None:
        return {**base, "status": "NO_LIQUIDATION_PRICE"}
    long_side = str(side).upper() == "LONG"
    interval = int(interval_ms)
    if interval <= 0 or int(end_ms) < int(start_ms):
        raise ValueError("Khoảng kiểm tra giá mark không hợp lệ")
    by_time = {int(bar["event_time_ms"]): bar for bar in mark_bars or []}
    worst = None
    checked = 0
    for open_ms in range(int(start_ms), int(end_ms) + 1, interval):
        bar = by_time.get(open_ms)
        if bar is None:
            return {**base, "status": "INCOMPLETE_MARK_DATA", "checked_bars": checked,
                    "missing_bar_ms": open_ms, "worst_mark_price": worst}
        extreme = float(bar["low"] if long_side else bar["high"])
        worst = extreme if worst is None else (min(worst, extreme) if long_side else max(worst, extreme))
        checked += 1
        touched = extreme <= liquidation_price if long_side else extreme >= liquidation_price
        if touched:
            return {**base, "status": "LIQUIDATED", "checked_bars": checked,
                    "liquidated_bar_ms": open_ms, "worst_mark_price": worst}
    return {**base, "status": "SAFE", "checked_bars": checked, "worst_mark_price": worst}
