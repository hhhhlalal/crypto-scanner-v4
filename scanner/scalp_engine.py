"""
scanner/scalp_engine.py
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

from config import LEARNING, RISK, SCALP, TRADE_LIFECYCLE
from learning.execution import rr_guard, scalp_prices
from scanner import price_action
from market.technical import TAResult, _compute_raw_confluence
from utils.logger import get_logger
from market.volume_profile import compute_volume_profile, nearest_level

log = get_logger("scalp_engine")


# =============================================================================
# RSI THỦ CÔNG (Wilder's smoothing) — không phụ thuộc pandas_ta, nhất quán
# với cách market/technical.py đã tự tính ADX/ROC để tránh vấn đề tương thích thư viện.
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
    rsi = rsi.where(~((avg_gain == 0) & (avg_loss == 0)), 50.0)
    return rsi


@dataclass
class ScalpRSISnapshot:
    """Ảnh chụp RSI đa khung tại thời điểm quét — trả lời trực tiếp câu hỏi
    'khung nào đang quá mua/quá bán' mà người dùng yêu cầu."""

    rsi_1m: Optional[float] = None   # RSI-2 (Connors) — Màn hình 3 (Ripple)
    rsi_5m: Optional[float] = None   # RSI-14 — Màn hình 2 (Wave)
    rsi_15m: Optional[float] = None  # RSI-14 — Màn hình 2 (Wave)
    rsi_1h: Optional[float] = None   # RSI-14 — tham khảo thêm cho Màn hình 1

    previous_1m: Optional[float] = None
    recent_low: Optional[float] = None
    recent_high: Optional[float] = None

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
    atr: float = 0.0
    net_rr_worst: Optional[float] = None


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
    note: str = ""
    # P0.7 scalp-clock-v2: close time (ms) of the newest candle used per timeframe.
    candle_close_ms: Dict[str, int] = field(default_factory=dict)
    # R5 scalp-clock-v3: exchange-time cutoff the 1m/5m frames were fetched at.
    data_as_of_ms: Optional[int] = None
    entry_evidence: Optional[dict] = None



def newest_candle_closes(ohlcv_by_tf: Dict[str, pd.DataFrame]) -> Dict[str, int]:
    """Close time (ms) of the last candle in each frame; index is the candle open time."""
    from learning.data_quality import timeframe_to_milliseconds

    closes: Dict[str, int] = {}
    for tf, df in (ohlcv_by_tf or {}).items():
        try:
            if df is None or len(df) == 0:
                continue
            opened = int(pd.Timestamp(df.index[-1]).timestamp() * 1000)
            closes[tf] = opened + int(timeframe_to_milliseconds(tf))
        except (TypeError, ValueError):
            continue
    return closes


def compute_rsi_snapshot(ohlcv_by_tf: Dict[str, pd.DataFrame]) -> ScalpRSISnapshot:
    """Tính RSI cho từng khung có sẵn dữ liệu. Khung thiếu dữ liệu -> None,
    không làm lỗi toàn bộ snapshot (một khung thiếu vẫn dùng được các khung còn lại)."""
    snap = ScalpRSISnapshot()
    try:
        if "1m" in ohlcv_by_tf and len(ohlcv_by_tf["1m"]) >= SCALP.rsi_fast_period + 5:
            r = _compute_rsi(ohlcv_by_tf["1m"]["close"], SCALP.rsi_fast_period)
            recent = r.iloc[-6:-1]
            if recent.notna().all():
                snap.recent_low, snap.recent_high = float(recent.min()), float(recent.max())
            snap.previous_1m = float(r.iloc[-2]) if pd.notna(r.iloc[-2]) else None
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


def _pick_fvg_stop(
    side: str, entry: float, atr_5m: float, fvgs: List[Dict[str, Any]]
) -> Optional[float]:
    """Stop theo FVG gần entry nhất trong các FVG hợp lệ cùng hướng.

    Trước đây chỉ lấy FVG cùng hướng ĐẦU TIÊN trong danh sách (FVG cũ nhất),
    và nếu FVG đó không hợp lệ thì bỏ qua cả các FVG mới hơn. Giờ xét mọi FVG
    cùng hướng nằm đúng phía entry, giữ những stop cách entry 0.4–2.5 ATR,
    và chọn stop gần entry nhất; hòa thì lấy FVG mới hơn.
    """
    wanted = "BULLISH" if side == "LONG" else "BEARISH"
    candidates = []
    for fvg in fvgs:
        if fvg.get("type") != wanted:
            continue
        if side == "LONG" and fvg["bottom"] < entry:
            stop = fvg["bottom"] - 0.1 * atr_5m
        elif side == "SHORT" and fvg["top"] > entry:
            stop = fvg["top"] + 0.1 * atr_5m
        else:
            continue
        distance = abs(entry - stop)
        if 0.4 * atr_5m <= distance <= 2.5 * atr_5m:
            candidates.append((distance, -int(fvg.get("bar_index", 0)), stop))
    if not candidates:
        return None
    return min(candidates)[2]


def _build_scalp_trade_plan(
    side: str, entry: float, df_5m: Optional[pd.DataFrame], fvgs: Optional[List[Dict[str, Any]]] = None
) -> Optional[ScalpTradePlan]:
    """
    SL/TP siết chặt cho scalp — kết hợp Fair Value Gap (FVG), Volume Profile micro
    và ATR(5m). Tạo vùng Retest Zone [entry_low, entry_high].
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
    if SCALP.fvg_enabled and fvgs:
        fvg_sl = _pick_fvg_stop(side, entry, atr_5m, fvgs)
        if fvg_sl is not None:
            sl, basis = fvg_sl, "fvg"

    # 2. Kiểm tra Volume Profile nếu chưa có FVG
    if basis == "atr":
        vp = compute_volume_profile(df_5m, num_bins=20, lookback_bars=None)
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

    # Keep full precision until the symbol's tick is known (also for sub-cent tokens).
    sign = 1 if side == "LONG" else -1
    low, high = sorted((entry - sign * 0.25 * atr_5m, entry + sign * 0.1 * atr_5m))
    if not all(math.isfinite(p) and p > 0 for p in (entry, low, high, sl, tp, tp2)):
        return None
    return ScalpTradePlan(
        side=side, entry=entry, stop_loss=sl, take_profit=tp, risk_reward=SCALP.tp_rr,
        basis=basis, entry_low=low, entry_high=high, take_profit_2=tp2, atr=atr_5m,
    )


