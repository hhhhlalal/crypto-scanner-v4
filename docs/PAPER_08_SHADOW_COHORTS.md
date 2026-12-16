# 08 · Đề xuất P6 shadow: Grade B và biến động cao

**Chỉ đề xuất.** Không đổi tín hiệu, điểm, gate, tập huấn luyện, cấu hình P6
hay hạn mức. Không bật tự huấn luyện, chạy thử chiến lược hoặc thay mô hình.

## Bằng chứng hiện có

Bản tổng hợp VPS do chủ hệ thống gửi, chưa đối chiếu từng dòng DB:

| Nhóm | Lệnh đóng | Tổng net R | Net R/lệnh, xấp xỉ |
|---|---:|---:|---:|
| A | 11 | +1,53 | +0,139 |
| B | 18 | −5,12 | −0,284 |
| NORMAL_VOL | 10 | +5,58 | +0,558 |
| LOW_VOL | 4 | −1,27 | −0,318 |
| HIGH_VOL | 14 | −6,35 | −0,454 |

Đây là hai cách chia cùng một mẫu, không cộng thiệt hại của B và HIGH_VOL.
Tổng theo grade là −3,59 R, chênh 0,01 R với tổng báo cáo có thể do làm tròn.
Các nhóm biến động chỉ bao phủ 28/29 lệnh. Không tự gán nhãn lệnh còn lại.
Có 28 SHORT và 28 WAVE; không mặc định đây là cùng 28 lệnh. Một giờ nhiều
lệnh cùng thua có thể chi phối cả hai nhóm. Chưa thể suy ra nguyên nhân hay
mức lãi khi bỏ nhóm.

## Vì sao không đọc thẳng báo cáo hiệu chuẩn P6?

Tại `982874d`, `learning/regime.py:182–215` giữ hai trục nhưng ưu tiên xu hướng
trong `market_regime`. `learning/training/feedback.py:186–191` chụp nhãn kết hợp.
`learning/training/regime_calibration.py:35–38` chỉ dùng phần trước dấu phân cách.
Cả `TREND_DOWN__HIGH_VOL` và `TREND_DOWN__NORMAL_VOL` về `TREND_DOWN`.
Đây là phạm vi của kiểm định hiện tại, không phải bằng chứng P6 đã kiểm tra
được bộ lọc HIGH_VOL. Đọc `volatility_regime` đã biết lúc quyết định, không
dùng duy nhất `market_regime`. WAVE và SCALP có cách ghi grade khác nhau
(`learning/tracking/setup_registration.py:235–241,549–556`), cần tách riêng.

## Thiết kế đề xuất, không thực thi

1. **Khóa trước thử nghiệm**: chốt phiên bản, thời gian bắt đầu/kết thúc,
   tiêu chí và chi phí. Dùng 29 lệnh cũ để hình thành giả thuyết, không đưa
   chúng vào mẫu kiểm định. Tách cohort theo bản mã, chính sách, strategy,
   khung giờ và chế độ khớp; không trộn dữ liệu cũ với dữ liệu sau nâng cấp.
2. **Đối chứng ghép cặp**: với cùng cơ hội mới, giữ nhánh gốc; hai nhánh
   chỉ quan sát lần lượt giả định bỏ B và bỏ HIGH_VOL. Khóa nhãn tại thời
   điểm tín hiệu; giữ và đếm riêng UNKNOWN, không bù nhãn từ kết quả. Tách
   giao B × HIGH_VOL để không tính hai lần. Chưa thử kết hợp hai bộ lọc.
3. **Đo cả cơ hội bị bỏ lỡ**: so chênh lệch net R trên *cùng mẫu số setup
   đủ hạn*. Không khớp hoặc bị bỏ theo giả thuyết đóng góp 0 vào hiệu quả
   trên cơ hội, không biến thành lệnh thắng. Dữ liệu thiếu, nhãn đang chờ
   hoặc khoảng trống chưa sửa không tính là 0. Báo thêm tỷ lệ khớp, số lệnh
   thắng bị loại, lỗ tránh được, độ phủ và phân bố theo hướng, trend, giờ.
4. **Tách hiệu quả tài khoản**: chỉ khi đủ sự kiện có thứ tự mới phát lại
   từng nhánh trên sổ PAPER riêng, cùng vốn, phí, trượt giá, funding, độ sâu,
   rule, trần tương quan và hạn mức rủi ro. So PnL, drawdown, tỷ lệ cấp vốn
   và đối soát sổ. Không cộng/trừ máy móc R của các lệnh cũ vì vốn được giải
   phóng có thể tài trợ cơ hội khác.
5. **Điều kiện đánh giá**: dùng nguyên kiểm tra dữ liệu, nhãn, thời hạn và
   ghép cặp của P6 (`learning/forward_trial.py:484–570`). Phần hiệu chuẩn
   có mốc mặc định 40 mẫu, 20 fills, 10 mốc tín hiệu mỗi regime, đủ lớp nhãn
   và ≥90% regime biết được (`learning/training/regime_calibration.py:14–23,60+`).
   Đó là điều kiện cho mô hình dự báo, không phải bảo đảm bộ lọc có lợi.
   So độ bất định theo khối thời gian (giữ cụm đồng thời chung khối), hiệu
   chỉnh hai so sánh và kiểm tra độ nhạy khi bỏ riêng giờ lỗ lớn. Nếu kết
   quả phụ thuộc một cụm, thiếu forecast/nhãn/nhóm, hoặc chưa đủ các khối
   độc lập thì ghi **chưa đủ bằng chứng**, không tự chuyển sang chính sách.

P6 hiện kiểm định dự báo theo cặp, không tự tạo hai chính sách bỏ nhóm.
Cần một báo cáo so sánh riêng ở chế độ shadow nếu triển khai sau này.

## Kiểm tra cách đọc P6

```bash
python -c "from learning.training.regime_calibration import regime_name as f; print([f('TREND_DOWN__'+v) for v in ('HIGH_VOL','NORMAL_VOL','UNKNOWN_VOL')])"
python -m pytest -q tests/test_p6_adaptive_cycle.py tests/test_forward_trial.py tests/test_regime_evaluation.py tests/test_paper_only_guard.py
```

Kiểm tra ngoại tuyến: ba nhãn đều về TREND_DOWN, bộ kiểm tra 52/52 đạt.
Đây là kiểm chứng hành vi phần mềm, không phải thử nghiệm chiến lược trên VPS.
