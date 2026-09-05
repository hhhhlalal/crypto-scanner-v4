"""
market_correlation.py
======================
Tính TƯƠNG QUAN (correlation) giữa BTC và các coin khác — dùng để "chọn
những đồng có lợi nhất thay vì quét quá nhiều" khi có tin tức VĨ MÔ ảnh
hưởng tới BTC (tin vĩ mô hiếm khi nhắc tên altcoin cụ thể, nên không thể
so khớp trực tiếp như catalyst đặc thù từng coin).

QUAN TRỌNG: module này KHÔNG tự fetch dữ liệu — nó nhận vào dữ liệu OHLCV
ĐÃ CÓ SẴN (tái sử dụng từ chu kỳ quét chính gần nhất), tính toán thuần
bằng numpy/pandas. Điều này đảm bảo việc "chọn coin hưởng lợi" diễn ra
GẦN NHƯ TỨC THÌ, không tốn thêm request mạng nào — đúng tinh thần "chọn
lọc thay vì quét quá nhiều".

Phương pháp: hệ số tương quan Pearson giữa % thay đổi giá (returns) của
BTC và từng coin khác trên N nến gần nhất. Correlation dương cao = coin
có xu hướng DI CHUYỂN CÙNG HƯỚNG với BTC (đại đa số altcoin lớn thuộc
nhóm này, đặc biệt khi thị trường phản ứng với tin vĩ mô/risk-on-risk-off).
"""
from dataclasses import dataclass
from typing import Dict, List, Tuple

import numpy as np
import pandas as pd

from utils.logger import get_logger

log = get_logger("market_correlation")


@dataclass
class CorrelationResult:
    symbol: str
    correlation: float  # [-1, 1]


def _pct_returns(close: pd.Series, lookback: int) -> np.ndarray:
    tail = close.tail(lookback + 1)
    return tail.pct_change().dropna().to_numpy()


def compute_correlation(btc_close: pd.Series, other_close: pd.Series, lookback: int) -> float:
    """
    Hệ số tương quan Pearson giữa % thay đổi giá BTC và coin khác, trên
    `lookback` điểm dữ liệu gần nhất. Trả về NaN nếu không đủ dữ liệu hoặc
    một trong hai chuỗi không có biến động (std=0, vd giá đứng yên).
    """
    btc_r = _pct_returns(btc_close, lookback)
    other_r = _pct_returns(other_close, lookback)
    n = min(len(btc_r), len(other_r))
    if n < 10:
        return float("nan")
    btc_r, other_r = btc_r[-n:], other_r[-n:]
    if np.std(btc_r) == 0 or np.std(other_r) == 0:
        return float("nan")
    return float(np.corrcoef(btc_r, other_r)[0, 1])


def rank_by_btc_correlation(
    btc_close: pd.Series,
    universe_closes: Dict[str, pd.Series],
    lookback: int,
    top_k: int,
    min_correlation: float,
) -> List[CorrelationResult]:
    """
    Xếp hạng các coin trong universe_closes theo ĐỘ LỚN tương quan với BTC
    (|correlation|), trả về TOP-K coin đạt ngưỡng min_correlation, sắp
    giảm dần. Đây là bước "chọn lọc" cốt lõi: thay vì cảnh báo cho TẤT CẢ
    coin khi có tin vĩ mô, chỉ những coin THỰC SỰ di chuyển theo BTC mới
    được chọn — vừa đúng trọng tâm, vừa tránh spam.
    """
    scored: List[CorrelationResult] = []
    for symbol, close in universe_closes.items():
        try:
            corr = compute_correlation(btc_close, close, lookback)
        except Exception as e:
            log.debug(f"[{symbol}] Lỗi tính correlation với BTC: {e}")
            continue
        if not np.isnan(corr) and abs(corr) >= min_correlation:
            scored.append(CorrelationResult(symbol=symbol, correlation=corr))

    scored.sort(key=lambda r: abs(r.correlation), reverse=True)
    return scored[:top_k]
