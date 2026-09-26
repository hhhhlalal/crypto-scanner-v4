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
import math
from typing import Any, Dict, List, Optional, Tuple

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
    basis: str = "atr"  # "volume_profile" | "atr" | "fvg" | "vwap"
    entry_low: Optional[float] = None
    entry_high: Optional[float] = None
    take_profit_2: Optional[float] = None
    dca_zone: Optional[Tuple[float, float]] = None


@dataclass
class ScalpSignal:
    symbol: str
    tide: str                     # "BULLISH" | "BEARISH"
    rsi: ScalpRSISnapshot
    wave_screens_confirmed: List[str] = field(default_factory=list)  # khung nào xác nhận pullback
    ripple_confirmed: bool = False  # Màn hình 3 (1m RSI-2) có xác nhận không
    trade_plan: Optional[ScalpTradePlan] = None
    fvg_zone: Optional[Tuple[float, float]] = None
    vwap_deviation: Optional[float] = None
    confluence_factors: List[str] = field(default_factory=list)
    dca_eligible: bool = False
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


def compute_fair_value_gaps(df: pd.DataFrame, min_gap_pct: float = 0.05) -> List[Dict[str, Any]]:
    """Phát hiện các khoảng trống thanh khoản FVG (Fair Value Gap - ICT/SMC).
    Một nến 3 thanh [i-2, i-1, i]:
      - Bullish FVG: Low[i] > High[i-2] -> vùng gap [High[i-2], Low[i]]
      - Bearish FVG: High[i] < Low[i-2] -> vùng gap [High[i], Low[i-2]]
    """
    if df is None or len(df) < 5:
        return []
    high = df["high"].values
    low = df["low"].values
    close = df["close"].values
    n = len(df)
    fvgs = []
    start_idx = max(2, n - 20)
    for i in range(start_idx, n):
        cur_c = close[i]
        if cur_c <= 0:
            continue
        if low[i] > high[i - 2]:
            gap_size = low[i] - high[i - 2]
            gap_pct = gap_size / cur_c * 100.0
            if gap_pct >= min_gap_pct:
                mitigated = any(low[k] <= high[i - 2] for k in range(i + 1, n))
                if not mitigated:
                    fvgs.append({
                        "type": "BULLISH",
                        "bottom": float(high[i - 2]),
                        "top": float(low[i]),
                        "gap_pct": float(gap_pct),
                        "bar_index": i,
                    })
        elif high[i] < low[i - 2]:
            gap_size = low[i - 2] - high[i]
            gap_pct = gap_size / cur_c * 100.0
            if gap_pct >= min_gap_pct:
                mitigated = any(high[k] >= low[i - 2] for k in range(i + 1, n))
                if not mitigated:
                    fvgs.append({
                        "type": "BEARISH",
                        "bottom": float(high[i]),
                        "top": float(low[i - 2]),
                        "gap_pct": float(gap_pct),
                        "bar_index": i,
                    })
    return fvgs


def compute_micro_vwap(df: pd.DataFrame, num_bars: int = 50) -> Dict[str, float]:
    """Tính Micro-VWAP và các dải độ lệch chuẩn (Standard Deviation Bands) trên khung 1m/5m."""
    if df is None or len(df) < 10:
        return {}
    sub = df.tail(num_bars)
    high = sub["high"]
    low = sub["low"]
    close = sub["close"]
    vol = sub["volume"].replace(0, np.nan).fillna(1.0)
    tp = (high + low + close) / 3.0
    cum_vol = vol.sum()
    if cum_vol <= 0:
        return {}
    vwap = float((tp * vol).sum() / cum_vol)
    variance = float((vol * ((tp - vwap) ** 2)).sum() / cum_vol)
    stdev = math.sqrt(max(0.0, variance))
    cur_price = float(close.iloc[-1])
    z_score = (cur_price - vwap) / stdev if stdev > 0 else 0.0
    return {
        "vwap": vwap,
        "stdev": stdev,
        "upper_band": vwap + 1.5 * stdev,
        "lower_band": vwap - 1.5 * stdev,
        "z_score": float(z_score),
    }