def _reclaimed(side, rsi, reversal, defended):
    previous, current = rsi.previous_1m, rsi.rsi_1m
    if previous is None or current is None:
        return False
    if side == "LONG":
        return (reversal and previous <= SCALP.rsi2_extreme_low < current <= 50) or (
            defended and rsi.recent_low is not None and rsi.recent_low <= SCALP.rsi2_extreme_low
            and max(previous, SCALP.rsi2_extreme_low) < current <= SCALP.overbought_threshold)
    return (reversal and previous >= SCALP.rsi2_extreme_high > current >= 50) or (
        defended and rsi.recent_high is not None and rsi.recent_high >= SCALP.rsi2_extreme_high
        and min(previous, SCALP.rsi2_extreme_high) > current >= SCALP.oversold_threshold)


def prepare_scalp(signal, frame, bundle, cutoff, *, policy=TRADE_LIFECYCLE, costs=LEARNING):
    """Preview the executable plan before the top-N cut. The tracker still checks every admission."""
    plan = getattr(signal, "trade_plan", None)
    if not plan or not signal.ripple_confirmed or not getattr(signal, "entry_evidence", None):
        return
    ctx = signal.entry_evidence
    if "feasible" in ctx:
        return
    rules = getattr(bundle, "execution_rules", None) or {}
    try:
        tick = float(rules.get("price_tick") or 0.)
    except (ValueError, TypeError):
        ctx["feasible"] = False
        return
    if not math.isfinite(tick) or tick < 0:
        ctx["feasible"] = False
        return
    quote = {k: getattr(bundle, k, None) for k in
             ("funding_rate", "funding_rate_mean", "funding_interval_hours", "next_funding_time_ms")}
    funding = scalp_prices.funding_budget(costs, plan.side, quote, cutoff)
    minimum = policy.min_net_risk_reward
    clocks = getattr(signal, "candle_close_ms", {})
    fresh = cutoff is not None and all(
        key in clocks and 0 <= cutoff - clocks[key] < period
        for key, period in (("1m", 60_000), ("5m", 300_000)))
    if ctx.get("reclaim") and not fresh:
        ctx["feasible"] = False
        return
    raw = (plan.entry_low, plan.entry_high, plan.entry)
    ctx.update(original=raw, base_target=plan.take_profit, funding_pct=funding, minimum=minimum)
    # Round stops towards the entry and targets towards the entry. A collapsed
    # stop or runner is not an executable plan.
    long = plan.side == "LONG"
    stop = scalp_prices.tick_price(plan.stop_loss, tick, up=long)
    target = scalp_prices.tick_price(plan.take_profit, tick, up=not long)
    runner = scalp_prices.tick_price(plan.take_profit_2, tick, up=not long)
    if not (0 < stop < raw[0] < raw[1] < target < runner if long
            else 0 < runner < target < raw[0] < raw[1] < stop):
        ctx["feasible"] = False
        return
    plan.stop_loss, plan.take_profit_2 = stop, runner

    def guard(tp):
        return scalp_prices.zone(plan.side, raw[0], raw[1], stop, tp, minimum, costs, None, funding, tick)

    allowed, cost = guard(target)
    ctx["base_feasible"] = allowed is not None
    room = price_action.target_room(frame, plan.side, plan.entry, plan.atr, cutoff) if fresh else None
    defended = fresh and price_action.defended_pullback(frame, plan.side, cutoff)
    ctx.update(room=room, defended=defended)
    # Do not stretch a valid target just to manufacture more fills. A second
    # chance needs an actual sweep and recovery, positive pressure and space.
    if (allowed is None and ctx.get("allow_reclaim") and policy.partial_tp_fraction == 1.0 and defended
            and ctx.get("impulse", 0.) > 0 and abs(plan.entry-stop) >= 2 * cost * plan.entry):
        target = scalp_prices.bounded_target(plan.side, plan.entry, stop, target, runner, room, minimum, cost, tick)
        allowed, cost = guard(target)
    ctx.update(feasible=allowed is not None, target=target)
    if allowed is None:
        return
    plan.take_profit = target
    plan.entry_low, plan.entry_high = allowed
    plan.entry = scalp_prices.tick_price(sum(allowed) / 2, tick, up=not long)
    plan.risk_reward = abs(target - plan.entry) / abs(plan.entry - stop)
    worst = rr_guard.worst_fill(plan.side, *allowed)
    plan.net_rr_worst = rr_guard.net_rr(plan.side, worst, stop, target, cost)


