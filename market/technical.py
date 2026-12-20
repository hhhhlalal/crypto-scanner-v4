"""
market/technical.py
============
Bộ máy phân tích kỹ thuật ĐA KHUNG THỜI GIAN (15m/1h/4h/1D).

Với mỗi khung thời gian, tính toán:
  - EMA Ribbon (20/50/200)       -> xác định xu hướng
  - MACD (12,26,9)                -> động lượng & phân kỳ
  - RSI(14) + Stochastic RSI      -> quá mua/quá bán
  - SuperTrend(10, 3.0)           -> lọc nhiễu, xác định xu hướng theo ATR
  - Bollinger Bands(20, 2.0)      -> đo độ nén/giãn của biến động (squeeze)
  - ATR(14)                       -> đo biến động tuyệt đối, dùng để đặt SL
  - VWAP                          -> giá trị hợp lý theo khối lượng trong phiên

Mỗi khung thời gian được quy về 2 điểm con [0, 100]:
  - trend_sub_score  : sức mạnh xu hướng/động lượng trong khung đó
  - volume_sub_score : xác nhận bằng khối lượng & biến động trong khung đó

Cuối cùng, các điểm con của từng khung được trộn theo trọng số
(config.TIMEFRAMES.timeframe_weights) thành Trend_Score và Volume_Score
tổng hợp của coin — đầu vào trực tiếp cho predictor_model.py.
"""
import numpy as np

# --- Tương thích ngược: pandas-ta / pandas-ta-classic dùng numpy.NaN, nhưng
# numpy >= 1.24 (và toàn bộ numpy 2.x) đã loại bỏ alias này, chỉ còn
# numpy.nan (chữ thường). Patch nhẹ này giúp pandas-ta-classic / pandas-ta chạy được trên
# môi trường numpy mới mà KHÔNG cần hạ cấp numpy trong một số trường hợp.
if not hasattr(np, "NaN"):
    np.NaN = np.nan  # type: ignore[attr-defined]

import pandas as pd
try:
    import pandas_ta_classic as ta
except ImportError:  # fallback khi chạy project cũ đã cài pandas-ta
    import pandas_ta as ta
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from config import INDICATORS, TIMEFRAMES, VOLUME_FLOW
from learning.storage.data_quality import timeframe_to_milliseconds
from market.projection import PriceProjection, compute_price_projection
from utils.logger import get_logger
from market.volume_profile import VolumeProfileResult, compute_volume_profile

log = get_logger("ta_engine")


@dataclass
class TimeframeSignal:
    """Giá trị chỉ báo + điểm con của MỘT khung thời gian."""

    timeframe: str
    event_time_ms: int = 0       # thời điểm MỞ của nến đã đóng dùng tạo feature
    close: float = 0.0
    ema20: float = 0.0
    ema50: float = 0.0
    ema200: float = 0.0
    rsi: float = 50.0
    stoch_rsi_k: float = 50.0
    stoch_rsi_d: float = 50.0
    macd: float = 0.0
    macd_signal: float = 0.0
    macd_hist: float = 0.0
    macd_hist_prev: float = 0.0
    supertrend_dir: int = 0  # +1 = bullish, -1 = bearish, 0 = không xác định
    bb_upper: float = 0.0
    bb_lower: float = 0.0
    bb_mid: float = 0.0
    bb_bandwidth: float = 0.0
    bb_bandwidth_pctile: float = 50.0
    atr: float = 0.0
    vwap: float = 0.0
    volume: float = 0.0
    volume_sma20: float = 0.0
    relative_volume: float = 1.0
    # Proxy dòng tiền từ OHLCV: dương = buyer chủ động chiếm ưu thế,
    # âm = seller chủ động chiếm ưu thế. Không giả vờ đây là tick delta thật.
    volume_delta_ratio: float = 0.0
    buy_pressure_pct: float = 50.0

    # --- Nhóm chỉ báo bổ sung: xác định SỚM một con sóng xu hướng mới ---
    adx: float = 0.0              # sức mạnh xu hướng (không phân biệt hướng)
    plus_di: float = 0.0
    minus_di: float = 0.0
    donchian_upper: float = 0.0
    donchian_lower: float = 0.0
    donchian_breakout: int = 0    # +1 = phá đỉnh N-kỳ (sóng tăng mới), -1 = phá đáy, 0 = chưa phá
    breakout_level: float = 0.0   # biên Donchian trước nến hiện tại, dùng làm vùng retest
    roc: float = 0.0              # % thay đổi giá qua N kỳ (momentum)
    ichimoku_tenkan: float = 0.0
    ichimoku_kijun: float = 0.0
    ichimoku_senkou_a: float = 0.0
    ichimoku_senkou_b: float = 0.0
    ichimoku_cloud_position: int = 0  # +1 = giá trên mây, -1 = dưới mây, 0 = trong mây

    trend_sub_score: float = 50.0
    volume_sub_score: float = 50.0

    # Volume Profile của khung này (POC/Value Area/HVN/LVN) — dùng để đặt
    # Entry/SL/TP theo mật độ thanh khoản thay vì chỉ ATR cố định.
    volume_profile: Optional[VolumeProfileResult] = None

    # Dự đoán "giá có thể chạy tới đâu" (Measured Move + Fibonacci
    # Extension, điều chỉnh theo nhịp độ thị trường) cho khung này.
    price_projection: Optional[PriceProjection] = None

    # Vote thô giữ nguyên cho trend_sub_score; confluence gộp theo family trước.
    votes: Dict[str, int] = field(default_factory=dict)
    confluence_ratio: float = 0.0  # tỷ lệ family có hướng đồng thuận, [0.5, 1.0]


