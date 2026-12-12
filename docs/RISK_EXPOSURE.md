# P1.3b · Rủi ro mở và khôi phục (risk-exposure-v1)

`learning/risk_exposure.py` chỉ đọc sổ paper, không đổi cổng hay vị thế nào.
`exposure(portfolio, conn, as_of_ms, gap_bps=50)` trả:

- **Theo chiều:** số vị thế, rủi ro tại SL, notional, ký quỹ.
- **Tỷ lệ ký quỹ:** ký quỹ đang giữ chia equity.
- **Tập trung:** tỷ trọng rủi ro và notional lớn nhất của một vị thế, cụm tương quan lớn nhất ghi lúc vào lệnh.
- **Cùng chiều với BTC:** số vị thế khác BTC cùng chiều với vị thế BTC đang mở (None khi không có BTC mở).
- **Thanh lý:** giá thanh lý isolated ước tính và khoảng cách tới mark, cờ SL nằm trước giá thanh lý.
- **Lỗ đuôi:** lỗ nếu mọi SL khớp xa thêm `gap_bps`, tính trên phần còn lại sau chốt một phần, trừ phí và trượt giá thoát.

Giới hạn nói thẳng:

- Bậc ký quỹ duy trì theo từng mã cần endpoint tài khoản mà paper không gọi, nên dùng một tỷ lệ cấu hình (`maintenance_basis = single_configured_rate`).
- Nhãn ngành chưa được thu, nên `sector_grouping = not_captured`. Không nhóm theo ngành.

## Tình huống đã thử (`tests/test_p13b_risk_recovery.py`)

- **Dừng giữa chừng:** sau mỗi bước k, tạo tiến trình mới trên cùng cơ sở dữ liệu rồi chạy tiếp. Lệnh, vị thế, sự kiện, sổ tiền, số dư, đỉnh equity và nhật ký cầu dao giống hệt lần chạy liên tục.
- **Phát lại trùng:** gửi lại cùng tín hiệu và cùng báo giá (cùng `update_id`) ở mỗi bước. Sổ không đổi.
- **Gap đồng loạt:** cả ba vị thế gap qua SL cùng lúc. Sổ tiền khớp số dư, tổng PnL trong sổ bằng tổng PnL vị thế, không còn vị thế mở.
- **Chốt một phần:** báo cáo chỉ tính phần còn lại.

Đã có từ trước và không lặp lại ở đây: thiếu mark chặn lệnh mới (`test_missing_marks_block_allocation_even_with_breaker_disabled`), cổng lỗ khi căng vẫn cho thoát (#109).

Rollback: module chỉ đọc, không ai gọi trong đường khớp; bỏ file là xong.