def scalp_priority(signal):
    """A confirmed, cost-feasible signal gets a slot before a rejected signal."""
    evidence = getattr(signal, "entry_evidence", None)
    confirmed = signal.ripple_confirmed
    feasible = (evidence or {}).get("feasible", evidence is None)
    return (confirmed and feasible, confirmed, len(signal.wave_screens_confirmed),
            (evidence or {}).get("impulse", 0.))


def evaluate_scalp_signal(
    symbol: str, ta_result: TAResult, ohlcv_by_tf: Dict[str, pd.DataFrame],
    *, quality: Optional[bool] = None, reclaim: Optional[bool] = None,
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

    side = "LONG" if tide == "BULLISH" else "SHORT"
    if quality is None:
        quality = SCALP.entry_quality_enabled and TRADE_LIFECYCLE.min_net_risk_reward > 0
    evidence = None
    if quality:
        strength, reversal = price_action.impulse(ohlcv_by_tf.get("1m"), side)
        if reclaim is None:
            reclaim = SCALP.reclaim_enabled
        closes = newest_candle_closes(ohlcv_by_tf)
        defended = strength > 0 and price_action.defended_pullback(
            ohlcv_by_tf.get("5m"), side, closes.get("1m"))
        recovered = reclaim and _reclaimed(side, rsi, reversal, defended)
        evidence = {"version": "scalp-entry-v2", "impulse": strength, "reclaim": recovered,
                    "allow_reclaim": reclaim}
        ripple_confirmed = ripple_confirmed or recovered

    confluence_factors = [f"TIDE_{tide}", f"WAVE_{'_'.join(wave_screens)}"]
    if ripple_confirmed:
        confluence_factors.append("RIPPLE_1M_RECLAIM" if evidence and evidence["reclaim"] else "RIPPLE_1M_RSI2")

    df_5m = ohlcv_by_tf.get("5m")
    df_1m = ohlcv_by_tf.get("1m")

    # ---- Màn hình 4 (Chuyên gia): FVG & Micro-VWAP ----
    fvgs = compute_fair_value_gaps(df_5m, min_gap_pct=SCALP.fvg_min_gap_pct) if SCALP.fvg_enabled else []
    fvg_zone = None
    if fvgs:
        match_fvg = next((f for f in fvgs if f["type"] == ("BULLISH" if tide == "BULLISH" else "BEARISH")), None)
        if match_fvg:
            fvg_zone = (match_fvg["bottom"], match_fvg["top"])
            confluence_factors.append(f"FVG_{match_fvg['type']}")

    vwap_res = compute_micro_vwap(df_5m) if SCALP.vwap_enabled else {}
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

    entry = float(df_1m["close"].iloc[-1]) if df_1m is not None and not df_1m.empty else 0.0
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
        note=note,
        candle_close_ms=newest_candle_closes(ohlcv_by_tf),
        entry_evidence=evidence,
    )
