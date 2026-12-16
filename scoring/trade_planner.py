from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple
import numpy as np
from config import RISK, LIQUIDITY
from market.technical import TimeframeSignal
from market.volume_profile import nearest_level, next_level_beyond
from utils.logger import get_logger
from scoring.models import TradePlan

log = get_logger('trade_planner')

def _clip(val: float) -> float:
    return max(0.0, min(100.0, val))

@dataclass
class _RetestCandidate:
    price: float
    basis: str
    weight: float

def build_trade_plan(side: str, entry: float, atr: float) -> TradePlan:
    """
    Sizing theo ATR — chuẩn phổ biến trong quản trị rủi ro định lượng:

        R (risk/unit) = ATR * atr_sl_multiplier
        LONG:  SL = Entry - R          TP1 = Entry + R*rr1   TP2 = Entry + R*rr2
        SHORT: SL = Entry + R          TP1 = Entry - R*rr1   TP2 = Entry - R*rr2

    Dùng ATR (biến động thực tế của coin) thay vì % cố định giúp SL/TP
    "co giãn" theo từng coin — coin biến động mạnh sẽ có SL rộng hơn coin
    ít biến động, tránh bị "quét" (stop hunt) bởi nhiễu thị trường bình thường.
    """
    risk_amount = atr * RISK.atr_sl_multiplier
    if side == "LONG":
        sl = entry - risk_amount
        tp1 = entry + risk_amount * RISK.tp1_rr
        tp2 = entry + risk_amount * RISK.tp2_rr
    else:  # SHORT
        sl = entry + risk_amount
        tp1 = entry - risk_amount * RISK.tp1_rr
        tp2 = entry - risk_amount * RISK.tp2_rr

    return TradePlan(
        side=side,
        entry=entry,
        stop_loss=sl,
        take_profit_1=tp1,
        take_profit_2=tp2,
        risk_reward_1=RISK.tp1_rr,
        risk_reward_2=RISK.tp2_rr,
        atr=atr,
        sl_basis="atr",
        tp1_basis="atr",
        tp2_basis="atr",
        current_price=entry,
        entry_low=entry,
        entry_high=entry,
        entry_basis="immediate",
        entry_status="READY",
    )


# =============================================================================
# TRADE PLAN THÔNG MINH — ƯU TIÊN VÙNG THANH KHOẢN (VOLUME PROFILE)
# =============================================================================
# Giới hạn an toàn khi chấp nhận một mức SL/TP theo volume profile thay vì
# ATR thuần: SL không được NÔNG hơn 0.5*ATR (quá gần -> dễ bị nhiễu quét)
# và không được RỘNG hơn 3*ATR (quá xa -> risk quá lớn so với tài khoản).
_VP_SL_MIN_ATR_MULT = 0.5
_VP_SL_MAX_ATR_MULT = 3.0
# TP theo volume profile phải đạt tối thiểu R:R này, nếu không thì vùng
# thanh khoản tìm được "quá gần" để đáng dùng làm mục tiêu chốt lời.
_VP_TP1_MIN_RR = 1.0
_VP_TP2_MIN_RR = 2.0


def _merged_hvn_levels(tf_signals: Dict[str, TimeframeSignal]) -> List[float]:
    """
    Gộp các mức HVN từ khung 1h (đủ chi tiết) và 4h (bức tranh lớn hơn, bền
    hơn) thành một danh sách duy nhất để tìm vùng thanh khoản gần nhất.
    Không dùng 15m (quá nhiễu, nhiều HVN giả) hay 1D (quá thưa dữ liệu với
    hầu hết coin altcoin mới list).
    """
    levels: List[float] = []
    for tf in ("1h", "4h"):
        sig = tf_signals.get(tf)
        if sig and sig.volume_profile:
            levels.extend(sig.volume_profile.hvn_levels)
    return levels