@dataclass
class TAResult:
    """Kết quả phân tích kỹ thuật tổng hợp của MỘT symbol trên mọi khung."""

    symbol: str
    per_tf: Dict[str, TimeframeSignal] = field(default_factory=dict)
    trend_score: float = 50.0    # Trend_Score tổng hợp, đã trộn trọng số các TF
    volume_score: float = 50.0   # Volume_Score tổng hợp
    volume_direction: str = "NEUTRAL"  # "BULLISH" | "BEARISH" | "NEUTRAL"
    volume_alignment_ratio: float = 0.0
    relative_volume: float = 1.0
    volume_delta_ratio: float = 0.0
    buy_pressure_pct: float = 50.0
    large_trade_ratio: float = 0.0
    atr_primary: float = 0.0     # ATR của khung chính (1h), dùng để tính SL/TP
    last_close: float = 0.0
    as_of_ms: int = 0            # thời điểm mọi feature point-in-time đã sẵn sàng
    notes: List[str] = field(default_factory=list)

    # --- Đồng thuận đa phương pháp (xem config.CONSENSUS) ---
    confluence_ratio: float = 0.0     # trộn trọng số confluence_ratio của các khung

    # --- Xu hướng ngắn hạn (15m+1h) vs trung hạn (4h+1D) ---
    # Tách riêng để trả lời đúng yêu cầu "dự đoán xu hướng ngắn/trung hạn":
    # 2 khung nhỏ phản ánh biến động sắp tới trong vài giờ, 2 khung lớn phản
    # ánh xu hướng bền vững hơn trong vài ngày.
    short_term_score: float = 50.0    # trung bình trend_sub_score của 15m + 1h
    medium_term_score: float = 50.0   # trung bình trend_sub_score của 4h + 1d

    # --- Multi-TF Divergence Detection ---
    # Mức độ bất đồng giữa các timeframe. Nếu 1h bullish nhưng 4h bearish,
    # đây là dấu hiệu pullback chứ chưa đảo chiều → model cần biết.
    tf_divergence_score: float = 0.0      # abs(short_term - medium_term), [0, 100]
    tf_trend_alignment: float = 1.0       # % số TF cùng hướng trend, [0, 1]

    # --- "Đón sóng": tín hiệu breakout Donchian mới nhất trên khung chính ---
    wave_signal: Optional[str] = None  # "BREAKOUT_BULLISH" | "BREAKOUT_BEARISH" | None

    # Giữ ngữ nghĩa feature cũ cho model đã train và lịch sử đã lưu.
    # None hỗ trợ TAResult do caller/test cũ tự dựng, chỉ có confluence_ratio.
    legacy_confluence_ratio: Optional[float] = None


def _clip(x: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, x))


def _calculate_vwap(df: pd.DataFrame) -> pd.Series:
    """Tính VWAP theo UTC nhưng không để pandas-ta phát cảnh báo mất timezone.

    pandas-ta nhóm VWAP theo ngày bằng PeriodIndex. Timezone không tham gia
    công thức, nên ta đưa cho thư viện một bản index UTC-naive rồi gắn kết quả
    trở lại index UTC gốc theo vị trí. Dữ liệu nguồn và timestamp DB không đổi.
    """
    source = df[["high", "low", "close", "volume"]].copy()
    if isinstance(source.index, pd.DatetimeIndex) and source.index.tz is not None:
        source.index = source.index.tz_convert("UTC").tz_localize(None)
    calculated = ta.vwap(
        source["high"], source["low"], source["close"], source["volume"]
    )
    if calculated is None or len(calculated) != len(df):
        raise ValueError("VWAP không trả về đủ số hàng")
    return pd.Series(np.asarray(calculated, dtype=float), index=df.index)


def _indicator_columns() -> Dict[str, str]:
    """Tên cột pandas-ta theo cấu hình chỉ báo hiện tại."""
    macd = f"{INDICATORS.macd_fast}_{INDICATORS.macd_slow}_{INDICATORS.macd_signal}"
    stoch = f"{INDICATORS.stoch_rsi_period}_{INDICATORS.stoch_rsi_period}_{INDICATORS.stoch_k}_{INDICATORS.stoch_d}"
    bb = f"{INDICATORS.bb_period}_{INDICATORS.bb_std}"
    return {
        "macd": f"MACD_{macd}", "macd_signal": f"MACDs_{macd}", "macd_hist": f"MACDh_{macd}",
        "stoch_k": f"STOCHRSIk_{stoch}", "stoch_d": f"STOCHRSId_{stoch}",
        "supertrend_dir": f"SUPERTd_{INDICATORS.supertrend_period}_{INDICATORS.supertrend_multiplier}",
        "bb_upper": f"BBU_{bb}", "bb_lower": f"BBL_{bb}", "bb_mid": f"BBM_{bb}",
    }


