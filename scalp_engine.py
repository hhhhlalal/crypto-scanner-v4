"""
scalp_engine.py
================
Module SCALPING — phát hiện điểm vào lệnh ngắn hạn theo phong cách "Triple
Screen Trading System" của Alexander Elder (Trading for a Living), kết hợp
biến thể RSI-2 cực ngắn của Larry Connors (Short Term Trading Strategies
That Work) cho tín hiệu kích hoạt cuối cùng.

TRIẾT LÝ CỐT LÕI: "Luôn giao dịch THEO xu hướng lớn, chỉ dùng khung nhỏ để
CHỌN THỜI ĐIỂM vào lệnh khi giá tạm thời đi ngược xu hướng đó (pullback)".
Đây là cách hầu hết trader chuyên nghiệp tránh được sai lầm phổ biến nhất
của người mới: bắt dao rơi (mua khi đang giảm mạnh mà không có xu hướng
lớn ủng hộ) hay đuổi đỉnh (mua khi đã quá muộn).

  Màn hình 1 — TIDE (con nước, xu hướng lớn): khung 1h, lấy từ TAResult đã
  tính sẵn (không fetch thêm dữ liệu). Xác định hướng giao dịch CHỦ ĐẠO.

  Màn hình 2 — WAVE (con sóng, thời điểm): RSI(14) khung 15m/5m. Tìm lúc
  giá đang "chỉnh" ngược hướng con nước — quá bán trong xu hướng tăng
  (cơ hội mua rẻ), hoặc quá mua trong xu hướng giảm (cơ hội bán đắt).

  Màn hình 3 — RIPPLE (gợn sóng, kích hoạt): RSI-2 khung 1m. Xác nhận cuối
  cùng bằng chỉ báo cực nhạy, đúng chuẩn Connors cho tín hiệu đảo chiều
  cực đoan ngắn hạn.

SL/TP scalp SIẾT CHẶT hơn nhiều so với swing trade (dùng ATR khung 5m,
R:R khiêm tốn ~1.2) — đúng bản chất scalping: nhiều lệnh nhỏ, thắng nhanh,
không ôm lệnh dài.
"""
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from config import RISK, SCALP
from ta_engine import TAResult, _compute_raw_confluence
from utils.logger import get_logger
from volume_profile import compute_volume_profile, nearest_level

log = get_logger("scalp_engine")


# =============================================================================
# RSI THỦ CÔNG (Wilder's smoothing) — không phụ thuộc pandas_ta, nhất quán
# với cách ta_engine.py đã tự tính ADX/ROC để tránh vấn đề tương thích thư viện.
# =============================================================================
def _compute_rsi(close: pd.Series, period: int) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    rsi = 100 - (100 / (1 + rs))
    # Khi avg_loss = 0 (giá chỉ toàn tăng trong window) -> RSI = 100
    rsi = rsi.where(avg_loss != 0, 100.0)
    return rsi


@dataclass
class ScalpRSISnapshot:
    """Ảnh chụp RSI đa khung tại thời điểm quét — trả lời trực tiếp câu hỏi
    'khung nào đang quá mua/quá bán' mà người dùng yêu cầu."""

    rsi_1m: Optional[float] = None   # RSI-2 (Connors) — Màn hình 3 (Ripple)
    rsi_5m: Optional[float] = None   # RSI-14 — Màn hình 2 (Wave)
    rsi_15m: Optional[float] = None  # RSI-14 — Màn hình 2 (Wave)
    rsi_1h: Optional[float] = None   # RSI-14 — tham khảo thêm cho Màn hình 1

    def overbought_timeframes(self) -> List[str]:
        out = []
        if self.rsi_5m is not None and self.rsi_5m >= SCALP.overbought_threshold:
            out.append("5m")
        if self.rsi_15m is not None and self.rsi_15m >= SCALP.overbought_threshold:
            out.append("15m")
        if self.rsi_1h is not None and self.rsi_1h >= SCALP.overbought_threshold:
            out.append("1h")
        if self.rsi_1m is not None and self.rsi_1m >= SCALP.rsi2_extreme_high:
            out.append("1m")
        return out

    def oversold_timeframes(self) -> List[str]:
        out = []
        if self.rsi_5m is not None and self.rsi_5m <= SCALP.oversold_threshold:
            out.append("5m")
        if self.rsi_15m is not None and self.rsi_15m <= SCALP.oversold_threshold:
            out.append("15m")
        if self.rsi_1h is not None and self.rsi_1h <= SCALP.oversold_threshold:
            out.append("1h")
        if self.rsi_1m is not None and self.rsi_1m <= SCALP.rsi2_extreme_low:
            out.append("1m")
        return out


