"""P0.5 · Điều kiện để một tín hiệu được cấp vốn paper.

Tín hiệu thiếu rule contract (bước lượng) hoặc thiếu độ sâu phía khớp vẫn được
tracker theo dõi như dữ liệu nghiên cứu, nhưng tài khoản paper không cấp vốn.
Vị thế được ghi với ``allocation_status = RESEARCH_ONLY_MISSING_INPUTS`` và lý
do, để mọi bảng tách được kết quả tracker và kết quả tài khoản.

Hàm thuần, không ghi DB. Rollback bằng
``PAPER_ACCOUNT_REQUIRE_RULES_AND_DEPTH=false``.

capital-eligibility-v2 (R5): tín hiệu scalp có ghi nến 1m/5m chỉ được cấp vốn
khi nến 1m bắt buộc đã đóng lúc quyết định và là nến 1m đóng mới nhất tại mốc
dữ liệu mà scanner lấy khung 1m (cách mốc không quá 60 giây cộng grace). Nến 5m hợp lệ không thay được nến 1m. Tín hiệu vẫn được theo dõi để
nghiên cứu. Rollback riêng: ``PAPER_ACCOUNT_REQUIRE_CLOSED_1M=false``.
"""

from __future__ import annotations

import json
import math
from typing import Any, Dict, List, Optional

ELIGIBILITY_VERSION = "capital-eligibility-v2"
RESEARCH_ONLY_STATUS = "RESEARCH_ONLY_MISSING_INPUTS"


def _positive(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _field(trade: Any, key: str) -> Any:
    try:
        return trade[key]
    except (KeyError, IndexError, TypeError):
        return None


def _rules(trade: Any) -> Dict[str, Any]:
    raw = _field(trade, "exchange_rules_json")
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def capital_eligibility(config: Any, trade: Any) -> Dict[str, Any]:
    """Trả ``eligible`` và danh sách lý do thiếu dữ liệu.

    * ``missing_exchange_rules``: không có ``quantity_step`` dương, nên không
      làm tròn được lượng theo sàn.
    * ``missing_fill_side_depth``: không có độ sâu phía khớp (ask cho LONG,
      bid cho SHORT), nên không giới hạn được phần tham gia sổ lệnh.
    """
    side = str(_field(trade, "side") or "").upper()
    rules = _rules(trade)
    depth_key = "ask_depth_notional_at_signal" if side == "LONG" else "bid_depth_notional_at_signal"
    depth = _positive(_field(trade, depth_key))
    reasons: List[str] = []
    if _positive(rules.get("quantity_step")) is None:
        reasons.append("missing_exchange_rules")
    if depth is None:
        reasons.append("missing_fill_side_depth")
    enforced = bool(getattr(config, "require_rules_and_depth_for_capital", True))
    blocking = bool(reasons) and enforced
    age = clock_reason = None
    if str(_field(trade, "strategy_type") or "").upper() == "SCALP":
        from learning.signal_clock import capital_clock

        age, clock_reason = capital_clock(_field(trade, "fine_1m_close_ms"),
                                          _field(trade, "fine_5m_close_ms"),
                                          _field(trade, "signal_decided_at_ms"),
                                          _field(trade, "fine_data_cutoff_ms"))
    clock_enforced = bool(getattr(config, "require_closed_1m_for_capital", True))
    if clock_reason:
        reasons.append(clock_reason)
        blocking = blocking or clock_enforced
    return {
        "version": ELIGIBILITY_VERSION,
        "status": "ELIGIBLE" if not reasons else RESEARCH_ONLY_STATUS,
        "eligible": not blocking,
        "enforced": enforced,
        "clock_enforced": clock_enforced,
        "fine_1m_age_ms": age,
        "reasons": reasons,
        "reason": ",".join(reasons) if reasons else "ok",
        "depth_field": depth_key,
        "fill_side_depth_notional_usdt": depth,
        "rules_source": rules.get("source"),
    }