def compute_indicator_frame(df: pd.DataFrame) -> pd.DataFrame:
    """Tính mọi cột chỉ báo cho một khung, mỗi hàng chỉ dùng nến tới hàng đó.

    Tách khỏi ``compute_timeframe_signal`` để kiểm tra look-ahead theo từng
    hàng (xem ``learning/evaluation/lookahead_audit.py``). Không bắt lỗi ở đây.
    """
    df = df.copy()
    # ---- 1. EMA Ribbon ----
    df["ema20"] = ta.ema(df["close"], length=INDICATORS.ema_fast)
    df["ema50"] = ta.ema(df["close"], length=INDICATORS.ema_mid)
    df["ema200"] = ta.ema(df["close"], length=INDICATORS.ema_slow)

    # ---- 2. MACD ----
    macd_df = ta.macd(
        df["close"], fast=INDICATORS.macd_fast, slow=INDICATORS.macd_slow, signal=INDICATORS.macd_signal
    )
    macd_col = f"MACD_{INDICATORS.macd_fast}_{INDICATORS.macd_slow}_{INDICATORS.macd_signal}"
    macds_col = f"MACDs_{INDICATORS.macd_fast}_{INDICATORS.macd_slow}_{INDICATORS.macd_signal}"
    macdh_col = f"MACDh_{INDICATORS.macd_fast}_{INDICATORS.macd_slow}_{INDICATORS.macd_signal}"
    if macd_df is not None:
        df = df.join(macd_df)

    # ---- 3. RSI + Stochastic RSI ----
    df["rsi"] = ta.rsi(df["close"], length=INDICATORS.rsi_period)
    stoch_rsi_df = ta.stochrsi(
        df["close"],
        length=INDICATORS.stoch_rsi_period,
        rsi_length=INDICATORS.stoch_rsi_period,
        k=INDICATORS.stoch_k,
        d=INDICATORS.stoch_d,
    )
    k_col = f"STOCHRSIk_{INDICATORS.stoch_rsi_period}_{INDICATORS.stoch_rsi_period}_{INDICATORS.stoch_k}_{INDICATORS.stoch_d}"
    d_col = f"STOCHRSId_{INDICATORS.stoch_rsi_period}_{INDICATORS.stoch_rsi_period}_{INDICATORS.stoch_k}_{INDICATORS.stoch_d}"
    if stoch_rsi_df is not None:
        df = df.join(stoch_rsi_df)

    # ---- 4. SuperTrend ----
    st_df = ta.supertrend(
        df["high"], df["low"], df["close"],
        length=INDICATORS.supertrend_period, multiplier=INDICATORS.supertrend_multiplier,
    )
    dir_col = f"SUPERTd_{INDICATORS.supertrend_period}_{INDICATORS.supertrend_multiplier}"
    if st_df is not None:
        df = df.join(st_df)

    # ---- 5. Bollinger Bands (squeeze/expansion) ----
    bb_df = ta.bbands(df["close"], length=INDICATORS.bb_period, std=INDICATORS.bb_std)
    bbu_col = f"BBU_{INDICATORS.bb_period}_{INDICATORS.bb_std}"
    bbl_col = f"BBL_{INDICATORS.bb_period}_{INDICATORS.bb_std}"
    bbm_col = f"BBM_{INDICATORS.bb_period}_{INDICATORS.bb_std}"
    if bb_df is not None:
        df = df.join(bb_df)
    if bbu_col in df.columns and bbl_col in df.columns and bbm_col in df.columns:
        # Bandwidth = (upper - lower) / mid -> đo độ "rộng" tương đối của dải BB.
        df["bb_bandwidth"] = (df[bbu_col] - df[bbl_col]) / df[bbm_col].replace(0, np.nan)
        # Percentile rolling: bandwidth hiện tại đứng ở đâu so với lịch sử của chính nó
        # -> squeeze (percentile thấp) thường đi trước một đợt biến động mạnh (expansion).
        # Expanding: hàng t chỉ xếp hạng trên lịch sử tới t. Hàng cuối giữ
        # nguyên giá trị cũ (rank toàn khung), các hàng trước không còn nhìn
        # thấy bandwidth tương lai.
        df["bb_bw_pctile"] = df["bb_bandwidth"].expanding().rank(pct=True) * 100.0

    # ---- 6. ATR (biến động tuyệt đối, dùng để tính SL theo config.RISK) ----
    df["atr"] = ta.atr(df["high"], df["low"], df["close"], length=INDICATORS.atr_period)

    # ---- 7. VWAP ----
    try:
        df["vwap"] = _calculate_vwap(df)
    except Exception:
        # VWAP của pandas_ta yêu cầu DatetimeIndex; nếu lỗi (vd dữ liệu
        # thiếu index datetime hợp lệ) thì bỏ qua, dùng giá đóng cửa thay thế.
        df["vwap"] = df["close"]

    flow_n = VOLUME_FLOW.lookback_periods
    # Baseline chỉ dùng các nến TRƯỚC nến hiện tại để volume spike của
    # chính nến đang chạy không tự nâng mẫu số và làm tín hiệu bị cùn.
    df["volume_sma20"] = df["volume"].shift(1).rolling(flow_n).mean()
    df["relative_volume"] = df["volume"] / df["volume_sma20"].replace(0, np.nan)

    # Hai proxy độc lập cho phe mua/bán:
    # 1) vị trí close trong biên high-low (CLV/CMF),
    # 2) volume gắn dấu theo thân nến. Trộn rolling 20 nến giúp giảm
    # nhiễu so với việc chỉ nhìn màu của một cây nến cuối.
    candle_range = (df["high"] - df["low"]).replace(0, np.nan)
    df["clv"] = (((df["close"] - df["low"]) - (df["high"] - df["close"])) / candle_range).fillna(0.0).clip(-1.0, 1.0)
    rolling_volume = df["volume"].rolling(flow_n).sum().replace(0, np.nan)
    df["cmf_proxy"] = (df["clv"] * df["volume"]).rolling(flow_n).sum() / rolling_volume
    signed_body = np.sign(df["close"] - df["open"]) * df["volume"]
    df["signed_volume_ratio"] = signed_body.rolling(flow_n).sum() / rolling_volume
    df["volume_delta_ratio"] = (
        0.60 * df["cmf_proxy"].fillna(0.0)
        + 0.40 * df["signed_volume_ratio"].fillna(0.0)
    ).clip(-1.0, 1.0)
    df["buy_pressure_pct"] = (50.0 + 50.0 * df["volume_delta_ratio"]).clip(0.0, 100.0)

    # ---- 8. ADX / +DI / -DI (Wilder's method, tính TAY bằng pandas/numpy) ----
    # Tính thủ công thay vì gọi thư viện để KHÔNG phụ thuộc vào tên cột nội
    # bộ của pandas_ta/pandas_ta_classic (vốn đã từng đổi khác nhau giữa 2
    # thư viện này) -> chắc chắn hoạt động bất kể phiên bản thư viện nào.
    up_move = df["high"].diff()
    down_move = -df["low"].diff()
    plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
    minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)
    tr = pd.concat(
        [df["high"] - df["low"], (df["high"] - df["close"].shift()).abs(),
         (df["low"] - df["close"].shift()).abs()],
        axis=1,
    ).max(axis=1)
    adx_n = INDICATORS.adx_period
    atr_wilder = tr.ewm(alpha=1 / adx_n, adjust=False).mean()
    plus_di_series = 100 * pd.Series(plus_dm, index=df.index).ewm(alpha=1 / adx_n, adjust=False).mean() / atr_wilder.replace(0, np.nan)
    minus_di_series = 100 * pd.Series(minus_dm, index=df.index).ewm(alpha=1 / adx_n, adjust=False).mean() / atr_wilder.replace(0, np.nan)
    dx = 100 * (plus_di_series - minus_di_series).abs() / (plus_di_series + minus_di_series).replace(0, np.nan)
    df["adx"] = dx.ewm(alpha=1 / adx_n, adjust=False).mean()
    df["plus_di"] = plus_di_series
    df["minus_di"] = minus_di_series

    # ---- 9. Donchian Channel Breakout ("đón sóng") ----
    # So sánh giá đóng cửa hiện tại với kênh N-kỳ TÍNH TỚI TRƯỚC nến hiện
    # tại (shift 1) để tránh "nhìn thấy tương lai" (look-ahead bias) khi
    # phát hiện breakout.
    dc_n = INDICATORS.donchian_period
    df["donchian_upper"] = df["high"].rolling(dc_n).max()
    df["donchian_lower"] = df["low"].rolling(dc_n).min()
    prev_upper = df["donchian_upper"].shift(1)
    prev_lower = df["donchian_lower"].shift(1)
    df["donchian_prev_upper"] = prev_upper
    df["donchian_prev_lower"] = prev_lower
    df["donchian_breakout_flag"] = np.where(
        df["close"] > prev_upper, 1, np.where(df["close"] < prev_lower, -1, 0)
    )

    # ---- 10. Rate of Change (momentum: sóng đang mạnh dần hay yếu dần) ----
    df["roc"] = (df["close"] / df["close"].shift(INDICATORS.roc_period) - 1.0) * 100.0

    # ---- 11. Ichimoku Cloud (chỉ lấy vị trí giá so với mây hiện tại) ----
    tenkan_n, kijun_n, senkou_b_n = (
        INDICATORS.ichimoku_tenkan, INDICATORS.ichimoku_kijun, INDICATORS.ichimoku_senkou_b
    )
    tenkan = (df["high"].rolling(tenkan_n).max() + df["low"].rolling(tenkan_n).min()) / 2
    kijun = (df["high"].rolling(kijun_n).max() + df["low"].rolling(kijun_n).min()) / 2
    # Senkou A/B được vẽ dịch về phía trước kijun_n nến, nên mây "hiện tại"
    # tại nến t là giá trị tính ở nến t - kijun_n. So giá với giá trị chưa
    # dịch là so với mây của tương lai, không phải mây đang hiện trên chart.
    senkou_a = ((tenkan + kijun) / 2).shift(kijun_n)
    senkou_b = (
        (df["high"].rolling(senkou_b_n).max() + df["low"].rolling(senkou_b_n).min()) / 2
    ).shift(kijun_n)
    df["ichimoku_tenkan"] = tenkan
    df["ichimoku_kijun"] = kijun
    df["ichimoku_senkou_a"] = senkou_a
    df["ichimoku_senkou_b"] = senkou_b
    # Cần đủ cả hai đường mây; thiếu một đường thì vị trí là trung lập thay
    # vì so với một đường duy nhất.
    cloud_top = pd.concat([senkou_a, senkou_b], axis=1).max(axis=1, skipna=False)
    cloud_bottom = pd.concat([senkou_a, senkou_b], axis=1).min(axis=1, skipna=False)
    df["ichimoku_cloud_pos"] = np.where(
        df["close"] > cloud_top, 1, np.where(df["close"] < cloud_bottom, -1, 0)
    )
    return df


