"""
predictor_model.py
===================
BỘ NÃO CHẤM ĐIỂM ĐA YẾU TỐ (Multi-Factor Scoring Engine).

Công thức tổng hợp:

    Total_Score = w_trend * Trend_Score
                + w_vol   * Volume_Score
                + w_deriv * Derivatives_Score
                + w_sent  * Sentiment_Score

Trong đó Trend_Score/Volume_Score đến từ ta_engine.py, Sentiment_Score
đến từ sentiment_analyzer.py, còn Derivatives_Score được tính ngay trong
module này từ funding rate / OI change / long-short ratio.

Ngoài phần rule-based (luôn chạy được, không cần training), module còn
cung cấp `MLTrendPredictor` — một wrapper LightGBM TÙY CHỌN: nếu đã có
model đã train (models/lgbm_trend_predictor.txt) thì xác suất dự đoán
của model sẽ được TRỘN 20/80 với Total_Score rule-based (ensemble mềm);
nếu chưa có model, hệ thống tự động rơi về thuần rule-based mà không lỗi
-> luôn chạy được "out of the box", ML là lớp nâng cao thêm vào sau.

Cuối cùng, verdict KHÔNG chỉ dựa vào Total_Score vượt ngưỡng — nó còn đòi
hỏi ĐỦ SỐ PHƯƠNG PHÁP KỸ THUẬT ĐỘC LẬP đồng thuận (xem config.CONSENSUS
và ta_engine's confluence_ratio). Một coin có Total_Score cao nhưng các
chỉ báo lại "cãi nhau" (confluence thấp) sẽ chỉ được xếp WEAK_BULLISH/
WEAK_BEARISH thay vì STRONG — đây chính là cơ chế "tính toán chính xác
dựa trên nhiều phương pháp khác nhau" mà đề bài yêu cầu. STRONG tạo setup
hạng A; QUALIFIED tạo setup sớm hạng B và vẫn phải qua volume/taker/order
book/R:R ở vòng cuối. WEAK/NEUTRAL không đi kèm TradePlan.

TradePlan (Entry/SL/TP1/TP2) được tính bằng `build_smart_trade_plan()`:
ưu tiên đặt SL/TP theo VÙNG THANH KHOẢN (HVN — High Volume Node, xem
volume_profile.py) tìm được trên khung 1h/4h, vì "giá có xu hướng chạy
theo thanh khoản" — SL đặt ngay ngoài vùng hỗ trợ/kháng cự khối lượng cao
gần nhất (nơi phá vỡ thật sự có ý nghĩa), TP nhắm tới vùng thanh khoản lớn
tiếp theo (nơi giá có xu hướng bị "hút" tới). ATR-based sizing vẫn được
giữ làm SÀN AN TOÀN và PHƯƠNG ÁN DỰ PHÒNG khi không tìm được vùng thanh
khoản phù hợp (quá gần gây SL noise, hoặc quá xa làm R:R quá tệ).
"""
import json
import os
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import numpy as np

from config import CONSENSUS, FUNDING, LIQUIDITY, RISK, VOLUME_FLOW, WEIGHTS
from learning.feature_schema import MODEL_FEATURE_ORDER
from liquidity_engine import (
    OrderBookLiquidity,
    best_target_cluster,
    strongest_cluster_near,
)
from market_data import MarketCapInfo
from price_projection import PriceProjection
from ta_engine import TAResult, TimeframeSignal
from utils.logger import get_logger
from volume_profile import nearest_level, next_level_beyond

log = get_logger("predictor_model")

try:
    import lightgbm as lgb

    _LGB_AVAILABLE = True
except ImportError:
    _LGB_AVAILABLE = False


# =============================================================================
# DATACLASSES
# =============================================================================
@dataclass
class DerivativesSignal:
    """Dữ liệu phái sinh thô của một symbol, lấy từ data_collector.SymbolMarketData."""

    funding_rate: Optional[float] = None
    funding_rate_previous: Optional[float] = None
    funding_rate_mean: Optional[float] = None
    funding_interval_hours: Optional[float] = None
    next_funding_time_ms: Optional[int] = None
    funding_cap_rate: Optional[float] = None
    funding_floor_rate: Optional[float] = None
    mark_price: Optional[float] = None
    index_price: Optional[float] = None
    mark_index_basis_pct: Optional[float] = None
    open_interest_change_pct: Optional[float] = None
    long_short_ratio: Optional[float] = None


@dataclass
class TradePlan:
    side: str  # "LONG" | "SHORT"
    entry: float
    stop_loss: float
    take_profit_1: float
    take_profit_2: float
    risk_reward_1: float
    risk_reward_2: float
    atr: float
    # Mỗi mức được đặt theo phương pháp nào — "volume_profile" (dựa trên
    # vùng thanh khoản HVN thật sự tìm được) hay "atr" (fallback khi không
    # tìm được vùng thanh khoản phù hợp). Giúp người dùng biết mức độ "có
    # cơ sở cấu trúc thị trường" của từng mức, không chỉ là công thức cố định.
    sl_basis: str = "atr"
    tp1_basis: str = "atr"
    tp2_basis: str = "atr"
    # Entry luôn là midpoint của VÙNG CHỜ RETEST, không phải lệnh market
    # tại giá đang chạy. current_price được giữ riêng để tính khoảng chờ.
    current_price: float = 0.0
    entry_low: float = 0.0
    entry_high: float = 0.0
    entry_basis: str = "retest"
    entry_reason: str = ""
    entry_status: str = "WAIT_RETEST"  # "READY" | "WAIT_RETEST"
    entry_score: float = 0.0
    liquidity_target: Optional[float] = None
    liquidity_target_notional: Optional[float] = None
    liquidity_target_basis: Optional[str] = None
    order_book_imbalance: Optional[float] = None
    liquidity_support: Optional[float] = None
    liquidity_support_notional: Optional[float] = None
    liquidity_persistence_confirmed: bool = False
    liquidity_persistence_observations: int = 0
    liquidity_price_adjustment_applied: bool = False
    # Kinh tế sau funding. cost_pct > 0 nghĩa phía của plan phải trả;
    # cost_pct < 0 nghĩa dự kiến được nhận. Đây là ước tính theo horizon,
    # không phải khoản phí chắc chắn vì rate có thể đổi trước settlement.
    funding_expected_holding_hours: float = 0.0
    funding_payments: float = 0.0
    funding_cost_pct: float = 0.0
    funding_adjusted_rr1: Optional[float] = None
    funding_adjusted_rr2: Optional[float] = None
    funding_entry_adjustment: float = 0.0
    funding_applied: bool = False