def compute_micro_ema(close: pd.Series, fast: int = 9, slow: int = 21) -> Dict[str, float]:
    """Tính EMA 9 và EMA 21 cho micro-trend alignment."""
    if close is None or len(close) < slow:
        return {}
    ema_fast = float(close.ewm(span=fast, adjust=False).mean().iloc[-1])
    ema_slow = float(close.ewm(span=slow, adjust=False).mean().iloc[-1])
    return {
        "ema_fast": ema_fast,
        "ema_slow": ema_slow,
        "aligned_bullish": ema_fast > ema_slow,
        "aligned_bearish": ema_fast < ema_slow,
    }


def evaluate_dca_eligibility(
    trade: Dict[str, Any],
    live_price: float,
    *,
    df_5m: Optional[pd.DataFrame] = None,
    max_dca_steps: int = 2,
) -> Dict[str, Any]:
    """Đánh giá điều kiện DCA thông minh (Scale-In / Trend Pyramiding).
    Quy tắc an toàn:
      1. dca_count < max_dca_steps (mặc định tối đa 2 lần).
      2. Status phải là OPEN hoặc PARTIAL_OPEN.
      3. Bounded Pullback DCA:
         - LONG: giá hồi về vùng pullback an toàn nhưng CHƯA thủng active_stop.
         - SHORT: giá hồi lên vùng pullback an toàn nhưng CHƯA vượt active_stop.
      4. Trend Pyramiding:
         - LONG: giá đang chạy lãi >= +0.5R, nhồi thêm với trailing stop.
         - SHORT: giá đang chạy lãi >= +0.5R, nhồi thêm với trailing stop.
    """
    dca_count = int(trade.get("dca_count") or 0)
    if dca_count >= max_dca_steps:
        return {"eligible": False, "reason": "MAX_DCA_EXCEEDED"}

    status = str(trade.get("status") or "")
    if status not in ("OPEN", "PARTIAL_OPEN"):
        return {"eligible": False, "reason": "POSITION_NOT_OPEN"}

    entry = float(
        trade.get("actual_entry_price")
        or trade.get("planned_entry")
        or trade.get("entry_price")
        or trade.get("dca_avg_entry_price")
        or 0.0
    )
    stop_loss = float(trade.get("active_stop") or trade.get("stop_loss") or 0.0)
    risk = abs(entry - stop_loss)
    if risk <= 0 or entry <= 0:
        return {"eligible": False, "reason": "INVALID_GEOMETRY"}

    side = str(trade.get("side") or "").upper()
    direction = 1.0 if side == "LONG" else -1.0
    cur_r = (live_price - entry) / risk * direction

    # Không được DCA khi đã thủng Stop Loss (ngăn chặn bắt dao rơi)
    if side == "LONG" and live_price <= stop_loss:
        return {"eligible": False, "reason": "STOP_LOSS_BREACHED"}
    if side == "SHORT" and live_price >= stop_loss:
        return {"eligible": False, "reason": "STOP_LOSS_BREACHED"}

    eligible = False
    mode = ""
    # Case A: Bounded Pullback DCA (giá hồi về vùng -0.2R đến -0.6R, trên SL)
    if -0.6 <= cur_r <= -0.2:
        eligible = True
        mode = "BOUNDED_PULLBACK"

    # Case B: Trend Pyramiding (giá đang chạy lãi >= 0.5R, trend đang rất mạnh)
    elif cur_r >= 0.5:
        eligible = True
        mode = "TREND_PYRAMIDING"

    if not eligible:
        return {"eligible": False, "reason": "PRICE_NOT_IN_DCA_ZONE", "cur_r": cur_r}

    # Tính toán Entry trung bình mới sau khi scale-in thêm 50% khối lượng
    vol_ratio = 0.5
    new_avg_entry = (entry * 1.0 + live_price * vol_ratio) / (1.0 + vol_ratio)

    # Dời stop loss bảo vệ:
    # Nếu là Pyramiding: dời stop lên điểm hòa vốn hoặc trailing
    # Nếu là Pullback: giữ stop_loss ban đầu hoặc điều chỉnh siết nhẹ
    new_stop = stop_loss
    if mode == "TREND_PYRAMIDING":
        new_stop = max(stop_loss, entry) if side == "LONG" else min(stop_loss, entry)

    return {
        "eligible": True,
        "mode": mode,
        "reason": mode,
        "cur_r": cur_r,
        "live_price": live_price,
        "new_avg_entry": round(new_avg_entry, 6),
        "new_stop_loss": round(new_stop, 6),
        "volume_multiplier": vol_ratio,
        "next_dca_step": dca_count + 1,
    }