# =============================================================================
# TÍNH CHỈ BÁO CHO MỘT KHUNG THỜI GIAN
# =============================================================================
def compute_timeframe_signal(tf: str, df: Optional[pd.DataFrame]) -> Optional[TimeframeSignal]:
    """
    Nhận vào DataFrame OHLCV (index = timestamp, cột open/high/low/close/volume)
    của một khung thời gian, trả về TimeframeSignal đã tính đủ chỉ báo + điểm.

    Trả về None nếu dữ liệu không đủ (ít hơn ~60 nến) để tính EMA200/ATR
    một cách đáng tin cậy -> khung đó sẽ bị loại khỏi phép trộn trọng số
    (xem analyze_symbol), tránh làm sai lệch điểm tổng hợp.
    """
    if df is None or len(df) < 60:
        return None

    try:
        df = compute_indicator_frame(df)
        _cols = _indicator_columns()
        macd_col, macds_col, macdh_col = _cols["macd"], _cols["macd_signal"], _cols["macd_hist"]
        k_col, d_col = _cols["stoch_k"], _cols["stoch_d"]
        dir_col = _cols["supertrend_dir"]
        bbu_col, bbl_col, bbm_col = _cols["bb_upper"], _cols["bb_lower"], _cols["bb_mid"]


        last = df.iloc[-1]
        prev = df.iloc[-2]
        recent_rvol = df["relative_volume"].tail(3).dropna()
        recent_relative_volume = float(recent_rvol.max()) if not recent_rvol.empty else 1.0

        def _val(col: str, row, default: float) -> float:
            if col in df.columns and pd.notna(row.get(col)):
                return float(row[col])
            return default

        breakout_flag = int(_val("donchian_breakout_flag", last, 0.0))
        breakout_level = (
            _val("donchian_prev_upper", last, float(last["close"]))
            if breakout_flag >= 0
            else _val("donchian_prev_lower", last, float(last["close"]))
        )
        sig = TimeframeSignal(
            timeframe=tf,
            event_time_ms=int(pd.Timestamp(last.name).timestamp() * 1000),
            close=float(last["close"]),
            ema20=_val("ema20", last, float(last["close"])),
            ema50=_val("ema50", last, float(last["close"])),
            ema200=_val("ema200", last, float(last["close"])),
            rsi=_val("rsi", last, 50.0),
            stoch_rsi_k=_val(k_col, last, 50.0),
            stoch_rsi_d=_val(d_col, last, 50.0),
            macd=_val(macd_col, last, 0.0),
            macd_signal=_val(macds_col, last, 0.0),
            macd_hist=_val(macdh_col, last, 0.0),
            macd_hist_prev=_val(macdh_col, prev, 0.0),
            supertrend_dir=int(_val(dir_col, last, 0.0)),
            bb_upper=_val(bbu_col, last, float(last["close"])),
            bb_lower=_val(bbl_col, last, float(last["close"])),
            bb_mid=_val(bbm_col, last, float(last["close"])),
            bb_bandwidth=_val("bb_bandwidth", last, 0.0),
            bb_bandwidth_pctile=_val("bb_bw_pctile", last, 50.0),
            atr=_val("atr", last, 0.0),
            vwap=_val("vwap", last, float(last["close"])),
            volume=float(last["volume"]),
            volume_sma20=_val("volume_sma20", last, float(last["volume"])),
            relative_volume=recent_relative_volume,
            volume_delta_ratio=_val("volume_delta_ratio", last, 0.0),
            buy_pressure_pct=_val("buy_pressure_pct", last, 50.0),
            adx=_val("adx", last, 0.0),
            plus_di=_val("plus_di", last, 0.0),
            minus_di=_val("minus_di", last, 0.0),
            donchian_upper=_val("donchian_upper", last, float(last["close"])),
            donchian_lower=_val("donchian_lower", last, float(last["close"])),
            donchian_breakout=breakout_flag,
            breakout_level=breakout_level,
            roc=_val("roc", last, 0.0),
            ichimoku_tenkan=_val("ichimoku_tenkan", last, float(last["close"])),
            ichimoku_kijun=_val("ichimoku_kijun", last, float(last["close"])),
            ichimoku_senkou_a=_val("ichimoku_senkou_a", last, float(last["close"])),
            ichimoku_senkou_b=_val("ichimoku_senkou_b", last, float(last["close"])),
            ichimoku_cloud_position=int(_val("ichimoku_cloud_pos", last, 0.0)),
        )
        sig.votes = _compute_method_votes(sig)
        sig.trend_sub_score = _score_from_votes(sig.votes)
        sig.confluence_ratio = _compute_confluence(sig.votes)
        sig.volume_sub_score = _score_timeframe_volume(sig)

        # Volume Profile tính trên TOÀN BỘ dữ liệu nến của khung này (không
        # chỉ nến cuối) -> cần df gốc (đã tính đủ high/low/volume ở trên).
        try:
            sig.volume_profile = compute_volume_profile(
                df,
                num_bins=VOLUME_FLOW.profile_bins,
                lookback_bars=VOLUME_FLOW.profile_lookback_bars,
            )
        except Exception as e:
            log.debug(f"Tính volume profile thất bại cho tf={tf}: {e}")
            sig.volume_profile = None

        # Dự đoán giá: hướng lấy theo trend_sub_score CỦA CHÍNH khung này
        # (nhất quán với cách khung đó tự đánh giá xu hướng), tái dùng
        # Donchian/ROC/ADX đã tính ở trên — không tính toán gì nặng thêm.
        try:
            direction = _projection_direction(sig.trend_sub_score)
            sig.price_projection = compute_price_projection(
                close=sig.close, donchian_upper=sig.donchian_upper, donchian_lower=sig.donchian_lower,
                roc=sig.roc, adx=sig.adx, direction=direction,
            )
        except Exception as e:
            log.debug(f"Tính price projection thất bại cho tf={tf}: {e}")
            sig.price_projection = None

        return sig

    except Exception as e:
        log.warning(f"Tính TA thất bại cho timeframe={tf}: {e}")
        return None