@dataclass
class ScoreResult:
    symbol: str
    trend_score: float
    volume_score: float
    derivatives_score: float
    sentiment_score: float
    total_score: float
    ml_probability: Optional[float]
    verdict: str  # STRONG/QUALIFIED/WEAK theo hướng BULLISH hoặc BEARISH
    trade_plan: Optional[TradePlan]
    factor_breakdown: Dict[str, float] = field(default_factory=dict)

    # --- Đồng thuận đa phương pháp & tín hiệu bổ sung ---
    confluence_ratio: float = 0.5          # đồng thuận family cho gate/grade, xem ta_engine
    short_term_score: float = 50.0         # xu hướng ngắn hạn (15m+1h)
    medium_term_score: float = 50.0        # xu hướng trung hạn (4h+1D)
    wave_signal: Optional[str] = None      # "BREAKOUT_BULLISH" | "BREAKOUT_BEARISH" | None
    price_projection: Optional[PriceProjection] = None  # dự đoán giá có thể chạy tới đâu (khung 1h)
    catalyst_tags: List[str] = field(default_factory=list)  # sự kiện tin tức phát hiện được

    # --- Cấu trúc thị trường: vốn hóa, FDV, thanh khoản phái sinh ---
    long_short_ratio: Optional[float] = None    # tỷ lệ long/short thực tế trên Binance Futures
    funding_rate: Optional[float] = None
    funding_rate_previous: Optional[float] = None
    funding_rate_mean: Optional[float] = None
    funding_interval_hours: Optional[float] = None
    next_funding_time_ms: Optional[int] = None
    funding_cap_rate: Optional[float] = None
    funding_floor_rate: Optional[float] = None
    mark_price: Optional[float] = None
    index_price: Optional[float] = None
    mark_index_basis_pct: Optional[float] = None
    funding_payer: str = "UNKNOWN"
    funding_regime: str = "NO_DATA"
    funding_is_extreme: bool = False
    funding_score_adjustment: float = 0.0
    open_interest_change_pct: Optional[float] = None
    market_cap: Optional[float] = None
    dilution_ratio: Optional[float] = None      # market_cap / FDV — thấp = rủi ro pha loãng cao
    turnover_ratio: Optional[float] = None      # volume_24h / market_cap — cao bất thường = nghi pump
    market_risk_flags: List[str] = field(default_factory=list)  # "dilution_risk" | "pump_risk"

    # --- Dòng tiền, sổ lệnh và chất lượng setup cuối cùng ---
    volume_direction: str = "NEUTRAL"
    volume_alignment_ratio: float = 0.0
    relative_volume: float = 1.0
    volume_delta_ratio: float = 0.0
    buy_pressure_pct: float = 50.0
    taker_buy_pressure_pct: Optional[float] = None
    taker_buy_sell_ratio: Optional[float] = None
    price_change_pct_24h: Optional[float] = None
    quote_volume_24h: Optional[float] = None
    liquidity: Optional[OrderBookLiquidity] = None
    setup_score: float = 0.0
    setup_grade: str = ""  # "A" (xác nhận mạnh) | "B" (setup sớm) | ""
    actionable: bool = False
    # Vector point-in-time đúng như model nhìn thấy; recorder lưu lại để
    # gắn nhãn sau này, không tái tính bằng dữ liệu tương lai.
    ml_features: Dict[str, float] = field(default_factory=dict)
    # Economic model alpha.6 là SHADOW: các trường này chỉ dùng để ghi/audit
    # và hiển thị. Chúng không được tham gia verdict, actionable hay ranking.
    economic_fill_probability: Optional[float] = None
    economic_profit_probability: Optional[float] = None
    economic_expected_net_r: Optional[float] = None
    economic_model_run_id: Optional[str] = None
    economic_target_version: Optional[str] = None
    economic_prediction_mode: Optional[str] = None
    economic_prediction_time_ms: Optional[int] = None
    economic_model_trained_at_ms: Optional[int] = None
    economic_feature_schema_hash: Optional[str] = None
    economic_payoff: Optional[Dict[str, Any]] = None
    feedback_eligible: bool = False
    setup_rejection_reasons: List[str] = field(default_factory=list)


def _clip(x: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, x))


def build_ml_features(ta_result: TAResult) -> Dict[str, float]:
    """Tạo vector feature causal, scale được giữa coin giá lớn và nhỏ."""
    tf1h = ta_result.per_tf.get("1h")
    close = tf1h.close if tf1h and tf1h.close else 0.0
    return {
        "trend_score": float(ta_result.trend_score),
        "volume_score": float(ta_result.volume_score),
        "rsi_1h": float(tf1h.rsi if tf1h else 50.0),
        "macd_hist_pct_1h": float(tf1h.macd_hist / close * 100.0 if close else 0.0),
        "bb_bandwidth_1h": float(tf1h.bb_bandwidth if tf1h else 0.0),
        "bb_bandwidth_pctile_1h": float(tf1h.bb_bandwidth_pctile if tf1h else 50.0),
        "atr_pct_1h": float(tf1h.atr / close * 100.0 if tf1h and close else 0.0),
        "adx_1h": float(tf1h.adx if tf1h else 0.0),
        "relative_volume": float(ta_result.relative_volume),
        "volume_delta_ratio": float(ta_result.volume_delta_ratio),
        "buy_pressure_pct": float(ta_result.buy_pressure_pct),
        # Model/DB cũ đã học tỷ lệ vote thô. Giữ feature này để việc đổi gate
        # theo family không âm thầm đổi P(up), Total_Score hoặc hướng lệnh.
        "confluence_ratio": float(
            ta_result.legacy_confluence_ratio
            if ta_result.legacy_confluence_ratio is not None
            else ta_result.confluence_ratio
        ),
        "short_medium_spread": float(ta_result.short_term_score - ta_result.medium_term_score),
    }


