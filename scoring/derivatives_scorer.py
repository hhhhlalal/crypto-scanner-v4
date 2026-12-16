import math
from typing import Optional
from market.capitalization import MarketCapInfo
from scoring.models import DerivativesSignal

def score_derivatives(deriv: DerivativesSignal, market_info: Optional[MarketCapInfo] = None, *, symmetric: bool = False) -> float:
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

    RỦI RO CẤU TRÚC THỊ TRƯỜNG (từ market/capitalization.py, xem docstring module đó):
      - dilution_risk (Market Cap/FDV thấp): phạt -10 điểm — phần lớn cung
        chưa lưu hành, rủi ro bị pha loãng khi mở khoá trong tương lai.
      - pump_risk (Volume/Market Cap bất thường cao): phạt -8 điểm — dấu
        hiệu giá có thể đang bị "đẩy lên cao" bất thường, dễ đảo chiều mạnh.

    Nếu THIẾU dữ liệu (sàn không hỗ trợ / coin không có trên CoinGecko),
    trả về 50 (trung lập) để không làm sai lệch Total_Score của coin đó.
    """
    score = 50.0
    has_data = False

    if deriv.funding_rate is not None:
        has_data = True
        effective_rate = float(deriv.funding_rate)
        if deriv.funding_rate_mean is not None:
            effective_rate = 0.70 * effective_rate + 0.30 * float(deriv.funding_rate_mean)
        fr_pct = effective_rate * 100.0
        fr_clipped = max(-0.5, min(0.5, fr_pct))  # clip vùng +-0.5% (funding cực đoan)
        oi_multiplier = 1.0
        if deriv.open_interest_change_pct is not None:
            oi_multiplier += max(
                -0.25, min(0.25, float(deriv.open_interest_change_pct) / 40.0)
            )
        score += (-fr_clipped / 0.5) * 20.0 * oi_multiplier

    if deriv.open_interest_change_pct is not None:
        has_data = True

    if deriv.long_short_ratio is not None:
        has_data = True
        ls_ratio = float(deriv.long_short_ratio)
        if symmetric:
            if ls_ratio > 0 and math.isfinite(ls_ratio):
                distance = math.log(ls_ratio)
                amount = min(15., 10 * max(0., abs(distance) - math.log(1.2)))
                score -= math.copysign(amount, distance)
        elif ls_ratio > 1.2:
            score -= min(15.0, (ls_ratio - 1.2) * 10.0)
        elif ls_ratio < 0.8:
            score += min(15.0, (0.8 - ls_ratio) * 10.0)

    if deriv.mark_index_basis_pct is not None and deriv.funding_rate is not None:
        basis = float(deriv.mark_index_basis_pct)
        fr = float(deriv.funding_rate)
        if (basis > 0 and fr > 0) or (basis < 0 and fr < 0):
            has_data = True
            basis_clipped = max(-0.2, min(0.2, basis))
            score += (-basis_clipped / 0.2) * 5.0

    if not has_data:
        return 50.0

    if market_info and not symmetric:
        if "dilution_risk" in market_info.risk_flags:
            score -= 10.0
        if "pump_risk" in market_info.risk_flags:
            score -= 8.0

    return max(0.0, min(100.0, score))