# =============================================================================
# VOTE THÔ CHO ĐIỂM TREND; FAMILY VOTES CHO ĐO ĐỒNG THUẬN
# =============================================================================
CONFLUENCE_FAMILIES = {
    "trend_structure": ("ema_ribbon", "price_vs_ema200", "supertrend", "ichimoku_cloud"),
    "momentum_oscillator": ("macd_momentum", "macd_cross", "rsi", "stoch_rsi", "roc_momentum"),
    "trend_strength_filter": ("adx_di",),
    "breakout": ("donchian_breakout",),
}
_VOTE_FAMILY = {
    method: family for family, methods in CONFLUENCE_FAMILIES.items() for method in methods
}


def _projection_direction(trend: float) -> Optional[str]:
    """A tie is not a bearish projection. This is display-only."""
    return "UP" if trend > 50 else "DOWN" if trend < 50 else None


def _cmp(left: float, right: float) -> int:
    """+1 nếu left > right, -1 nếu nhỏ hơn, 0 nếu bằng nhau."""
    return 1 if left > right else (-1 if left < right else 0)


def _compute_method_votes(sig: TimeframeSignal, *, symmetric: bool = False) -> Dict[str, int]:
    """
    Mỗi phương pháp trả +1 (bullish), -1 (bearish) hoặc 0 (trung lập).
    Điểm 0-100 vẫn dùng đủ 11 vote thô. Confluence gộp các biến thể cùng
    nguồn thông tin trước; không coi 11 chỉ báo là 11 bằng chứng độc lập.

      1. EMA Ribbon thẳng hàng (20/50/200)
      2. Giá so với EMA200 (bộ lọc xu hướng dài hạn)
      3. Động lượng MACD histogram
      4. Trạng thái cắt MACD/signal
      5. RSI so với mốc 50
      6. Trạng thái cắt Stochastic RSI K/D
      7. Hướng SuperTrend
      8. ADX/DI — CHỈ bỏ phiếu có hướng khi ADX xác nhận có xu hướng thật
         (ADX < ngưỡng = thị trường sideway/nhiễu -> bỏ phiếu trung lập,
         không "nói dối" là có xu hướng khi thực ra đang đi ngang)
      9. Donchian Channel breakout — phát hiện SỚM một con sóng mới
      10. Ichimoku Cloud — vị trí giá so với đám mây (xác nhận đa đường)
      11. Rate of Change (ROC) — động lượng giá đang dương hay âm
    """
    votes: Dict[str, int] = {}

    # 1. EMA ribbon alignment
    if symmetric:
        balance = (_cmp(sig.ema20, sig.ema50) + _cmp(sig.ema50, sig.ema200)
                   + _cmp(sig.ema20, sig.ema200))
        votes["ema_ribbon"] = _cmp(balance, 0)
    elif sig.ema20 > sig.ema50 > sig.ema200:
        votes["ema_ribbon"] = 1
    elif sig.ema20 < sig.ema50 < sig.ema200:
        votes["ema_ribbon"] = -1
    elif sig.ema20 == sig.ema50 == sig.ema200:
        votes["ema_ribbon"] = 0
    else:
        bullish_pairs = int(sig.ema20 > sig.ema50) + int(sig.ema50 > sig.ema200) + int(sig.ema20 > sig.ema200)
        votes["ema_ribbon"] = 1 if bullish_pairs >= 2 else -1

    # 2. Giá so với EMA200
    # Bằng nhau (kể cả khi EMA200 chưa đủ dữ liệu và rơi về giá close) là
    # trung lập, không mặc định bearish.
    votes["price_vs_ema200"] = _cmp(sig.close, sig.ema200)

    # 3. Động lượng MACD histogram
    votes["macd_momentum"] = 1 if sig.macd_hist > 0 else (-1 if sig.macd_hist < 0 else 0)

    # 4. MACD line vs signal line
    votes["macd_cross"] = _cmp(sig.macd, sig.macd_signal)

    # 5. RSI so với mốc 50 (bản thân mức quá mua/quá bán được xử lý riêng
    # trong build_trade_plan/verdict, ở đây chỉ lấy HƯỚNG)
    votes["rsi"] = 1 if sig.rsi > 50 else (-1 if sig.rsi < 50 else 0)

    # 6. Stochastic RSI cross state
    # K = D (thường gặp khi Stoch RSI bão hòa ở 0 hoặc 100, hoặc khi thiếu
    # dữ liệu cả hai rơi về 50) là trung lập.
    votes["stoch_rsi"] = _cmp(sig.stoch_rsi_k, sig.stoch_rsi_d)

    # 7. SuperTrend direction
    votes["supertrend"] = sig.supertrend_dir

    # 8. ADX/DI — chỉ có hướng khi ADX xác nhận thị trường đang trend thật
    if sig.adx >= INDICATORS.adx_trend_threshold:
        votes["adx_di"] = (_cmp(sig.plus_di, sig.minus_di) if symmetric else
                           (1 if sig.plus_di > sig.minus_di else -1))
    else:
        votes["adx_di"] = 0  # ADX thấp -> sideway, không ép biểu quyết có hướng

    # 9. Donchian Channel breakout (đón sóng)
    votes["donchian_breakout"] = sig.donchian_breakout

    # 10. Ichimoku Cloud position
    votes["ichimoku_cloud"] = sig.ichimoku_cloud_position

    # 11. Rate of Change momentum
    votes["roc_momentum"] = 1 if sig.roc > 0 else (-1 if sig.roc < 0 else 0)

    return votes