# =============================================================================
# DERIVATIVES SCORE
# =============================================================================
def score_derivatives(deriv: DerivativesSignal, market_info: Optional[MarketCapInfo] = None) -> float:
    """
    Chuyển funding rate + % thay đổi Open Interest + long/short ratio
    thành một điểm [0, 100], có thêm PHẠT ĐIỂM nếu dữ liệu vốn hóa
    (market_info) cho thấy rủi ro cấu trúc thị trường:

    Diễn giải (mang tính CONTRARIAN/CROWDING cho funding & long-short —
    đây là cách đọc phổ biến trong giới trader phái sinh):
      - Funding rate RẤT DƯƠNG -> long đang trả phí cho short -> phe long
        bị "quá đông" (crowded) -> áp lực giảm nhẹ mang tính đảo chiều.
        Funding rate RẤT ÂM -> ngược lại, hơi thiên về bullish.
      - Open Interest không có hướng tự thân. OI tăng chỉ khuếch đại bằng
        chứng crowding từ funding; không còn mặc định cộng điểm LONG.
      - Basis Mark/Index cùng dấu funding xác nhận premium/discount của
        perpetual và thêm một hiệu ứng hội tụ nhỏ (contrarian, có clip).
      - Long/Short Ratio > 1 nhiều -> đám đông đang long nhiều -> hơi
        thiên bearish (contrarian); < 1 nhiều -> hơi thiên bullish.

    RỦI RO CẤU TRÚC THỊ TRƯỜNG (từ market_data.py, xem docstring module đó):
      - dilution_risk (Market Cap/FDV thấp): phạt -10 điểm — phần lớn cung
        chưa lưu hành, rủi ro bị pha loãng khi mở khoá trong tương lai.
      - pump_risk (Volume/Market Cap bất thường cao): phạt -8 điểm — dấu
        hiệu giá có thể đang bị "đẩy lên cao" bất thường, dễ đảo chiều mạnh.

    Nếu THIẾU dữ liệu (sàn không hỗ trợ / coin không có trên CoinGecko),
    trả về 50 (trung lập) để không làm sai lệch Total_Score của coin đó.
    """
    score = 50.0
    votes = 0

    if deriv.funding_rate is not None:
        votes += 1
        # Rate live nặng hơn lịch sử, nhưng trung bình gần đây giúp tránh
        # phản ứng thái quá với một spike thoáng qua ngay trước settlement.
        effective_rate = float(deriv.funding_rate)
        if deriv.funding_rate_mean is not None:
            effective_rate = 0.70 * effective_rate + 0.30 * float(deriv.funding_rate_mean)
        fr_pct = effective_rate * 100.0
        fr_clipped = max(-0.5, min(0.5, fr_pct))  # clip vùng +-0.5% (funding cực đoan)
        oi_multiplier = 1.0
        if deriv.open_interest_change_pct is not None:
            # OI không có hướng tự thân. Nó chỉ làm bằng chứng crowding mạnh
            # hơn khi vị thế mới đang tăng, thay vì cộng điểm LONG vô điều kiện.
            oi_multiplier += max(
                -0.25, min(0.25, float(deriv.open_interest_change_pct) / 40.0)
            )
        score += (-fr_clipped / 0.5) * 20.0 * oi_multiplier

    if deriv.open_interest_change_pct is not None:
        votes += 1

    if deriv.mark_index_basis_pct is not None:
        votes += 1
        basis_clipped = max(-0.5, min(0.5, float(deriv.mark_index_basis_pct)))
        # Perpetual premium dương/âm xác nhận phía đang chịu áp lực hội tụ.
        score += (-basis_clipped / 0.5) * 5.0

    if deriv.long_short_ratio is not None and deriv.long_short_ratio > 0:
        votes += 1
        log_ratio = float(np.log(deriv.long_short_ratio))
        log_ratio = max(-1.5, min(1.5, log_ratio))
        score += (-log_ratio / 1.5) * 15.0  # tối đa +-15 điểm, đảo dấu (contrarian)

    if votes == 0 and (market_info is None or not market_info.risk_flags):
        return 50.0

    if market_info:
        if "dilution_risk" in market_info.risk_flags:
            score -= 10.0
        if "pump_risk" in market_info.risk_flags:
            score -= 8.0

    return _clip(score)


# =============================================================================
# TRADE PLAN (ENTRY / SL / TP1 / TP2 THEO ATR)
# =============================================================================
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


@dataclass
class _RetestCandidate:
    price: float
    basis: str
    weight: float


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


def _select_retest_zone(
    side: str, current_price: float, atr: float, tf_signals: Dict[str, TimeframeSignal]
) -> Optional[tuple]:
    candidates = _retest_candidates(side, current_price, atr, tf_signals)
    if not candidates:
        return None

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