def _retest_candidates(
    side: str, current_price: float, atr: float, tf_signals: Dict[str, TimeframeSignal]
) -> List[_RetestCandidate]:
    """Tạo ứng viên entry từ cấu trúc đã giao dịch, breakout và giá trị động."""
    candidates: List[_RetestCandidate] = []
    for tf in ("1h", "4h"):
        sig = tf_signals.get(tf)
        if not sig:
            continue
        tf_scale = 1.0 if tf == "1h" else 0.9
        vp = sig.volume_profile
        if vp:
            candidates.append(_RetestCandidate(vp.poc_price, f"POC {tf}", 28.0 * tf_scale))
            candidates.append(_RetestCandidate(vp.value_area_low, f"VAL {tf}", 18.0 * tf_scale))
            candidates.append(_RetestCandidate(vp.value_area_high, f"VAH {tf}", 18.0 * tf_scale))
            for rank, level in enumerate(vp.hvn_levels[:6]):
                candidates.append(_RetestCandidate(level, f"HVN {tf}", (23.0 - rank * 1.5) * tf_scale))

        candidates.extend(
            [
                _RetestCandidate(sig.ema20, f"EMA20 {tf}", 14.0 * tf_scale),
                _RetestCandidate(sig.ema50, f"EMA50 {tf}", 11.0 * tf_scale),
                _RetestCandidate(sig.vwap, f"VWAP {tf}", 16.0 * tf_scale),
                _RetestCandidate(sig.ichimoku_kijun, f"Kijun {tf}", 13.0 * tf_scale),
            ]
        )
        breakout_matches = (
            side == "LONG" and sig.donchian_breakout == 1
        ) or (side == "SHORT" and sig.donchian_breakout == -1)
        if breakout_matches and sig.breakout_level > 0:
            candidates.append(_RetestCandidate(sig.breakout_level, f"Breakout retest {tf}", 30.0 * tf_scale))

    max_distance = LIQUIDITY.max_entry_distance_atr * atr
    if side == "LONG":
        return [c for c in candidates if 0 < c.price <= current_price + 0.05 * atr and current_price - c.price <= max_distance]
    return [c for c in candidates if c.price >= current_price - 0.05 * atr and c.price - current_price <= max_distance]


def ranked_retests(side, current_price, atr, tf_signals):
    """Expose the original candidate ranking for offline WAVE research."""
    candidates = _retest_candidates(side, current_price, atr, tf_signals)
    if not candidates:
        return []

    cluster_radius = atr * 0.28
    ranked = []
    for seed in candidates:
        cluster = [c for c in candidates if abs(c.price - seed.price) <= cluster_radius]
        unique: Dict[str, _RetestCandidate] = {}
        for item in cluster:
            old = unique.get(item.basis)
            if old is None or item.weight > old.weight:
                unique[item.basis] = item
        selected = list(unique.values())
        total_weight = sum(c.weight for c in selected)
        center = sum(c.price * c.weight for c in selected) / total_weight
        distance_atr = abs(current_price - center) / atr
        structure_score = min(64.0, max(c.weight for c in selected) + 8.0 * (len(selected) - 1))
        # Điểm tối ưu quanh 0.8 ATR: đủ là một nhịp hồi, nhưng chưa quá sâu.
        depth_score = max(4.0, 28.0 - abs(distance_atr - 0.8) * 12.0)
        score = _clip(structure_score + depth_score)
        ranked.append((score, center, sorted(unique), distance_atr))

    return ranked


def _select_retest_zone(
    side: str, current_price: float, atr: float, tf_signals: Dict[str, TimeframeSignal]
) -> Optional[tuple]:
    ranked = ranked_retests(side, current_price, atr, tf_signals)
    if not ranked:
        return None
    score, center, bases, distance_atr = max(ranked, key=lambda x: x[0])
    half_width = LIQUIDITY.entry_zone_half_width_atr * atr
    entry_low, entry_high = center - half_width, center + half_width
    if side == "LONG":
        entry_high = min(entry_high, current_price + 0.03 * atr)
    else:
        entry_low = max(entry_low, current_price - 0.03 * atr)
    if entry_low <= 0 or entry_low >= entry_high:
        return None
    center = (entry_low + entry_high) / 2.0
    status = "READY" if entry_low <= current_price <= entry_high else "WAIT_RETEST"
    return center, entry_low, entry_high, bases, score, status, distance_atr