def _score_from_votes(votes: Dict[str, int]) -> float:
    """
    Quy đổi các phiếu bầu (+1/0/-1) thành một điểm liên tục [0, 100], tâm
    50. Nếu TẤT CẢ phương pháp đồng thuận bullish -> điểm tiến sát 100;
    đồng thuận bearish -> tiến sát 0; chia đôi ý kiến -> giữ quanh 50.
    """
    if not votes:
        return 50.0
    vote_weight = 100.0 / len(votes)
    score = 50.0 + sum(votes.values()) * vote_weight / 2.0
    return _clip(score)


def _aggregate_family_votes(votes: Dict[str, int]) -> Dict[str, int]:
    """Đa số có hướng trong từng family; hoà/không có hướng trả 0.

    Vote lạ tự có family ``method:<name>`` để không va chạm tên family
    chuẩn. Không sửa input hoặc cân lại vote dùng tính điểm trend.
    """
    balances: Dict[str, int] = {}
    for method, vote in votes.items():
        family = _VOTE_FAMILY.get(method, f"method:{method}")
        balances[family] = balances.get(family, 0) + int(vote > 0) - int(vote < 0)
    return {family: int(balance > 0) - int(balance < 0) for family, balance in balances.items()}


def _compute_raw_confluence(votes: Dict[str, int]) -> float:
    """Phép đo cũ cho feature ML, gate TIDE scalp và đối chiếu offline."""
    directional = [v for v in votes.values() if v != 0]
    if not directional:
        return 0.5
    bullish = sum(1 for v in directional if v > 0)
    bearish = len(directional) - bullish
    return max(bullish, bearish) / len(directional)