def enrich_trade_plan_with_liquidity(
    plan: TradePlan, liquidity: Optional[OrderBookLiquidity]
) -> TradePlan:
    """Gắn visible-depth wall; chỉ wall bền mới được dịch entry/TP.

    Một snapshot đơn lẻ vẫn có ích như feature xác nhận phụ nhưng không còn
    quyền sửa mức giá, vì resting order có thể bị hủy hoặc spoof ngay sau đó.
    """
    if liquidity is None or plan.atr <= 0:
        return plan
    plan.order_book_imbalance = liquidity.imbalance
    support_clusters = liquidity.bid_clusters if plan.side == "LONG" else liquidity.ask_clusters
    support_wall = strongest_cluster_near(support_clusters, plan.entry, max_distance=0.75 * plan.atr)
    persistence = dict(getattr(liquidity, "persistence", {}) or {})
    support_side = "bid" if plan.side == "LONG" else "ask"
    target_side = "ask" if plan.side == "LONG" else "bid"
    support_state = dict(persistence.get(support_side) or {})
    target_state = dict(persistence.get(target_side) or {})
    support_confirmed = bool(support_state.get("confirmed"))
    target_confirmed = bool(target_state.get("confirmed"))
    allow_adjustment = bool(LIQUIDITY.persistent_wall_price_adjustment_enabled)
    plan.liquidity_persistence_confirmed = support_confirmed or target_confirmed
    plan.liquidity_persistence_observations = max(
        int(support_state.get("matching_observations") or 0),
        int(target_state.get("matching_observations") or 0),
    )
    if support_wall:
        plan.liquidity_support = support_wall.price
        plan.liquidity_support_notional = support_wall.notional
        if support_confirmed and allow_adjustment:
            # Vùng lịch sử vẫn là neo chính; wall đã bền chỉ được kéo 25%.
            blended = 0.75 * plan.entry + 0.25 * support_wall.price
            shift = blended - plan.entry
            plan.entry = blended
            plan.entry_low += shift
            plan.entry_high += shift
            plan.entry_basis += " + persistent visible-depth wall"
            plan.entry_reason += (
                f"; wall {support_wall.side} bền qua "
                f"{support_state.get('matching_observations', 0)} snapshot"
            )
            plan.entry_score = _clip(
                plan.entry_score + min(15.0, support_wall.share_of_side * 100.0)
            )
            plan.liquidity_price_adjustment_applied = True
        else:
            plan.entry_reason += (
                f"; wall {support_wall.side} visible mới quan sát, chưa dùng để dịch entry"
            )
            plan.entry_score = _clip(
                plan.entry_score + min(3.0, support_wall.share_of_side * 20.0)
            )

    risk = abs(plan.entry - plan.stop_loss)
    target = best_target_cluster(liquidity, plan.side, plan.entry, min_distance=max(0.5 * plan.atr, risk))
    if target:
        plan.liquidity_target = target.price
        plan.liquidity_target_notional = target.notional
        plan.liquidity_target_basis = f"visible_depth_{target.side.lower()}_wall"
        target_rr = abs(target.price - plan.entry) / risk if risk > 0 else 0.0
        # Chỉ dùng wall làm TP1 nếu R:R hợp lệ và vẫn giữ đúng thứ tự TP2.
        if target_confirmed and allow_adjustment and target_rr >= _VP_TP1_MIN_RR:
            if plan.side == "LONG" and plan.entry < target.price < plan.take_profit_2:
                plan.take_profit_1, plan.tp1_basis = target.price, "persistent_visible_depth"
                plan.liquidity_price_adjustment_applied = True
            elif plan.side == "SHORT" and plan.entry > target.price > plan.take_profit_2:
                plan.take_profit_1, plan.tp1_basis = target.price, "persistent_visible_depth"
                plan.liquidity_price_adjustment_applied = True

    risk = abs(plan.entry - plan.stop_loss)
    if risk > 0:
        plan.risk_reward_1 = abs(plan.take_profit_1 - plan.entry) / risk
        plan.risk_reward_2 = abs(plan.take_profit_2 - plan.entry) / risk
    return plan


