"""
market/volume_profile.py
==================
Xây dựng VOLUME PROFILE (hồ sơ khối lượng theo giá) từ dữ liệu OHLCV — nền
tảng để đặt Entry/SL/TP dựa trên MẬT ĐỘ THANH KHOẢN thay vì chỉ dùng ATR
cố định. Đây là cơ sở lý thuyết cho nguyên lý "giá có xu hướng chạy theo
thanh khoản":

  - POC (Point of Control): mức giá có khối lượng giao dịch NHIỀU NHẤT
    trong khoảng thời gian xét — nơi "công bằng nhất" giữa người mua/bán,
    thường đóng vai trò như một "nam châm" hút giá quay lại, đồng thời là
    vùng hỗ trợ/kháng cự mạnh (nhiều người đang có vị thế mở tại đó).

  - Value Area (VA): khoảng giá chứa ~70% tổng khối lượng giao dịch (chuẩn
    thống kê 1 độ lệch chuẩn). Giá nằm NGOÀI Value Area được coi là "mở
    rộng" (extended) khỏi vùng giá trị công bằng, dễ có xu hướng quay về.

  - HVN (High Volume Node): các đỉnh cục bộ trong hồ sơ khối lượng — vùng
    giá đã có nhiều giao dịch diễn ra, đóng vai trò hỗ trợ/kháng cự vì có
    nhiều lệnh chờ/vị thế mở tại đó. Giá thường phản ứng (bật lại hoặc đi
    chậm) khi chạm các vùng này.

  - LVN (Low Volume Node): các đáy cục bộ — vùng giá ít giao dịch, giống
    "túi khí" (air pocket). Giá thường đi QUA nhanh vì ít lệnh chờ cản lại.

Vì hệ thống chỉ có dữ liệu nến OHLCV (không có dữ liệu tick/orderbook thật),
khối lượng của mỗi nến được PHÂN BỔ đều theo tỷ lệ chồng lấp vào các
khoảng giá (bins) mà nến đó đi qua (high-low) — đây là phương pháp ước
lượng volume profile tiêu chuẩn khi không có tick data, được hầu hết nền
tảng charting sử dụng.
"""
from dataclasses import dataclass, field
from typing import List, Optional

import numpy as np
import pandas as pd

from utils.logger import get_logger

log = get_logger("volume_profile")


@dataclass
class VolumeProfileResult:
    poc_price: float                          # Point of Control
    value_area_high: float                    # biên trên Value Area (~70% khối lượng)
    value_area_low: float                     # biên dưới Value Area
    hvn_levels: List[float] = field(default_factory=list)  # các mức giá khối lượng cao, sắp theo khối lượng giảm dần
    lvn_levels: List[float] = field(default_factory=list)  # các mức giá khối lượng thấp ("túi khí")
    price_min: float = 0.0
    price_max: float = 0.0


# 48 bin thay cho 24: mỗi bin hẹp bằng nửa, nên POC/HVN không bị gộp các
# vùng cách nhau 2-4% trên khung lớn. Đỉnh/đáy cục bộ được tìm trên dãy đã
# làm mượt [1, 2, 1] để bin mịn không đẻ ra HVN giả vì nhiễu.
DEFAULT_NUM_BINS = 48
DEFAULT_LOOKBACK_BARS = 250
_PEAK_SMOOTHING = np.array([1.0, 2.0, 1.0]) / 4.0


def _smoothed(values: np.ndarray) -> np.ndarray:
    if len(values) < 3:
        return values.copy()
    padded = np.concatenate(([values[0]], values, [values[-1]]))
    return np.convolve(padded, _PEAK_SMOOTHING, mode="valid")