@dataclass
class ScalpTradePlan:
    side: str          # "LONG" | "SHORT"
    entry: float
    stop_loss: float
    take_profit: float
    risk_reward: float
    basis: str = "atr"  # "volume_profile" | "atr"


@dataclass
class ScalpSignal:
    symbol: str
    tide: str                     # "BULLISH" | "BEARISH"
    rsi: ScalpRSISnapshot
    wave_screens_confirmed: List[str] = field(default_factory=list)  # khung nào xác nhận pullback
    ripple_confirmed: bool = False  # Màn hình 3 (1m RSI-2) có xác nhận không
    trade_plan: Optional[ScalpTradePlan] = None
    note: str = ""


def compute_rsi_snapshot(ohlcv_by_tf: Dict[str, pd.DataFrame]) -> ScalpRSISnapshot:
    """Tính RSI cho từng khung có sẵn dữ liệu. Khung thiếu dữ liệu -> None,
    không làm lỗi toàn bộ snapshot (một khung thiếu vẫn dùng được các khung còn lại)."""
    snap = ScalpRSISnapshot()
    try:
        if "1m" in ohlcv_by_tf and len(ohlcv_by_tf["1m"]) >= SCALP.rsi_fast_period + 5:
            r = _compute_rsi(ohlcv_by_tf["1m"]["close"], SCALP.rsi_fast_period)
            snap.rsi_1m = float(r.iloc[-1]) if pd.notna(r.iloc[-1]) else None
    except Exception as e:
        log.debug(f"Lỗi tính RSI 1m: {e}")

    try:
        if "5m" in ohlcv_by_tf and len(ohlcv_by_tf["5m"]) >= SCALP.rsi_period + 5:
            r = _compute_rsi(ohlcv_by_tf["5m"]["close"], SCALP.rsi_period)
            snap.rsi_5m = float(r.iloc[-1]) if pd.notna(r.iloc[-1]) else None
    except Exception as e:
        log.debug(f"Lỗi tính RSI 5m: {e}")

    try:
        if "15m" in ohlcv_by_tf and len(ohlcv_by_tf["15m"]) >= SCALP.rsi_period + 5:
            r = _compute_rsi(ohlcv_by_tf["15m"]["close"], SCALP.rsi_period)
            snap.rsi_15m = float(r.iloc[-1]) if pd.notna(r.iloc[-1]) else None
    except Exception as e:
        log.debug(f"Lỗi tính RSI 15m: {e}")

    try:
        if "1h" in ohlcv_by_tf and len(ohlcv_by_tf["1h"]) >= SCALP.rsi_period + 5:
            r = _compute_rsi(ohlcv_by_tf["1h"]["close"], SCALP.rsi_period)
            snap.rsi_1h = float(r.iloc[-1]) if pd.notna(r.iloc[-1]) else None
    except Exception as e:
        log.debug(f"Lỗi tính RSI 1h: {e}")

    return snap


def determine_tide(ta_result: TAResult) -> Optional[str]:
    """
    Màn hình 1 (TIDE): đọc trực tiếp từ TAResult đã tính sẵn (khung 1h) —
    KHÔNG fetch/tính lại. Chỉ trả về hướng khi đủ RÕ RÀNG (vượt ngưỡng) VÀ
    đủ ĐÁNG TIN (confluence khung 1h không quá thấp) — con nước mơ hồ thì
    không có cơ sở để "hứng sóng" theo nó.
    """
    sig_1h = ta_result.per_tf.get(SCALP.tide_timeframe)
    if sig_1h is None:
        return None
    # Family confluence changes swing grading only in Phase 1.2. Preserve
    # the existing scalp entry gate, including callers with no raw-vote data.
    raw_votes = getattr(sig_1h, 'votes', None)
    tide_confluence = _compute_raw_confluence(raw_votes) if raw_votes else sig_1h.confluence_ratio
    if tide_confluence < SCALP.min_tide_confluence:
        return None
    if sig_1h.trend_sub_score >= SCALP.tide_bullish_threshold:
        return "BULLISH"
    if sig_1h.trend_sub_score <= SCALP.tide_bearish_threshold:
        return "BEARISH"
    return None