def _funding_payment_count(
    *,
    now_ms: int,
    horizon_hours: float,
    next_funding_time_ms: Optional[int],
    interval_hours: float,
) -> float:
    """Số lần settlement nằm trong horizon nếu biết countdown.

    Khi sàn không trả nextFundingTime, dùng số kỳ kỳ vọng theo tỷ lệ thời
    gian thay vì mặc định sai rằng mọi lệnh đều chắc chắn qua một kỳ.
    """
    interval_ms = max(1.0, interval_hours) * 3_600_000.0
    horizon_end = now_ms + max(0.0, horizon_hours) * 3_600_000.0
    if next_funding_time_ms is None:
        return max(0.0, horizon_hours) / max(1.0, interval_hours)
    next_ms = float(next_funding_time_ms)
    # Snapshot có thể cũ vài giây ngay sau settlement; tiến tới kỳ kế tiếp.
    while next_ms < now_ms - 15_000:
        next_ms += interval_ms
    if next_ms > horizon_end:
        return 0.0
    return float(1 + int((horizon_end - next_ms) // interval_ms))


def _funding_long_rate_sum(score: ScoreResult, payments: float) -> float:
    """Tổng funding decimal phía LONG phải trả (âm = LONG được nhận)."""
    if score.funding_rate is None or payments <= 0:
        return 0.0
    current = float(score.funding_rate)
    historical = (
        float(score.funding_rate_mean)
        if score.funding_rate_mean is not None
        else current
    )
    whole = int(payments)
    fractional = max(0.0, payments - whole)
    if whole <= 0:
        return current * fractional
    # Kỳ gần nhất dùng rate live; các kỳ xa hơn dùng trung bình gần đây để
    # không giả định một mức cực đoan sẽ giữ nguyên vô hạn.
    return current + historical * max(0, whole - 1) + historical * fractional


def _classify_funding_regime(score: ScoreResult) -> str:
    rate = score.funding_rate
    if rate is None:
        return "NO_DATA"
    rate_pct = float(rate) * 100.0
    score.funding_payer = "LONG" if rate_pct > 0 else ("SHORT" if rate_pct < 0 else "NONE")
    dynamic_extreme = FUNDING.extreme_rate_pct
    cap = score.funding_cap_rate if rate_pct >= 0 else score.funding_floor_rate
    if cap not in (None, 0):
        dynamic_extreme = min(dynamic_extreme, abs(float(cap) * 100.0) * 0.8)
    score.funding_is_extreme = abs(rate_pct) >= max(0.01, dynamic_extreme)
    if not score.funding_is_extreme:
        return "NORMAL"

    crowded = "LONG" if rate_pct > 0 else "SHORT"
    basis = score.mark_index_basis_pct
    basis_confirms = (
        basis is not None
        and abs(float(basis)) >= FUNDING.basis_extreme_pct
        and ((rate_pct > 0 and basis > 0) or (rate_pct < 0 and basis < 0))
    )
    oi_confirms = (
        score.open_interest_change_pct is not None
        and score.open_interest_change_pct > 0
    )
    squeeze_side = "SHORT" if crowded == "LONG" else "LONG"
    plan_side = score.trade_plan.side if score.trade_plan else ""
    volume_confirms_squeeze = (
        (squeeze_side == "LONG" and score.volume_direction == "BULLISH")
        or (squeeze_side == "SHORT" and score.volume_direction == "BEARISH")
    )
    suffix = "_SQUEEZE_CONFIRMED" if plan_side == squeeze_side and volume_confirms_squeeze else ""
    if basis_confirms or oi_confirms:
        suffix = suffix or "_CONFIRMED"
    return f"{crowded}_CROWDED{suffix}"


def apply_funding_to_trade_plan(
    score: ScoreResult, *, now_ms: Optional[int] = None
) -> ScoreResult:
    """Điều chỉnh entry/R:R bằng funding nhưng không cho funding tự tạo hướng.

    Entry chỉ được dịch về phía có lợi *bên trong vùng retest đã xác nhận*.
    Phe nhận funding không được phép đuổi giá. Setup vẫn phải qua volume,
    trend, taker flow và thanh khoản như trước.
    """
    plan = score.trade_plan
    score.funding_regime = _classify_funding_regime(score)
    if plan is None:
        return score
    if plan.funding_applied:
        return score
    plan.funding_applied = True
    plan.funding_expected_holding_hours = FUNDING.expected_holding_hours
    plan.funding_adjusted_rr1 = plan.risk_reward_1
    plan.funding_adjusted_rr2 = plan.risk_reward_2
    if score.funding_rate is None:
        return score

    interval = float(score.funding_interval_hours or FUNDING.default_interval_hours)
    current_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    payments = _funding_payment_count(
        now_ms=current_ms,
        horizon_hours=FUNDING.expected_holding_hours,
        next_funding_time_ms=score.next_funding_time_ms,
        interval_hours=interval,
    )
    plan.funding_payments = payments
    long_rate_sum = _funding_long_rate_sum(score, payments)
    side_multiplier = 1.0 if plan.side == "LONG" else -1.0
    plan.funding_cost_pct = side_multiplier * long_rate_sum * 100.0

    # Nếu phía này phải trả funding, đòi một giá limit tốt hơn nhưng tuyệt
    # đối không kéo midpoint ra ngoài vùng retest có cấu trúc.
    adverse_cost_pct = max(0.0, plan.funding_cost_pct)
    if adverse_cost_pct > 0 and plan.entry > 0 and plan.atr > 0:
        desired = plan.entry * adverse_cost_pct / 100.0
        atr_cap = FUNDING.max_entry_adjustment_atr * plan.atr
        if plan.side == "LONG":
            adjustment = min(desired, atr_cap, max(0.0, plan.entry - plan.entry_low))
            plan.entry -= adjustment
            plan.funding_entry_adjustment = -adjustment
        else:
            adjustment = min(desired, atr_cap, max(0.0, plan.entry_high - plan.entry))
            plan.entry += adjustment
            plan.funding_entry_adjustment = adjustment
        if adjustment > 0:
            plan.entry_basis += " + funding-adjusted"
            plan.entry_reason += "; limit dịch về mép có lợi để bù funding dự kiến"

    risk = abs(plan.entry - plan.stop_loss)
    if plan.entry <= 0 or risk <= 0:
        return score
    reward1 = abs(plan.take_profit_1 - plan.entry)
    reward2 = abs(plan.take_profit_2 - plan.entry)
    plan.risk_reward_1 = reward1 / risk
    plan.risk_reward_2 = reward2 / risk
    risk_pct = risk / plan.entry * 100.0
    reward1_pct = reward1 / plan.entry * 100.0
    reward2_pct = reward2 / plan.entry * 100.0
    # Với phí phải trả, phí vừa giảm reward vừa tăng loss. Khoản được nhận
    # chỉ cộng vào reward; không giảm denominator để tránh đánh giá quá lạc quan.
    risk_after_cost = risk_pct + max(0.0, plan.funding_cost_pct)
    plan.funding_adjusted_rr1 = (
        (reward1_pct - plan.funding_cost_pct) / risk_after_cost
        if risk_after_cost > 0
        else None
    )
    plan.funding_adjusted_rr2 = (
        (reward2_pct - plan.funding_cost_pct) / risk_after_cost
        if risk_after_cost > 0
        else None
    )

    cost_in_r = plan.funding_cost_pct / risk_pct if risk_pct > 0 else 0.0
    adjustment = max(
        -FUNDING.setup_score_adjustment_cap,
        min(FUNDING.setup_score_adjustment_cap, -8.0 * cost_in_r),
    )
    # Chỉ cộng thêm crowding/squeeze khi volume đã đi đúng phía; funding
    # một mình không bao giờ đảo hướng một setup.
    squeeze_confirmed = score.funding_regime.endswith("SQUEEZE_CONFIRMED")
    if squeeze_confirmed and plan.funding_cost_pct < 0:
        adjustment = min(FUNDING.setup_score_adjustment_cap, adjustment + 1.5)
    score.funding_score_adjustment = adjustment
    return score


def finalize_setup_score(
    score: ScoreResult,
    liquidity: Optional[OrderBookLiquidity],
    taker_flow: Optional[object] = None,
) -> ScoreResult:
    """Chấm setup cuối: volume chiếm 50%; order book chỉ là lớp xác nhận phụ."""
    if score.trade_plan is None:
        return score
    score.liquidity = liquidity
    score.trade_plan = enrich_trade_plan_with_liquidity(score.trade_plan, liquidity)
    score = apply_funding_to_trade_plan(score)
    side = score.trade_plan.side
    proxy_volume_strength = score.volume_score if side == "LONG" else 100.0 - score.volume_score
    strict_taker_flow_ok = True
    qualified_taker_flow_ok = True
    if taker_flow is not None:
        score.taker_buy_pressure_pct = float(getattr(taker_flow, "buy_pressure_pct"))
        score.taker_buy_sell_ratio = float(getattr(taker_flow, "buy_sell_ratio"))
        taker_strength = (
            score.taker_buy_pressure_pct
            if side == "LONG"
            else 100.0 - score.taker_buy_pressure_pct
        )
        # Dòng taker thật là lớp volume chính xác hơn, nhưng proxy OHLCV vẫn
        # giữ 65% để tránh một cửa sổ 15m đơn lẻ đảo toàn bộ luận điểm.
        volume_strength = 0.65 * proxy_volume_strength + 0.35 * taker_strength
        strict_taker_flow_ok = (
            score.taker_buy_pressure_pct >= 48.0
            if side == "LONG"
            else score.taker_buy_pressure_pct <= 52.0
        )
        qualified_taker_flow_ok = (
            score.taker_buy_pressure_pct >= 45.0
            if side == "LONG"
            else score.taker_buy_pressure_pct <= 55.0
        )
    else:
        volume_strength = proxy_volume_strength
    trend_strength = score.trend_score if side == "LONG" else 100.0 - score.trend_score
    book_strength = 50.0
    if liquidity:
        book_strength = liquidity.directional_score if side == "LONG" else 100.0 - liquidity.directional_score

    score.setup_score = _clip(
        0.50 * volume_strength
        + 0.20 * trend_strength
        + 0.15 * score.trade_plan.entry_score
        + 0.10 * (score.confluence_ratio * 100.0)
        + 0.05 * book_strength
        + score.funding_score_adjustment
    )
    adjusted_rr1 = (
        score.trade_plan.funding_adjusted_rr1
        if score.trade_plan.funding_adjusted_rr1 is not None
        else score.trade_plan.risk_reward_1
    )
    qualified_volume_direction_ok = (
        score.volume_direction == "BULLISH" if side == "LONG" else score.volume_direction == "BEARISH"
    )
    strict_volume_score_ok = (
        score.volume_score >= VOLUME_FLOW.bullish_score_threshold
        if side == "LONG"
        else score.volume_score <= VOLUME_FLOW.bearish_score_threshold
    )
    strict_setup = bool(
        score.verdict in {"STRONG_BULLISH", "STRONG_BEARISH"}
        and score.setup_score >= LIQUIDITY.min_setup_score
        and qualified_volume_direction_ok
        and strict_volume_score_ok
        and score.volume_alignment_ratio >= VOLUME_FLOW.min_timeframe_alignment
        and score.relative_volume >= VOLUME_FLOW.min_relative_volume
        and strict_taker_flow_ok
        and adjusted_rr1 >= 1.0
    )
    qualified_setup = bool(
        score.verdict
        in {
            "STRONG_BULLISH",
            "QUALIFIED_BULLISH",
            "STRONG_BEARISH",
            "QUALIFIED_BEARISH",
        }
        and score.setup_score >= LIQUIDITY.min_qualified_setup_score
        and qualified_volume_direction_ok
        and score.volume_alignment_ratio >= VOLUME_FLOW.qualified_min_timeframe_alignment
        and score.relative_volume >= VOLUME_FLOW.qualified_min_relative_volume
        and qualified_taker_flow_ok
        and adjusted_rr1 >= LIQUIDITY.min_qualified_risk_reward
    )
    score.setup_grade = "A" if strict_setup else ("B" if qualified_setup else "")
    score.actionable = bool(score.setup_grade)
    # Audit the existing qualified gate without changing its decision.
    score.setup_rejection_reasons = [] if score.actionable else [
        name for name, passed in (
            ("verdict", score.verdict in {"STRONG_BULLISH", "QUALIFIED_BULLISH", "STRONG_BEARISH", "QUALIFIED_BEARISH"}),
            ("setup_score", score.setup_score >= LIQUIDITY.min_qualified_setup_score),
            ("volume_direction", qualified_volume_direction_ok),
            ("timeframe_alignment", score.volume_alignment_ratio >= VOLUME_FLOW.qualified_min_timeframe_alignment),
            ("relative_volume", score.relative_volume >= VOLUME_FLOW.qualified_min_relative_volume),
            ("taker_flow", qualified_taker_flow_ok),
            ("funding_adjusted_rr", adjusted_rr1 >= LIQUIDITY.min_qualified_risk_reward),
        ) if not passed
    ]
    return score


# =============================================================================
# ML PREDICTOR (TÙY CHỌN — LIGHTGBM)
# =============================================================================
class MLTrendPredictor:
    """
    Wrapper LightGBM tùy chọn để nâng cấp scoring rule-based thành có học máy.

    Cách dùng ML thực tế:
      1. Thu thập dữ liệu lịch sử: với mỗi (symbol, thời điểm t), tính các
         feature giống FEATURE_ORDER bên dưới, gán nhãn y=1 nếu giá đóng
         cửa sau N nến tăng > ngưỡng (vd +2%), y=0 nếu không.
      2. Gọi MLTrendPredictor.train(X, y) để huấn luyện & lưu model.
      3. Ở lần chạy live tiếp theo, MLTrendPredictor.load() (tự động khi
         khởi tạo nếu file model tồn tại) sẽ dùng model đó để predict_proba().

    Nếu KHÔNG có lightgbm cài đặt, hoặc chưa có file model đã train,
    is_ready = False -> MultiFactorScorer tự động bỏ qua phần ML và chỉ
    dùng Total_Score rule-based (hệ thống vẫn chạy đầy đủ chức năng).
    """

    LEGACY_FEATURE_ORDER = [
        "trend_score",
        "volume_score",
        "derivatives_score",
        "sentiment_score",
        "rsi_1h",
        "macd_hist_1h",
        "bb_bandwidth_pctile_1h",
        "atr_pct_1h",
    ]
    FEATURE_ORDER = list(MODEL_FEATURE_ORDER)

    def __init__(
        self,
        model_path: str = "models/lgbm_trend_predictor.txt",
        expected_strategy_version: Optional[str] = None,
    ):
        self.model_path = model_path
        self.expected_strategy_version = expected_strategy_version
        self.model = None
        self.feature_order = list(self.FEATURE_ORDER)
        self.calibration_coef = 1.0
        self.calibration_intercept = 0.0
        self.reload()

    def reload(self) -> bool:
        """Nạp lại active model sau khi learning pipeline thăng hạng candidate."""
        self.model = None
        self.feature_order = list(self.FEATURE_ORDER)
        self.calibration_coef = 1.0
        self.calibration_intercept = 0.0
        if not _LGB_AVAILABLE:
            log.debug("Thư viện lightgbm chưa cài đặt -> chỉ dùng rule-based scoring")
            return False
        if not self.model_path or not os.path.exists(self.model_path):
            return False
        try:
            model = lgb.Booster(model_file=self.model_path)
            meta_path = f"{self.model_path}.meta.json"
            if os.path.exists(meta_path):
                with open(meta_path, "r", encoding="utf-8") as handle:
                    metadata = json.load(handle)
                model_strategy = metadata.get("strategy_version")
                model_role = metadata.get("model_role")
                if model_role not in (None, "direction_probability"):
                    raise ValueError(
                        f"model_role={model_role!r} không phải model dự đoán hướng"
                    )
                if (
                    self.expected_strategy_version
                    and model_strategy
                    and model_strategy != self.expected_strategy_version
                ):
                    raise ValueError(
                        f"strategy_version model={model_strategy!r} không khớp "
                        f"scanner={self.expected_strategy_version!r}"
                    )
                self.feature_order = list(metadata.get("feature_order") or self.FEATURE_ORDER)
                calibration = metadata.get("calibration") or {}
                self.calibration_coef = float(calibration.get("coef", 1.0))
                self.calibration_intercept = float(calibration.get("intercept", 0.0))
            elif model.num_feature() == len(self.LEGACY_FEATURE_ORDER):
                self.feature_order = list(self.LEGACY_FEATURE_ORDER)

            if model.num_feature() != len(self.feature_order):
                raise ValueError(
                    f"model có {model.num_feature()} features nhưng metadata khai báo "
                    f"{len(self.feature_order)}"
                )
            self.model = model
            log.info(f"Đã tải model LightGBM từ {self.model_path}")
            return True
        except Exception as e:
            log.warning(f"Không thể tải model LightGBM: {e}")
            self.model = None
            return False

    @property
    def is_ready(self) -> bool:
        return self.model is not None

    def predict_proba(self, features: Dict[str, float]) -> Optional[float]:
        """Trả về P(bullish) trong [0, 1], hoặc None nếu model chưa sẵn sàng."""
        if not self.is_ready:
            return None
        try:
            x = np.array([[features.get(f, 0.0) for f in self.feature_order]])
            proba = self.model.predict(x)
            raw = min(1.0 - 1e-7, max(1e-7, float(proba[0])))
            logit = np.log(raw / (1.0 - raw))
            calibrated = 1.0 / (
                1.0 + np.exp(-(self.calibration_coef * logit + self.calibration_intercept))
            )
            return float(calibrated)
        except Exception as e:
            log.warning(f"Suy luận ML thất bại: {e}")
            return None

    @staticmethod
    def train(
        X: np.ndarray,
        y: np.ndarray,
        save_path: str = "models/lgbm_trend_predictor.txt",
        params: Optional[Dict] = None,
    ):
        """
        Huấn luyện offline. X phải có các cột ĐÚNG THỨ TỰ FEATURE_ORDER.
        y là nhãn nhị phân (1 = giá tăng sau N nến, 0 = ngược lại).
        Đây là tiện ích chạy TÁCH BIỆT khỏi scanner live — dùng dữ liệu
        lịch sử tự thu thập & tự gán nhãn của bạn.
        """
        if not _LGB_AVAILABLE:
            raise ImportError("Chưa cài lightgbm: pip install lightgbm")

        default_params = {
            "objective": "binary",
            "metric": "auc",
            "learning_rate": 0.05,
            "num_leaves": 31,
            "min_data_in_leaf": 20,
            "verbose": -1,
        }
        params = params or default_params
        train_set = lgb.Dataset(X, label=y)
        booster = lgb.train(params, train_set, num_boost_round=200)

        os.makedirs(os.path.dirname(save_path) or ".", exist_ok=True)
        booster.save_model(save_path)
        with open(f"{save_path}.meta.json", "w", encoding="utf-8") as handle:
            json.dump({"feature_order": MODEL_FEATURE_ORDER}, handle, indent=2)
        log.info(f"Đã huấn luyện & lưu model tại {save_path}")
        return booster


# =============================================================================
# MULTI-FACTOR SCORER (ORCHESTRATOR)
# =============================================================================
class MultiFactorScorer:
    """Tính Total_Score, verdict, và TradePlan cho một symbol."""

    def __init__(self, ml_predictor: Optional[MLTrendPredictor] = None):
        self.ml = ml_predictor or MLTrendPredictor()

    def score_symbol(
        self,
        symbol: str,
        ta_result: TAResult,
        deriv: DerivativesSignal,
        sentiment_score_0_100: float,
        catalyst_tags: Optional[List[str]] = None,
        market_info: Optional[MarketCapInfo] = None,
        price_change_pct_24h: Optional[float] = None,
        quote_volume_24h: Optional[float] = None,
        current_price: Optional[float] = None,
    ) -> ScoreResult:
        derivatives_score = score_derivatives(deriv, market_info)

        # ---- Total_Score rule-based (LUÔN tính được, không phụ thuộc ML) ----
        total_score = (
            WEIGHTS.w_trend * ta_result.trend_score
            + WEIGHTS.w_vol * ta_result.volume_score
            + WEIGHTS.w_deriv * derivatives_score
            + WEIGHTS.w_sent * sentiment_score_0_100
        )
        total_score = _clip(total_score)

        # Vector luôn được tạo và lưu point-in-time, kể cả khi chưa có model.
        # Nhờ đó bot tích lũy dataset cho lần training sau thay vì rơi vào
        # nghịch lý "chưa có model thì không có dữ liệu để train model".
        features = build_ml_features(ta_result)

        # ML chỉ là lớp phụ 20%; không được lấn át rule-based volume-first.
        ml_proba: Optional[float] = None
        if self.ml.is_ready:
            # Giữ khả năng đọc model 8-feature cũ mà không bơm số 0 sai
            # phân phối. Model adaptive mới chỉ dùng vector causal ở trên.
            inference_features = dict(features)
            tf1h = ta_result.per_tf.get("1h")
            inference_features.update({
                "derivatives_score": derivatives_score,
                "sentiment_score": sentiment_score_0_100,
                "macd_hist_1h": float(tf1h.macd_hist if tf1h else 0.0),
            })
            ml_proba = self.ml.predict_proba(inference_features)
            if ml_proba is not None:
                ml_score_0_100 = ml_proba * 100.0
                total_score = _clip(0.8 * total_score + 0.2 * ml_score_0_100)

        # ---- Verdict theo NGƯỠNG ĐIỂM + ĐỒNG THUẬN ĐA PHƯƠNG PHÁP ----
        # Total_Score cao/thấp là điều kiện cần. Gate bổ sung kiểm tra tỷ lệ
        # đồng thuận giữa các family (trend, momentum, ADX/DI, breakout).
        # Gate STRONG tạo hạng A; gate QUALIFIED thấp hơn
        # một nấc tạo ứng viên hạng B, nhưng vẫn bắt buộc volume cùng phe và
        # còn phải qua taker/order-book/R:R trước khi được thông báo.
        verdict = "NEUTRAL"
        trade_plan: Optional[TradePlan] = None
        # Indicator/ML luôn dùng nến đã đóng để tránh repaint, nhưng vùng
        # entry phải đo từ ticker hiện tại để scanner 60s phản ứng với giá
        # live thay vì chậm một cây 15m.
        try:
            live_price = float(current_price) if current_price is not None else 0.0
        except (TypeError, ValueError):
            live_price = 0.0
        entry = live_price if np.isfinite(live_price) and live_price > 0 else ta_result.last_close
        atr = ta_result.atr_primary
        strong_confluence = ta_result.confluence_ratio >= CONSENSUS.min_confluence_ratio
        qualified_confluence = (
            ta_result.confluence_ratio >= CONSENSUS.qualified_min_confluence_ratio
        )
        strong_long_volume_ok = (
            ta_result.volume_direction == "BULLISH"
            and ta_result.volume_score >= VOLUME_FLOW.bullish_score_threshold
            and ta_result.volume_alignment_ratio >= VOLUME_FLOW.min_timeframe_alignment
            and ta_result.relative_volume >= VOLUME_FLOW.min_relative_volume
        )
        strong_short_volume_ok = (
            ta_result.volume_direction == "BEARISH"
            and ta_result.volume_score <= VOLUME_FLOW.bearish_score_threshold
            and ta_result.volume_alignment_ratio >= VOLUME_FLOW.min_timeframe_alignment
            and ta_result.relative_volume >= VOLUME_FLOW.min_relative_volume
        )
        qualified_long_volume_ok = (
            ta_result.volume_direction == "BULLISH"
            and ta_result.volume_score >= VOLUME_FLOW.qualified_bullish_score_threshold
            and ta_result.volume_alignment_ratio >= VOLUME_FLOW.qualified_min_timeframe_alignment
            and ta_result.relative_volume >= VOLUME_FLOW.qualified_min_relative_volume
        )
        qualified_short_volume_ok = (
            ta_result.volume_direction == "BEARISH"
            and ta_result.volume_score <= VOLUME_FLOW.qualified_bearish_score_threshold
            and ta_result.volume_alignment_ratio >= VOLUME_FLOW.qualified_min_timeframe_alignment
            and ta_result.relative_volume >= VOLUME_FLOW.qualified_min_relative_volume
        )
        strong_long_trend_ok = ta_result.trend_score >= 55.0
        strong_short_trend_ok = ta_result.trend_score <= 45.0
        qualified_long_trend_ok = ta_result.trend_score >= RISK.qualified_bullish_trend
        qualified_short_trend_ok = ta_result.trend_score <= RISK.qualified_bearish_trend
        can_build_plan = entry > 0 and atr > 0

        if total_score >= RISK.qualified_bullish_threshold:
            if (
                total_score >= RISK.strong_bullish_threshold
                and strong_confluence
                and strong_long_volume_ok
                and strong_long_trend_ok
                and can_build_plan
            ):
                trade_plan = build_smart_trade_plan("LONG", entry, atr, ta_result.per_tf)
                verdict = "STRONG_BULLISH" if trade_plan else "WEAK_BULLISH"
            elif (
                qualified_confluence
                and qualified_long_volume_ok
                and qualified_long_trend_ok
                and can_build_plan
            ):
                trade_plan = build_smart_trade_plan("LONG", entry, atr, ta_result.per_tf)
                verdict = "QUALIFIED_BULLISH" if trade_plan else "WEAK_BULLISH"
            else:
                verdict = "WEAK_BULLISH"
        elif total_score <= RISK.qualified_bearish_threshold:
            if (
                total_score <= RISK.strong_bearish_threshold
                and strong_confluence
                and strong_short_volume_ok
                and strong_short_trend_ok
                and can_build_plan
            ):
                trade_plan = build_smart_trade_plan("SHORT", entry, atr, ta_result.per_tf)
                verdict = "STRONG_BEARISH" if trade_plan else "WEAK_BEARISH"
            elif (
                qualified_confluence
                and qualified_short_volume_ok
                and qualified_short_trend_ok
                and can_build_plan
            ):
                trade_plan = build_smart_trade_plan("SHORT", entry, atr, ta_result.per_tf)
                verdict = "QUALIFIED_BEARISH" if trade_plan else "WEAK_BEARISH"
            else:
                verdict = "WEAK_BEARISH"

        return ScoreResult(
            symbol=symbol,
            trend_score=ta_result.trend_score,
            volume_score=ta_result.volume_score,
            derivatives_score=derivatives_score,
            sentiment_score=sentiment_score_0_100,
            total_score=total_score,
            ml_probability=ml_proba,
            verdict=verdict,
            trade_plan=trade_plan,
            confluence_ratio=ta_result.confluence_ratio,
            short_term_score=ta_result.short_term_score,
            medium_term_score=ta_result.medium_term_score,
            wave_signal=ta_result.wave_signal,
            price_projection=(ta_result.per_tf.get("1h").price_projection if ta_result.per_tf.get("1h") else None),
            catalyst_tags=catalyst_tags or [],
            long_short_ratio=deriv.long_short_ratio,
            funding_rate=deriv.funding_rate,
            funding_rate_previous=deriv.funding_rate_previous,
            funding_rate_mean=deriv.funding_rate_mean,
            funding_interval_hours=deriv.funding_interval_hours,
            next_funding_time_ms=deriv.next_funding_time_ms,
            funding_cap_rate=deriv.funding_cap_rate,
            funding_floor_rate=deriv.funding_floor_rate,
            mark_price=deriv.mark_price,
            index_price=deriv.index_price,
            mark_index_basis_pct=deriv.mark_index_basis_pct,
            open_interest_change_pct=deriv.open_interest_change_pct,
            market_cap=market_info.market_cap if market_info else None,
            dilution_ratio=market_info.dilution_ratio if market_info else None,
            turnover_ratio=market_info.turnover_ratio if market_info else None,
            market_risk_flags=market_info.risk_flags if market_info else [],
            volume_direction=ta_result.volume_direction,
            volume_alignment_ratio=ta_result.volume_alignment_ratio,
            relative_volume=ta_result.relative_volume,
            volume_delta_ratio=ta_result.volume_delta_ratio,
            buy_pressure_pct=ta_result.buy_pressure_pct,
            price_change_pct_24h=price_change_pct_24h,
            quote_volume_24h=quote_volume_24h,
            ml_features=features,
            factor_breakdown={
                "trend": ta_result.trend_score,
                "volume": ta_result.volume_score,
                "derivatives": derivatives_score,
                "sentiment": sentiment_score_0_100,
            },
        )
