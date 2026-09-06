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
from typing import Dict, List

import numpy as np
import pandas as pd

from utils.logger import get_logger

log = get_logger("market_correlation")


@dataclass
class CorrelationResult:
    symbol: str
    correlation: float  # [-1, 1]


def _clean_close(close: pd.Series) -> pd.Series:
    """Chuẩn hóa một chuỗi close nhưng giữ nguyên timestamp point-in-time."""
    output = pd.to_numeric(pd.Series(close), errors="coerce")
    output = output.replace([np.inf, -np.inf], np.nan).dropna()
    output = output[output > 0]
    return output[~output.index.duplicated(keep="last")].sort_index()


def compute_correlation(
    btc_close: pd.Series,
    other_close: pd.Series,
    lookback: int,
    *,
    min_observations: int = 10,
) -> float:
    """
    Hệ số tương quan Pearson giữa % thay đổi giá BTC và coin khác, trên
    `lookback` điểm dữ liệu gần nhất. Trả về NaN nếu không đủ dữ liệu hoặc
    một trong hai chuỗi không có biến động (std=0, vd giá đứng yên).
    """
    # Ghép theo index thay vì cắt hai mảng theo độ dài. Cách cũ có thể ghép
    # nhầm hai timestamp nếu một coin bị thiếu nến, làm correlation trông cao
    # giả. Portfolio gate cần nghiêm ngặt hơn vì nó trực tiếp quyết định cấp vốn.
    aligned = pd.concat(
        [_clean_close(btc_close).rename("left"), _clean_close(other_close).rename("right")],
        axis=1,
        join="inner",
    ).dropna()
    aligned = aligned.tail(max(2, int(lookback)) + 1)
    returns = aligned.pct_change(fill_method=None).replace([np.inf, -np.inf], np.nan).dropna()
    if len(returns) < max(2, int(min_observations)):
        return float("nan")
    left_r = returns["left"].to_numpy(dtype=float)
    right_r = returns["right"].to_numpy(dtype=float)
    if np.std(left_r) == 0 or np.std(right_r) == 0:
        return float("nan")
    return float(np.corrcoef(left_r, right_r)[0, 1])


def exposure_correlation(correlation: float, left_side: str, right_side: str) -> float:
    """Quy đổi tương quan giá thành tương quan PnL theo hướng vị thế.

    Hai coin tương quan dương nhưng một LONG/một SHORT là hai exposure đối
    nghịch; ngược lại hai coin tương quan âm với hướng đối nghịch lại có thể
    cùng lỗ. Giá trị dương cao nghĩa là hai vị thế có nguy cơ cùng thua trong
    một cú dịch chuyển thị trường.
    """
    if not np.isfinite(correlation):
        return float("nan")
    direction = {"LONG": 1.0, "SHORT": -1.0}
    try:
        return float(correlation) * direction[str(left_side).upper()] * direction[
            str(right_side).upper()
        ]
    except KeyError as exc:
        raise ValueError("side phải là LONG hoặc SHORT") from exc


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