def _build_scalp_trade_plan(
    side: str, entry: float, df_5m: Optional[pd.DataFrame], fvgs: Optional[List[Dict[str, Any]]] = None
) -> Optional[ScalpTradePlan]:
    """
    SL/TP siết chặt cho scalp — kết hợp Fair Value Gap (FVG), Volume Profile micro
    và ATR(5m). Tạo vùng Retest Zone [entry_low, entry_high] và vùng DCA Zone an toàn.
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

    # 1. Kiểm tra Fair Value Gap (FVG)
    if fvgs:
        matching_fvg = next((f for f in fvgs if f["type"] == ("BULLISH" if side == "LONG" else "BEARISH")), None)
        if matching_fvg:
            if side == "LONG" and matching_fvg["bottom"] < entry:
                cand_sl = matching_fvg["bottom"] - 0.1 * atr_5m
                if 0.4 * atr_5m <= abs(entry - cand_sl) <= 2.5 * atr_5m:
                    sl, basis = cand_sl, "fvg"
            elif side == "SHORT" and matching_fvg["top"] > entry:
                cand_sl = matching_fvg["top"] + 0.1 * atr_5m
                if 0.4 * atr_5m <= abs(cand_sl - entry) <= 2.5 * atr_5m:
                    sl, basis = cand_sl, "fvg"

    # 2. Kiểm tra Volume Profile nếu chưa có FVG
    if basis == "atr":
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

    # Tính TP và TP2 theo R:R thực tế
    risk_final = abs(entry - sl)
    tp = entry + risk_final * SCALP.tp_rr if side == "LONG" else entry - risk_final * SCALP.tp_rr
    tp2 = entry + risk_final * (SCALP.tp_rr * 1.6) if side == "LONG" else entry - risk_final * (SCALP.tp_rr * 1.6)

    # Safety net thứ tự
    if side == "LONG" and not (sl < entry < tp):
        sl, tp, basis = sl_atr, tp_atr, "atr"
    if side == "SHORT" and not (sl > entry > tp):
        sl, tp, basis = sl_atr, tp_atr, "atr"

    # Tạo vùng Entry Retest Zone [entry_low, entry_high]
    if side == "LONG":
        entry_low = round(entry - 0.25 * atr_5m, 6)
        entry_high = round(entry + 0.1 * atr_5m, 6)
        dca_zone = (round(sl + 0.3 * (entry - sl), 6), round(entry - 0.3 * (entry - sl), 6))
    else:
        entry_low = round(entry - 0.1 * atr_5m, 6)
        entry_high = round(entry + 0.25 * atr_5m, 6)
        dca_zone = (round(entry + 0.3 * (sl - entry), 6), round(sl - 0.3 * (sl - entry), 6))

    return ScalpTradePlan(
        side=side,
        entry=entry,
        stop_loss=round(sl, 6),
        take_profit=round(tp, 6),
        risk_reward=SCALP.tp_rr,
        basis=basis,
        entry_low=entry_low,
        entry_high=entry_high,
        take_profit_2=round(tp2, 6),
        dca_zone=dca_zone,
    )


def evaluate_scalp_signal(
    symbol: str, ta_result: TAResult, ohlcv_by_tf: Dict[str, pd.DataFrame]
) -> Optional[ScalpSignal]:
    """
    Áp dụng hệ thống Scalping chuyên gia:
      1. Màn hình 1: TIDE (1h) xác định hướng chủ đạo.
      2. Màn hình 2: WAVE (15m/5m RSI) xác nhận pullback.
      3. Màn hình 3: RIPPLE (1m RSI-2 Larry Connors) kích hoạt điểm vào cực ngắn.
      4. MỚI: Tích hợp Fair Value Gap (FVG), Micro-VWAP StDev bands, và Micro-EMA.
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

    confluence_factors = [f"TIDE_{tide}", f"WAVE_{'_'.join(wave_screens)}"]
    if ripple_confirmed:
        confluence_factors.append("RIPPLE_1M_RSI2")

    df_5m = ohlcv_by_tf.get("5m")
    df_1m = ohlcv_by_tf.get("1m")

    # ---- Màn hình 4 (Chuyên gia): FVG & Micro-VWAP ----
    fvgs = compute_fair_value_gaps(df_5m, min_gap_pct=SCALP.fvg_min_gap_pct)
    fvg_zone = None
    if fvgs:
        match_fvg = next((f for f in fvgs if f["type"] == ("BULLISH" if tide == "BULLISH" else "BEARISH")), None)
        if match_fvg:
            fvg_zone = (match_fvg["bottom"], match_fvg["top"])
            confluence_factors.append(f"FVG_{match_fvg['type']}")

    vwap_res = compute_micro_vwap(df_5m)
    vwap_deviation = vwap_res.get("z_score")
    if vwap_deviation is not None:
        if tide == "BULLISH" and vwap_deviation <= -SCALP.vwap_deviation_threshold:
            confluence_factors.append("VWAP_OVERSOLD_BOUNCE")
        elif tide == "BEARISH" and vwap_deviation >= SCALP.vwap_deviation_threshold:
            confluence_factors.append("VWAP_OVERBOUGHT_REJECT")

    # Micro-EMA alignment
    if df_5m is not None and "close" in df_5m:
        ema_res = compute_micro_ema(df_5m["close"], fast=SCALP.micro_ema_fast, slow=SCALP.micro_ema_slow)
        if tide == "BULLISH" and ema_res.get("aligned_bullish"):
            confluence_factors.append("MICRO_EMA_ALIGNED")
        elif tide == "BEARISH" and ema_res.get("aligned_bearish"):
            confluence_factors.append("MICRO_EMA_ALIGNED")

    entry = ta_result.last_close
    side = "LONG" if tide == "BULLISH" else "SHORT"
    trade_plan = _build_scalp_trade_plan(side, entry, df_5m, fvgs=fvgs) if entry > 0 else None

    note = (
        f"Scalp {tide.lower()} (1h) | Sóng: {', '.join(wave_screens)}"
        + (", RSI-2 (1m) kích hoạt" if ripple_confirmed else ", chờ 1m")
        + (f" | FVG: [{fvg_zone[0]:g}-{fvg_zone[1]:g}]" if fvg_zone else "")
        + (f" | VWAP z={vwap_deviation:.2f}" if vwap_deviation is not None else "")
    )

    return ScalpSignal(
        symbol=symbol,
        tide=tide,
        rsi=rsi,
        wave_screens_confirmed=wave_screens,
        ripple_confirmed=ripple_confirmed,
        trade_plan=trade_plan,
        fvg_zone=fvg_zone,
        vwap_deviation=vwap_deviation,
        confluence_factors=confluence_factors,
        dca_eligible=SCALP.dca_enabled,
        note=note,
    )

