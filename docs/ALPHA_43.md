# Alpha.43 · Kiểm tra WAVE và SCALP trên bản sao PAPER

Dùng [quy trình sao lưu và khóa kỳ](ALPHA_41.md) trước khi chạy [báo cáo ngoại tuyến](ALPHA_38_40.md). Giữ nguyên sổ chính A và chỉ so sánh những lần chạy cùng phiên bản phân tích. Không mở G0 từ kết quả kiểm thử phần mềm.

## Chỗ dành cho lệnh chờ

K9 và K9_0 dựng lại trạng thái từ chuỗi nến liên tiếp đã đóng, qua thời gian chờ và đã nhận ở thời điểm quyết định. Với lệnh đã vào, tiếp tục kiểm tra đến khi thấy bằng chứng thoát, kể cả sau hạn chờ vào. Khi thiếu nến, xem `changes.trace`, `late_bars` và `late_exit_bars`. Nến thiếu sau một lần thoát đã xác minh không làm lệnh cũ mở lại.

Một đăng ký có trong nhật ký và sổ nhưng thiếu nhãn cuối vẫn được xét khi giữ chỗ. Cơ hội thay thế chưa đủ nến để tính kết quả được đánh dấu `UNKNOWN`. Không dùng dòng chưa xác minh để tính lời lỗ. Thiếu dữ liệu đầu vào, chênh lệch nhật ký hay funding chưa xác minh vẫn chặn kết luận.

## Đọc sổ E0 và K3

| Trường trong báo cáo | Phạm vi |
|---|---|
| `projected_reasons`, `projected_gap_exits` | Dự phóng trước khi cấp vốn và làm tròn lượng. Đây là phạm vi của bộ đếm cũ. |
| `reasons`, `gap_exits` | Chỉ tính vị thế được cấp vốn và đã quyết toán, mỗi mã một lần. |
| `settled_by_id` | Số hợp đồng đã khớp và chốt, tỷ lệ áp dụng, lý do làm tròn, stop có hiệu lực, giá ra, R gộp, chi phí và dòng tiền theo loại. |
| `gap_loss_r` | Phần trượt qua stop tính trên lượng còn lại, đã nằm trong R gộp. Không trừ lần nữa. |
| `funding_usdt` | Dòng tiền funding có dấu, âm khi trả. Khoản này đã nằm trong chi phí ròng. `funding_verified` phân biệt dữ liệu quan sát và dự toán. |

Khi lượng chốt bằng 0 sau làm tròn, K3 dùng lại quy tắc dời stop của A. Stop mới chỉ áp dụng từ nến kế tiếp. Nhãn BREAKEVEN mô tả cơ chế thoát. Nếu giá mở cửa vượt qua stop, kết quả có thể âm và vượt 1R. Theo quy ước của sổ nến, giá gap lấy ở giá mở cửa, thời điểm biết kết quả và mốc tính chi phí là lúc đóng nến thoát.

## SCALP

Trong [báo cáo quan sát](ALPHA_37B.md), `scalp.capital` tách từ chối trước đăng ký, chứng cứ khớp và quyết định phân bổ từng tài khoản. Chỉ tính khớp có sự kiện ENTRY_FILLED cùng thời điểm, đúng mô hình bid/ask và loại executable_quote. Các trường hợp thiếu chứng cứ, không đạt quy tắc sàn, giới hạn vốn và rủi ro được đếm riêng. Không suy khớp từ OHLC. Khoảng thời gian lọc theo quyết định, trạng thái được đọc đến lúc chụp dữ liệu.