def _build_scalp_trade_plan(side: str, entry: float, df_5m: Optional[pd.DataFrame]) -> Optional[ScalpTradePlan]:
    """
    SL/TP siết chặt cho scalp — ưu tiên vùng thanh khoản micro trên khung
    5m (tái dùng volume_profile.py), fallback ATR(5m) siết chặt nếu không
    tìm được vùng phù hợp. Khác build_smart_trade_plan (swing) ở chỗ dùng
    ATR khung NHỎ (5m) và R:R khiêm tốn hơn nhiều (đúng bản chất scalp).
    """
    if df_5m is None or len(df_5m) < 20:
        return None

    high, low, close = df_5m["high"], df_5m["low"], df_5m["close"]
    tr = pd.concat([(high - low), (high - close.shift()).abs(), (low - close.shift()).abs()], axis=1).max(axis=1)
    atr_5m_series = tr.rolling(14).mean()
    atr_5m = float(atr_5m_series.iloc[-1]) if pd.notna(atr_5m_series.iloc[-1]) else None
    if not atr_5m or atr_5m <= 0:
        return None

    risk_amount = atr_5m * SCALP.atr_sl_multiplier
    if side == "LONG":
        sl_atr = entry - risk_amount
        tp_atr = entry + risk_amount * SCALP.tp_rr
    else:
        sl_atr = entry + risk_amount
        tp_atr = entry - risk_amount * SCALP.tp_rr

    sl, tp, basis = sl_atr, tp_atr, "atr"
    vp = compute_volume_profile(df_5m, num_bins=20)
    if vp is not None:
        buffer = atr_5m * 0.1
        if side == "LONG":
            support = nearest_level(vp.hvn_levels, entry, direction="below")
            if support is not None:
                candidate_sl = support - buffer
                dist = entry - candidate_sl
                if 0.4 * atr_5m <= dist <= 2.5 * atr_5m:
                    sl, basis = candidate_sl, "volume_profile"
        else:
            resistance = nearest_level(vp.hvn_levels, entry, direction="above")
            if resistance is not None:
                candidate_sl = resistance + buffer
                dist = candidate_sl - entry
                if 0.4 * atr_5m <= dist <= 2.5 * atr_5m:
                    sl, basis = candidate_sl, "volume_profile"

        # TP theo R:R cố định dựa trên risk THỰC TẾ đã chọn ở trên (dù VP hay ATR)
        risk_final = abs(entry - sl)
        tp = entry + risk_final * SCALP.tp_rr if side == "LONG" else entry - risk_final * SCALP.tp_rr

    # Safety net thứ tự
    if side == "LONG" and not (sl < entry < tp):
        sl, tp, basis = sl_atr, tp_atr, "atr"
    if side == "SHORT" and not (sl > entry > tp):
        sl, tp, basis = sl_atr, tp_atr, "atr"

    return ScalpTradePlan(side=side, entry=entry, stop_loss=sl, take_profit=tp, risk_reward=SCALP.tp_rr, basis=basis)


def evaluate_scalp_signal(
    symbol: str, ta_result: TAResult, ohlcv_by_tf: Dict[str, pd.DataFrame]
) -> Optional[ScalpSignal]:
    """
    Áp dụng đầy đủ 3 màn hình Triple Screen, trả về ScalpSignal nếu có cơ
    hội "hứng đợt chỉnh giá" hợp lệ, None nếu không đủ điều kiện ở bất kỳ
    màn hình nào.
    """
    # ---- Màn hình 1: TIDE ----
    tide = determine_tide(ta_result)
    if tide is None:
        return None

    rsi = compute_rsi_snapshot(ohlcv_by_tf)

    # ---- Màn hình 2: WAVE — tìm pullback NGƯỢC hướng tide trên 15m/5m ----
    if tide == "BULLISH":
        wave_screens = [tf for tf in ("5m", "15m") if tf in rsi.oversold_timeframes()]
    else:
        wave_screens = [tf for tf in ("5m", "15m") if tf in rsi.overbought_timeframes()]

    if len(wave_screens) < SCALP.min_wave_screens_agree:
        return None

    # ---- Màn hình 3: RIPPLE — RSI-2 khung 1m xác nhận cực đoan cùng hướng pullback ----
    ripple_confirmed = (
        "1m" in rsi.oversold_timeframes() if tide == "BULLISH" else "1m" in rsi.overbought_timeframes()
    )

    entry = ta_result.last_close
    df_5m = ohlcv_by_tf.get("5m")
    side = "LONG" if tide == "BULLISH" else "SHORT"
    trade_plan = _build_scalp_trade_plan(side, entry, df_5m) if entry > 0 else None

    note = (
        f"Con nước {tide.lower()} (1h), sóng chỉnh xác nhận trên {', '.join(wave_screens)}"
        + (", gợn sóng 1m (RSI-2) đã xác nhận" if ripple_confirmed else ", đang chờ xác nhận 1m")
    )

    return ScalpSignal(
        symbol=symbol,
        tide=tide,
        rsi=rsi,
        wave_screens_confirmed=wave_screens,
        ripple_confirmed=ripple_confirmed,
        trade_plan=trade_plan,
        note=note,
    )
