"""
market/projection.py
====================
Dự đoán "giá có thể chạy tới đâu" — dùng các phương pháp đo đạc kỹ thuật
kinh điển trên chart, kết hợp với "nhịp độ thị trường" (đo bằng ROC/ADX
đã có sẵn từ ta_engine) để đánh giá độ tin cậy của dự đoán.

  1. ĐO SÓNG BẰNG NHAU (Measured Move): độ rộng vùng dao động Donchian gần
     nhất (đã tính sẵn — chính là "con sóng"/vùng tích luỹ vừa đi qua)
     được chiếu tiếp một khoảng bằng vậy theo hướng xu hướng hiện tại —
     nguyên lý cổ điển "sóng sau có xu hướng lặp lại độ dài sóng trước".

  2. FIBONACCI EXTENSION: chiếu các tỷ lệ mở rộng Fibonacci kinh điển
     (127.2%, 161.8%, 200%, 261.8%) của cùng vùng dao động đó — kỹ thuật
     dự đoán target được dùng phổ biến bậc nhất trong giới trading để ước
     lượng điểm chốt lời/đảo chiều tiềm năng của một con sóng.

  3. Dùng ROC có dấu theo hướng dự phóng và ADX để mô tả mức ủng hộ
     của động lượng. Các mức này chưa được hiệu chỉnh thành xác suất.

LƯU Ý QUAN TRỌNG: đây là ƯỚC LƯỢNG dựa trên phương pháp đo đạc kỹ thuật
kinh điển (được nhiều trader chuyên nghiệp sử dụng), KHÔNG phải một đảm
bảo hay dự đoán chắc chắn — thị trường crypto luôn có thể phá vỡ mọi
khuôn mẫu kỹ thuật. Dùng để THAM KHẢO thêm bối cảnh "tiềm năng đi xa tới
đâu", không thay thế cho TP1/TP2 (vốn đã được tính cẩn thận theo Volume
Profile/ATR ở predictor_model.py).
"""
import math
from dataclasses import dataclass, field
from typing import Dict, Optional

# Các tỷ lệ Fibonacci Extension kinh điển dùng trong phân tích kỹ thuật
_FIB_RATIOS: Dict[str, float] = {"127%": 1.272, "162%": 1.618, "200%": 2.0, "262%": 2.618}


@dataclass
class PriceProjection:
    direction: str                 # "UP" | "DOWN"
    swing_range: float              # độ rộng vùng dao động dùng làm cơ sở đo đạc
    measured_move_target: float     # target theo "đo sóng bằng nhau" (1x range)
    fib_targets: Dict[str, float] = field(default_factory=dict)
    momentum_confidence: str = "trung bình"  # "cao" | "trung bình" | "thấp"
    rhythm_note: str = ""


def compute_price_projection(
    close: float,
    donchian_upper: float,
    donchian_lower: float,
    roc: float,
    adx: float,
    direction: Optional[str],
) -> Optional[PriceProjection]:
    """
    Tính toán dự đoán giá cho MỘT khung thời gian, dựa trên các chỉ báo
    ĐÃ CÓ SẴN từ TimeframeSignal (không cần tính toán gì thêm/nặng thêm).

    Trả về None nếu chưa đủ dữ liệu (vùng dao động = 0, giá không hợp lệ).
    """
    if direction not in ("UP", "DOWN") or not all(
        math.isfinite(x) for x in (close, donchian_upper, donchian_lower, roc, adx)
    ):
        return None
    if donchian_upper <= donchian_lower or close <= 0:
        return None

    swing_range = donchian_upper - donchian_lower
    sign = 1.0 if direction == "UP" else -1.0

    measured_move_target = close + sign * swing_range
    fib_targets = {label: close + sign * swing_range * ratio for label, ratio in _FIB_RATIOS.items()}

    aligned_roc = sign * roc
    if aligned_roc < 0:
        confidence = "thấp"
        rhythm_note = f"ROC={roc:+.1f}% đi ngược hướng dự phóng (ADX={adx:.0f})"
    elif adx >= 30 and aligned_roc >= 3.0:
        confidence = "cao"
        rhythm_note = f"Momentum mạnh (ADX={adx:.0f}, ROC={roc:+.1f}%) — nhịp độ ủng hộ giá tiếp tục di chuyển"
    elif adx >= 20 and aligned_roc >= 1.0:
        confidence = "trung bình"
        rhythm_note = f"Momentum vừa phải (ADX={adx:.0f}, ROC={roc:+.1f}%) — cần thêm xác nhận trước khi kỳ vọng target xa"
    else:
        confidence = "thấp"
        rhythm_note = (
            f"Momentum yếu (ADX={adx:.0f}, ROC={roc:+.1f}%) — nhịp độ chậm, "
            f"target có thể mất nhiều thời gian hơn hoặc khó đạt được"
        )

    return PriceProjection(
        direction=direction,
        swing_range=swing_range,
        measured_move_target=measured_move_target,
        fib_targets=fib_targets,
        momentum_confidence=confidence,
        rhythm_note=rhythm_note,
    )
