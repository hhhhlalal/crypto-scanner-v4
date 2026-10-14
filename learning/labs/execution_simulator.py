"""Mô phỏng kích thước khớp lệnh PAPER theo rule công khai của contract.

Module không đặt lệnh. Nó chỉ biến notional mong muốn thành quantity hợp lệ,
làm tròn xuống theo stepSize, áp min/maxQty, min/maxNotional và giới hạn phần
tham gia vào depth đã quan sát. Đây là lớp execution audit; lifecycle TP/SL
vẫn dùng nến đã đóng làm nguồn sự thật.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation, ROUND_DOWN
from typing import Any, Dict, Optional


def _positive(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _floor_step(value: float, step: Optional[float]) -> float:
    if step is None or step <= 0:
        return float(value)
    try:
        raw = Decimal(str(value))
        unit = Decimal(str(step))
        return float((raw / unit).to_integral_value(rounding=ROUND_DOWN) * unit)
    except (InvalidOperation, ValueError, ZeroDivisionError):
        return 0.0


@dataclass(frozen=True)
class ExecutionDecision:
    status: str
    reason: str
    requested_notional_usdt: float
    approved_notional_usdt: float
    requested_quantity: float
    filled_quantity: float
    base_quantity: float
    fill_fraction: float
    depth_cap_notional_usdt: Optional[float]
    rules: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def normalize_execution_rules(raw: Any) -> Dict[str, Any]:
    source = dict(raw or {}) if isinstance(raw, dict) else {}
    return {
        "price_tick": _positive(source.get("price_tick")),
        "quantity_step": _positive(source.get("quantity_step")),
        "min_quantity": _positive(source.get("min_quantity")),
        "max_quantity": _positive(source.get("max_quantity")),
        "min_notional": _positive(source.get("min_notional")),
        "max_notional": _positive(source.get("max_notional")),
        "contract_size": _positive(source.get("contract_size")) or 1.0,
        "source": str(source.get("source") or "missing_exchange_metadata"),
    }


def simulate_order_size(
    *,
    requested_notional_usdt: float,
    reference_price: float,
    rules: Any = None,
    visible_depth_notional_usdt: Any = None,
    max_depth_participation_pct: float = 1.0,
) -> ExecutionDecision:
    """Trả quyết định FILLED/PARTIAL/REJECTED theo rule point-in-time.

    ``max_depth_participation_pct`` là phần trăm (1 = 1%) của tổng depth phía
    đối ứng trong cửa sổ order book đã fetch, không phải xác suất được fill.
    """
    normalized = normalize_execution_rules(rules)
    price = _positive(reference_price)
    requested = _positive(requested_notional_usdt)
    if price is None or requested is None:
        return ExecutionDecision(
            "REJECTED", "invalid_price_or_notional", float(requested or 0.0),
            0.0, 0.0, 0.0, 0.0, 0.0, None, normalized
        )

    depth = _positive(visible_depth_notional_usdt)
    participation = max(0.0, min(100.0, float(max_depth_participation_pct))) / 100.0
    depth_cap = depth * participation if depth is not None and participation > 0 else None
    approved = requested
    if depth_cap is not None:
        approved = min(approved, depth_cap)
    if normalized["max_notional"] is not None:
        approved = min(approved, normalized["max_notional"])

    contract_size = float(normalized["contract_size"])
    requested_quantity = requested / (price * contract_size)
    approved_quantity = approved / (price * contract_size)
    if normalized["max_quantity"] is not None:
        approved_quantity = min(approved_quantity, normalized["max_quantity"])
    filled_quantity = _floor_step(approved_quantity, normalized["quantity_step"])
    approved_notional = filled_quantity * contract_size * price

    if filled_quantity <= 0:
        reason = "quantity_rounds_to_zero"
    elif (
        normalized["min_quantity"] is not None
        and filled_quantity + 1e-15 < normalized["min_quantity"]
    ):
        reason = "below_min_quantity"
    elif (
        normalized["min_notional"] is not None
        and approved_notional + 1e-12 < normalized["min_notional"]
    ):
        reason = "below_min_notional"
    else:
        reason = "ok"

    if reason != "ok":
        status = "REJECTED"
        filled_quantity = 0.0
        approved_notional = 0.0
    else:
        fill_fraction = approved_notional / requested
        status = "FILLED" if fill_fraction >= 0.999999 else "PARTIAL"
        reason = "depth_or_exchange_cap" if status == "PARTIAL" else "ok"

    fill_fraction = approved_notional / requested if requested > 0 else 0.0
    return ExecutionDecision(
        status=status,
        reason=reason,
        requested_notional_usdt=requested,
        approved_notional_usdt=approved_notional,
        requested_quantity=requested_quantity,
        filled_quantity=filled_quantity,
        base_quantity=filled_quantity * contract_size,
        fill_fraction=max(0.0, min(1.0, fill_fraction)),
        depth_cap_notional_usdt=depth_cap,
        rules=normalized,
    )


def effective_slippage_bps(base_slippage_bps: float, spread_bps: Any) -> float:
    """Chi phí mỗi phía bảo thủ: ít nhất base, hoặc nửa spread quan sát."""
    base = max(0.0, float(base_slippage_bps))
    try:
        spread = float(spread_bps)
    except (TypeError, ValueError):
        return base
    if not math.isfinite(spread) or spread < 0:
        return base
    return max(base, spread / 2.0)