def compute_volume_profile(
    df: pd.DataFrame,
    num_bins: int = DEFAULT_NUM_BINS,
    lookback_bars: Optional[int] = DEFAULT_LOOKBACK_BARS,
) -> Optional[VolumeProfileResult]:
    """
    Tính volume profile từ DataFrame OHLCV (cột high/low/close/volume).

    Thuật toán:
      1. Chia biên độ giá [low_min, high_max] của toàn bộ dữ liệu thành
         `num_bins` khoảng đều nhau.
      2. Với MỖI nến, phân bổ khối lượng của nến đó vào các bin mà nến
         chồng lấp lên, theo tỷ lệ phần trăm chồng lấp (giả định khối
         lượng phân bố đều trong khoảng high-low của nến — xấp xỉ hợp lý
         khi không có dữ liệu tick thật).
      3. POC = bin có khối lượng cao nhất.
      4. Value Area = mở rộng dần từ POC ra 2 bên (chọn bin liền kề có
         khối lượng cao hơn trước) cho tới khi đạt 70% tổng khối lượng.
      5. HVN/LVN = các đỉnh/đáy cục bộ (local maxima/minima) trong dãy
         khối lượng theo bin.

    Trả về None nếu dữ liệu không đủ để tính đáng tin cậy (quá ít nến,
    hoặc biên độ giá bằng 0 tức thị trường hoàn toàn không biến động).
    """
    if df is None or len(df) < 30:
        return None
    num_bins = max(8, int(num_bins))
    if lookback_bars is not None and int(lookback_bars) > 0:
        # Giữ cửa sổ profile cố định dù khung có nhiều nến hơn (ví dụ để
        # EMA200 hội tụ), để POC/VA vẫn mô tả vùng giá gần đây.
        df = df.tail(int(lookback_bars))

    high = df["high"].to_numpy(dtype=float)
    low = df["low"].to_numpy(dtype=float)
    volume = df["volume"].to_numpy(dtype=float)

    price_min = float(low.min())
    price_max = float(high.max())
    if price_max <= price_min:
        return None

    bin_edges = np.linspace(price_min, price_max, num_bins + 1)
    bin_volumes = np.zeros(num_bins)

    for i in range(len(df)):
        h, l, v = high[i], low[i], volume[i]
        if v <= 0:
            continue
        candle_range = h - l
        if candle_range <= 0:
            # Nến không biến động (high==low, hiếm gặp) -> dồn hết volume
            # vào đúng 1 bin chứa mức giá đó.
            bin_idx = min(int((h - price_min) / (price_max - price_min) * num_bins), num_bins - 1)
            bin_volumes[bin_idx] += v
            continue

        # Tìm các bin mà nến [l, h] chồng lấp lên, phân bổ volume theo tỷ lệ
        # độ dài đoạn chồng lấp / tổng độ dài nến.
        first_bin = max(0, int((l - price_min) / (price_max - price_min) * num_bins))
        last_bin = min(num_bins - 1, int((h - price_min) / (price_max - price_min) * num_bins))
        for b in range(first_bin, last_bin + 1):
            bin_low = bin_edges[b]
            bin_high = bin_edges[b + 1]
            overlap = min(h, bin_high) - max(l, bin_low)
            if overlap > 0:
                bin_volumes[b] += v * (overlap / candle_range)

    total_volume = bin_volumes.sum()
    if total_volume <= 0:
        return None

    bin_mids = (bin_edges[:-1] + bin_edges[1:]) / 2.0

    peak_volumes = _smoothed(bin_volumes)

    # ---- POC ----
    poc_idx = int(np.argmax(peak_volumes))
    poc_price = float(bin_mids[poc_idx])

    # ---- Value Area (mở rộng từ POC cho tới khi đạt 70% tổng volume) ----
    included = {poc_idx}
    cumulative = bin_volumes[poc_idx]
    target = total_volume * 0.70
    left, right = poc_idx - 1, poc_idx + 1
    while cumulative < target and (left >= 0 or right < num_bins):
        left_vol = bin_volumes[left] if left >= 0 else -1.0
        right_vol = bin_volumes[right] if right < num_bins else -1.0
        if right_vol >= left_vol:
            included.add(right)
            cumulative += max(right_vol, 0.0)
            right += 1
        else:
            included.add(left)
            cumulative += max(left_vol, 0.0)
            left -= 1

    va_low_idx = min(included)
    va_high_idx = max(included)
    value_area_low = float(bin_edges[va_low_idx])
    value_area_high = float(bin_edges[va_high_idx + 1])

    # ---- HVN / LVN: đỉnh và đáy cục bộ trong dãy khối lượng theo bin ----
    hvn_levels: List[float] = []
    lvn_levels: List[float] = []
    for i in range(1, num_bins - 1):
        if peak_volumes[i] > peak_volumes[i - 1] and peak_volumes[i] > peak_volumes[i + 1]:
            hvn_levels.append((bin_mids[i], peak_volumes[i]))
        elif peak_volumes[i] < peak_volumes[i - 1] and peak_volumes[i] < peak_volumes[i + 1]:
            lvn_levels.append((bin_mids[i], peak_volumes[i]))

    # POC luôn là HVN quan trọng nhất, đảm bảo có mặt trong danh sách
    if not any(abs(p - poc_price) < 1e-9 for p, _ in hvn_levels):
        hvn_levels.append((poc_price, peak_volumes[poc_idx]))

    # Sắp theo khối lượng giảm dần, chỉ giữ top 8 mức mỗi loại (đủ dùng cho
    # việc tìm mức gần nhất, tránh danh sách quá dài không cần thiết).
    hvn_levels.sort(key=lambda x: x[1], reverse=True)
    lvn_levels.sort(key=lambda x: x[1])

    return VolumeProfileResult(
        poc_price=poc_price,
        value_area_high=value_area_high,
        value_area_low=value_area_low,
        hvn_levels=[p for p, _ in hvn_levels[:8]],
        lvn_levels=[p for p, _ in lvn_levels[:8]],
        price_min=price_min,
        price_max=price_max,
    )


def nearest_level(levels: List[float], reference_price: float, direction: str) -> Optional[float]:
    """
    Tìm mức giá GẦN NHẤT trong `levels` theo hướng chỉ định so với
    reference_price:
      - direction="above": chỉ xét các mức > reference_price, lấy mức NHỎ
        NHẤT trong số đó (gần reference_price nhất từ phía trên)
      - direction="below": chỉ xét các mức < reference_price, lấy mức LỚN
        NHẤT trong số đó (gần reference_price nhất từ phía dưới)
    Trả về None nếu không có mức nào phù hợp.
    """
    if direction == "above":
        candidates = [lv for lv in levels if lv > reference_price]
        return min(candidates) if candidates else None
    else:
        candidates = [lv for lv in levels if lv < reference_price]
        return max(candidates) if candidates else None


def next_level_beyond(levels: List[float], reference_price: float, beyond: float, direction: str) -> Optional[float]:
    """
    Tìm mức giá gần nhất theo `direction` nhưng PHẢI xa hơn `beyond` (dùng
    để tìm TP2 = mức tiếp theo sau TP1, tránh TP2 trùng hoặc gần TP1).
    """
    if direction == "above":
        candidates = [lv for lv in levels if lv > beyond]
        return min(candidates) if candidates else None
    else:
        candidates = [lv for lv in levels if lv < beyond]
        return max(candidates) if candidates else None