def _compute_confluence(votes: Dict[str, int]) -> float:
    """Tỷ lệ family có hướng nghiêng về phía đa số; rỗng/trung lập là 0.5.

    Family trung lập không vào mẫu số, giữ quy ước cũ. 1.0 có thể chỉ
    đến từ một family có hướng; không chứng minh đủ bốn family xác nhận
    hoặc độc lập thống kê. Trộn nhiều timeframe vẫn cho giá trị liên tục.
    """
    return _compute_raw_confluence(_aggregate_family_votes(votes))


def _score_timeframe_volume(sig: TimeframeSignal) -> float:
    """
    Điểm DÒNG TIỀN CÓ HƯỚNG [0, 100]: 100 = mua áp đảo, 0 = bán áp đảo.
    Volume lớn không còn mặc định là bullish; nó chỉ KHUẾCH ĐẠI hướng phe
    đang kiểm soát theo CMF/signed-volume proxy, giá so với VWAP và nến.
    """
    pressure_score = sig.buy_pressure_pct
    vwap_score = 65.0 if sig.close >= sig.vwap else 35.0
    expansion_score = 50.0
    if sig.bb_bandwidth_pctile >= (100 - INDICATORS.bb_squeeze_percentile):
        expansion_score = 65.0 if sig.close >= sig.bb_mid else 35.0

    raw = 0.65 * pressure_score + 0.20 * vwap_score + 0.15 * expansion_score
    # Volume thấp -> kéo điểm về 50 (không đủ nhiên liệu để tin hướng).
    # Volume cao -> cho phép tín hiệu thể hiện đầy đủ nhưng không vượt thang.
    confidence = max(0.35, min(1.0, sig.relative_volume / INDICATORS.volume_spike_multiplier))
    return _clip(50.0 + (raw - 50.0) * confidence)