def build_smart_trade_plan(
    side: str, current_price: float, atr: float, tf_signals: Dict[str, TimeframeSignal]
) -> Optional[TradePlan]:
    """Chỉ tạo plan khi tìm được vùng hồi/retest hợp lệ; tuyệt đối không đuổi giá market."""
    if current_price <= 0 or atr <= 0:
        return None
    zone = _select_retest_zone(side, current_price, atr, tf_signals)
    if zone is None:
        return None

    entry, entry_low, entry_high, bases, entry_score, status, _ = zone
    hvn_levels = _merged_hvn_levels(tf_signals)
    buffer = atr * 0.12
    risk_amount = atr * RISK.atr_sl_multiplier

    if side == "LONG":
        sl = entry - risk_amount
        sl_basis = "atr"
        support = nearest_level(hvn_levels, entry_low, direction="below")
        if support is not None:
            candidate = support - buffer
            dist = entry - candidate
            if _VP_SL_MIN_ATR_MULT * atr <= dist <= _VP_SL_MAX_ATR_MULT * atr:
                sl, sl_basis = candidate, "volume_profile"
        risk = entry - sl
        tp1, tp2 = entry + risk * RISK.tp1_rr, entry + risk * RISK.tp2_rr
        tp1_basis = tp2_basis = "atr"
        level1 = nearest_level(hvn_levels, entry, direction="above")
        if level1 is not None and (level1 - entry) / risk >= _VP_TP1_MIN_RR:
            tp1, tp1_basis = level1, "volume_profile"
        level2 = next_level_beyond(hvn_levels, entry, beyond=tp1, direction="above")
        if level2 is not None and (level2 - entry) / risk >= _VP_TP2_MIN_RR:
            tp2, tp2_basis = level2, "volume_profile"
        if not (sl < entry_low <= entry <= entry_high < tp1 < tp2):
            sl = entry - risk_amount
            risk = entry - sl
            tp1, tp2 = entry + risk * RISK.tp1_rr, entry + risk * RISK.tp2_rr
            sl_basis = tp1_basis = tp2_basis = "atr"
    else:
        sl = entry + risk_amount
        sl_basis = "atr"
        resistance = nearest_level(hvn_levels, entry_high, direction="above")
        if resistance is not None:
            candidate = resistance + buffer
            dist = candidate - entry
            if _VP_SL_MIN_ATR_MULT * atr <= dist <= _VP_SL_MAX_ATR_MULT * atr:
                sl, sl_basis = candidate, "volume_profile"
        risk = sl - entry
        tp1, tp2 = entry - risk * RISK.tp1_rr, entry - risk * RISK.tp2_rr
        tp1_basis = tp2_basis = "atr"
        level1 = nearest_level(hvn_levels, entry, direction="below")
        if level1 is not None and (entry - level1) / risk >= _VP_TP1_MIN_RR:
            tp1, tp1_basis = level1, "volume_profile"
        level2 = next_level_beyond(hvn_levels, entry, beyond=tp1, direction="below")
        if level2 is not None and (entry - level2) / risk >= _VP_TP2_MIN_RR:
            tp2, tp2_basis = level2, "volume_profile"
        if not (sl > entry_high >= entry >= entry_low > tp1 > tp2):
            sl = entry + risk_amount
            risk = sl - entry
            tp1, tp2 = entry - risk * RISK.tp1_rr, entry - risk * RISK.tp2_rr
            sl_basis = tp1_basis = tp2_basis = "atr"

    rr1 = abs(tp1 - entry) / risk if risk > 0 else 0.0
    rr2 = abs(tp2 - entry) / risk if risk > 0 else 0.0
    return TradePlan(
        side=side,
        entry=entry,
        stop_loss=sl,
        take_profit_1=tp1,
        take_profit_2=tp2,
        risk_reward_1=rr1,
        risk_reward_2=rr2,
        atr=atr,
        sl_basis=sl_basis,
        tp1_basis=tp1_basis,
        tp2_basis=tp2_basis,
        current_price=current_price,
        entry_low=entry_low,
        entry_high=entry_high,
        entry_basis=" + ".join(bases[:4]),
        entry_reason="Hợp lưu retest: " + ", ".join(bases[:4]),
        entry_status=status,
        entry_score=entry_score,
    )