# =============================================================================
# TỔNG HỢP ĐA KHUNG THỜI GIAN CHO MỘT SYMBOL
# =============================================================================
def analyze_symbol(symbol: str, ohlcv_by_tf: Dict[str, pd.DataFrame], *, compute=None) -> TAResult:
    """
    Nhận vào dict {timeframe: DataFrame OHLCV}, trả về TAResult với
    Trend_Score, Volume_Score, tỷ lệ đồng thuận đa phương pháp, xu hướng
    ngắn/trung hạn tách riêng, và tín hiệu breakout ("đón sóng") — tất cả
    đã trộn trọng số theo config.TIMEFRAMES.
    """
    result = TAResult(symbol=symbol)
    weighted_trend = 0.0
    weighted_volume = 0.0
    weighted_confluence = 0.0
    weighted_legacy_confluence = 0.0
    weighted_relative_volume = 0.0
    weighted_delta = 0.0
    weighted_buy_pressure = 0.0
    trend_total_weight = 0.0
    volume_total_weight = 0.0

    for tf, df in ohlcv_by_tf.items():
        sig = (compute or compute_timeframe_signal)(tf, df)
        if sig is None:
            result.notes.append(f"skipped_{tf}_insufficient_data")
            continue
        result.per_tf[tf] = sig
        try:
            result.as_of_ms = max(
                result.as_of_ms, sig.event_time_ms + timeframe_to_milliseconds(tf)
            )
        except ValueError:
            pass
        trend_w = TIMEFRAMES.timeframe_weights.get(tf, 0.0)
        volume_w = TIMEFRAMES.volume_timeframe_weights.get(tf, 0.0)
        weighted_trend += sig.trend_sub_score * trend_w
        weighted_volume += sig.volume_sub_score * volume_w
        weighted_confluence += sig.confluence_ratio * trend_w
        weighted_legacy_confluence += _compute_raw_confluence(sig.votes) * trend_w
        weighted_relative_volume += sig.relative_volume * volume_w
        weighted_delta += sig.volume_delta_ratio * volume_w
        weighted_buy_pressure += sig.buy_pressure_pct * volume_w
        trend_total_weight += trend_w
        volume_total_weight += volume_w

    if trend_total_weight > 0:
        # Chuẩn hoá lại theo tổng trọng số THỰC TẾ có dữ liệu (phòng khi
        # một vài khung bị thiếu dữ liệu) để không làm điểm bị kéo lệch về 50.
        result.trend_score = _clip(weighted_trend / trend_total_weight)
        result.confluence_ratio = weighted_confluence / trend_total_weight
        result.legacy_confluence_ratio = weighted_legacy_confluence / trend_total_weight
    else:
        result.notes.append("no_timeframes_available")

    if volume_total_weight > 0:
        result.volume_score = _clip(weighted_volume / volume_total_weight)
        result.relative_volume = weighted_relative_volume / volume_total_weight
        result.volume_delta_ratio = weighted_delta / volume_total_weight
        result.buy_pressure_pct = weighted_buy_pressure / volume_total_weight

    # Phân loại hướng từ sàn QUALIFIED để nhận ra pha dòng tiền mới hình
    # thành. Setup hạng A vẫn kiểm tra lại các ngưỡng STRONG ở vòng cuối.
    if result.volume_score >= VOLUME_FLOW.qualified_bullish_score_threshold:
        result.volume_direction = "BULLISH"
    elif result.volume_score <= VOLUME_FLOW.qualified_bearish_score_threshold:
        result.volume_direction = "BEARISH"

    if result.volume_direction != "NEUTRAL" and result.per_tf:
        aligned_weight = 0.0
        available_weight = 0.0
        for tf, sig in result.per_tf.items():
            w = TIMEFRAMES.volume_timeframe_weights.get(tf, 0.0)
            available_weight += w
            aligned = (
                sig.volume_sub_score >= VOLUME_FLOW.qualified_bullish_score_threshold
                if result.volume_direction == "BULLISH"
                else sig.volume_sub_score <= VOLUME_FLOW.qualified_bearish_score_threshold
            )
            if aligned:
                aligned_weight += w
        result.volume_alignment_ratio = aligned_weight / available_weight if available_weight else 0.0

    # --- Xu hướng NGẮN HẠN (15m+1h) vs TRUNG HẠN (4h+1D) ---
    # Tách riêng theo đúng yêu cầu "dự đoán xu hướng ngắn/trung hạn": nếu 2
    # nhóm này lệch hướng nhau (vd ngắn hạn bullish nhưng trung hạn vẫn
    # bearish), đó là dấu hiệu một đợt hồi kỹ thuật (pullback) chứ chưa
    # chắc là đảo chiều xu hướng lớn -> ghi lại ghi chú cảnh báo.
    short_tfs = [tf for tf in ("15m", "1h") if tf in result.per_tf]
    medium_tfs = [tf for tf in ("4h", "1d") if tf in result.per_tf]
    if short_tfs:
        result.short_term_score = sum(result.per_tf[tf].trend_sub_score for tf in short_tfs) / len(short_tfs)
    if medium_tfs:
        result.medium_term_score = sum(result.per_tf[tf].trend_sub_score for tf in medium_tfs) / len(medium_tfs)
    if short_tfs and medium_tfs:
        short_bias = result.short_term_score > 55
        medium_bias = result.medium_term_score > 55
        short_bear = result.short_term_score < 45
        medium_bear = result.medium_term_score < 45
        if (short_bias and medium_bear) or (short_bear and medium_bias):
            result.notes.append("mixed_short_vs_medium_term_trend")
            
        result.tf_divergence_score = _clip(abs(result.short_term_score - result.medium_term_score))
        
    if result.per_tf:
        bullish_count = sum(1 for tf, sig in result.per_tf.items() if sig.trend_sub_score >= 50)
        bearish_count = sum(1 for tf, sig in result.per_tf.items() if sig.trend_sub_score < 50)
        majority = max(bullish_count, bearish_count)
        result.tf_trend_alignment = majority / len(result.per_tf)


    # ATR lấy 1h cho ổn định, nhưng giá tham chiếu lấy nến 15m đã đóng gần
    # nhất để entry không bị trễ gần một giờ. Indicator vẫn tuyệt đối không
    # dùng nến đang chạy.
    primary_tf = "1h" if "1h" in result.per_tf else next(iter(result.per_tf), None)
    if primary_tf:
        primary_sig = result.per_tf[primary_tf]
        result.atr_primary = primary_sig.atr
        price_sig = result.per_tf.get("15m", primary_sig)
        result.last_close = price_sig.close
        # "Đón sóng": tín hiệu breakout Donchian mới nhất trên khung chính
        if primary_sig.donchian_breakout == 1:
            result.wave_signal = "BREAKOUT_BULLISH"
        elif primary_sig.donchian_breakout == -1:
            result.wave_signal = "BREAKOUT_BEARISH"

    return result
